"""Explain checkpoint stores and file backends attached to a Deep Agents factory."""

import ast

from .deep_agents import FUNCTION, imported_name
from .harness_config import factory_settings, location
from .harness_links import callers, supplied_argument
from .variants import positional, single_return


def _parents(module, node):
    while node in module.parents:
        child, node = node, module.parents[node]
        yield child, node
        if isinstance(node, FUNCTION):
            break


def _guards(module, node):
    for child, parent in _parents(module, node):
        if not isinstance(parent, ast.If):
            continue
        test = parent.test
        if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name)
                and isinstance(test.ops[0], (ast.Eq, ast.NotEq))
                and isinstance(test.comparators[0], ast.Constant) and isinstance(test.comparators[0].value, str)):
            equal = isinstance(test.ops[0], ast.Eq) == (child in parent.body)
            yield module, test.left.id, equal, test.comparators[0].value


def _caller_guards(guards, module, fn, caller, call):
    """Carry simple branch restrictions through positional and keyword forwarding."""
    result = list(_guards(caller, call))
    for home, name, equal, expected in guards:
        actual = supplied_argument(fn, name, call) if home is module else None
        if isinstance(actual, ast.Constant):
            if (actual.value == expected) != equal:
                return None
        elif isinstance(actual, ast.Name):
            result.append((caller, actual.id, equal, expected))
        else:
            result.append((home, name, equal, expected))
    for home, name, equal, value in result:
        if equal and any(m is home and n == name and (v == value) != eq for m, n, eq, v in result):
            return None
    return tuple(result)


def _transient_scope(module, node):
    # A caller using disposable storage cannot establish that the application reopens it.
    for _, parent in _parents(module, node):
        if isinstance(parent, ast.With):
            for item in parent.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call) and imported_name(module, expr.func) == "tempfile.TemporaryDirectory":
                    return True
    return False


def _with_value(module, node):
    for child, parent in _parents(module, node):
        if isinstance(parent, (ast.With, ast.AsyncWith)) and child in parent.body:
            for item in parent.items:
                if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == node.id:
                    writes = module.bindings.get((module.scope(node), node.id), ())
                    if any(parent.lineno <= value.lineno <= node.lineno for value in writes):
                        return None
                    return item.context_expr


def _checkpoint_values(project, module, expr):
    pending = [(module, expr, (), ())]
    seen = set()
    while pending and len(seen) < 128:
        owner, value, chain, guards = pending.pop()
        if (owner, value) in chain or len(chain) >= 12 or (owner, value, guards) in seen:
            continue
        seen.add((owner, value, guards))
        chain = (*chain, (owner, value))
        if isinstance(value, ast.Name):
            context = _with_value(owner, value)
            if context is not None:
                pending.append((owner, context, chain, guards))
                continue
        home, resolved = project.resolve(owner, value, certain=True)
        if resolved is not value:
            pending.append((home, resolved, chain, guards))
        elif isinstance(value, ast.Name):
            scope = owner.scope(value)
            if (not isinstance(scope, FUNCTION) or owner.bindings.get((scope, value.id))
                    or value.id not in {a.arg for a in positional(scope) + scope.args.kwonlyargs}):
                continue
            for caller, call in callers(project, owner, scope):
                arg = supplied_argument(scope, value.id, call)
                if arg is None or _transient_scope(caller, call):
                    continue
                combined = _caller_guards(guards, owner, scope, caller, call)
                if combined is not None:
                    pending.append((caller, arg, chain, combined))
        elif isinstance(value, ast.Call):
            yield owner, value, chain, guards


def _sqlite_medium(project, home, expr, seen=()):
    if expr is None or expr in seen or len(seen) >= 10:
        return "unknown"
    home, value = project.resolve(home, expr, certain=True)
    if isinstance(value, ast.Call) and value.args:
        qualified = imported_name(home, value.func)
        if qualified == "sqlite3.connect" or (isinstance(value.func, ast.Name) and value.func.id == "str"
                                               and home.lookup(value.func) is None):
            return _sqlite_medium(project, home, value.args[0], (*seen, expr))
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        name = value.value
        if name == ":memory:" or name.startswith("file::memory:") or name.startswith("file:") and "mode=memory" in name:
            return "memory"
        if name and not name.startswith("file:"):
            return "disk"
    if (isinstance(value, ast.BinOp) and isinstance(value.op, ast.Div) and isinstance(value.right, ast.Constant)
            and isinstance(value.right.value, str) and value.right.value.endswith((".db", ".sqlite", ".sqlite3"))):
        return "disk"
    return "unknown"


def _task_input(project, home, expr, bindings):
    """Require a caller-provided identifier; a literal argument names one shared folder."""
    pending, seen = [(home, expr)], set()
    while pending and len(seen) < 64:
        owner, value = pending.pop()
        if not isinstance(value, ast.Name) or (owner, value) in seen:
            continue
        seen.add((owner, value))
        fn = owner.scope(value)
        param = owner, fn, value.id
        if param in bindings:
            pending.append(bindings[param])
            continue
        resolved_home, resolved = project.resolve(owner, value, certain=True)
        if resolved is not value:
            pending.append((resolved_home, resolved))
            continue
        if (not isinstance(fn, FUNCTION) or owner.bindings.get((fn, value.id))
                or value.id not in {arg.arg for arg in positional(fn) + fn.args.kwonlyargs}):
            continue
        sites = callers(project, owner, fn)
        if not sites:
            return True
        for caller, call in sites:
            pending.append((caller, supplied_argument(fn, value.id, call)))
    return False


def _task_folder(project, home, expr, trail=(), bindings=None, visited=None):
    """Trace the root folder through path helpers and parameters; keep its owning locations."""
    if visited is None:
        visited = set()
    if expr is None or expr in trail or len(trail) >= 14 or len(visited) >= 128:
        return []
    trail = (*trail, expr)
    bindings = bindings or {}
    key = expr, frozenset(bindings.items())
    if key in visited:
        return []
    visited.add(key)
    if (isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div) and isinstance(expr.right, ast.Name)
            and expr.right.id.lower() in {"task", "task_id", "thread_id", "session_id", "conversation_id"}):
        return [(home, expr)] if _task_input(project, home, expr.right, bindings) else []
    if isinstance(expr, ast.Call):
        owner, fn = project.resolve(home, expr.func, certain=True)
        if isinstance(fn, ast.FunctionDef) and not fn.decorator_list:
            returned = single_return(owner, fn)
            if returned is not None:
                actuals = {(owner, fn, arg.arg): (home, supplied_argument(fn, arg.arg, expr))
                           for arg in positional(fn) + fn.args.kwonlyargs}
                path = _task_folder(project, owner, returned, trail, {**bindings, **actuals}, visited)
                if path:
                    return [(home, expr), *path]
        if isinstance(expr.func, ast.Attribute) and expr.func.attr in {"resolve", "absolute"}:
            return _task_folder(project, home, expr.func.value, trail, bindings, visited)
        if imported_name(home, expr.func) == "pathlib.Path" and expr.args:
            return _task_folder(project, home, expr.args[0], trail, bindings, visited)
    if isinstance(expr, ast.IfExp):
        choices = [expr.body, expr.orelse]
    elif isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
        choices = expr.values
    elif isinstance(expr, ast.Name):
        owner, resolved = project.resolve(home, expr, certain=True)
        if resolved is not expr and resolved not in trail:
            return _task_folder(project, owner, resolved, trail, bindings, visited)
        fn = home.scope(expr)
        if not isinstance(fn, FUNCTION) or expr.id not in {a.arg for a in positional(fn) + fn.args.kwonlyargs}:
            return []
        if (home, fn, expr.id) in bindings:
            caller, actual = bindings[home, fn, expr.id]
            return _task_folder(project, caller, actual, trail, bindings, visited)
        for caller, call in callers(project, home, fn):
            if not _transient_scope(caller, call):
                arg = supplied_argument(fn, expr.id, call)
                found = _task_folder(project, caller, arg, trail, bindings, visited)
                if found:
                    return [(caller, call), *found]
        return []
    else:
        return []
    for value in choices:
        found = _task_folder(project, home, value, trail, bindings, visited)
        if found:
            return found
    return []


def storage_facts(project, module, call):
    settings, _ = factory_settings(project, module, call)
    facts = []

    def add(title, detail, sources, evidence="code"):
        locations = [location(module, call)]
        for source in sources:
            if source not in locations:
                locations.append(source)
        if not any(fact["title"] == title and fact["detail"] == detail for fact in facts):
            facts.append(dict(layer="persistence", title=title, detail=detail, evidence=evidence, sources=locations))

    if "checkpointer" in settings:
        home, expr = settings["checkpointer"]
        for owner, value, chain, guards in _checkpoint_values(project, home, expr):
            qualified = imported_name(owner, value.func)
            if qualified in {"langgraph.checkpoint.memory.InMemorySaver", "langgraph.checkpoint.memory.MemorySaver"}:
                title, detail = "Task progress in memory", "Conversation progress is available while this application process stays open."
            elif qualified in {"langgraph.checkpoint.sqlite.SqliteSaver", "langgraph.checkpoint.sqlite.SqliteSaver.from_conn_string"}:
                connection = value.args[0] if value.args else next(
                    (kw.value for kw in value.keywords if kw.arg in {"conn", "conn_string"}), None)
                medium = _sqlite_medium(project, owner, connection)
                title = "Task progress in SQLite"
                detail = {"disk": "This configuration saves conversation checkpoints in a local database file. A later session can reopen the saved conversation using the same database and conversation ID.",
                          "memory": "This configuration keeps its SQLite checkpoints in memory for this connection.",
                          "unknown": "This configuration uses SQLite. The connection supplied at runtime determines whether checkpoints survive a restart."}[medium]
            else:
                continue
            condition = next((f"{name.lower()} equals {value}" for _, name, equal, value in guards if equal), None)
            if condition:
                detail += f" This path applies when {condition}."
            sources = [location(m, n) for m, n in chain]
            if condition:
                for m, n in chain:
                    sources.extend(location(m, parent.test) for _, parent in _parents(m, n)
                                   if isinstance(parent, ast.If) and isinstance(parent.test, ast.Compare)
                                   and any(isinstance(v, ast.Constant) and v.value == guard_value
                                           for v in parent.test.comparators for _, _, _, guard_value in guards))
            add(title, detail, sources)
        if not facts and not (isinstance(expr, ast.Constant) and expr.value in (None, False)):
            add("Task progress storage", "The caller supplies the checkpoint store. Its lifetime is determined at runtime.",
                [location(home, expr)], "runtime")

    if "backend" in settings:
        home, expr = settings["backend"]
        owner, value = project.resolve(home, expr, certain=True)
        if isinstance(value, ast.Call) and imported_name(owner, value.func) in {
                "deepagents.backends.FilesystemBackend", "deepagents.backends.filesystem.FilesystemBackend"}:
            root = next((kw.value for kw in value.keywords if kw.arg == "root_dir"), None)
            scoped = _task_folder(project, owner, root)
            detail = ("Working files stay on disk. When the launcher supplies a task ID, it can use a separate folder for each task."
                      if scoped else "The filesystem backend keeps working files on disk, separately from conversation checkpoints.")
            if scoped:
                prefix = scoped[-1][1].left
                if isinstance(prefix, ast.BinOp) and isinstance(prefix.op, ast.Div):
                    part = prefix.right
                    if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.isidentifier():
                        detail += f" The folder path ends in {part.value}/<task ID>."
            add("Working files on disk", detail, [location(owner, value), *(location(m, n) for m, n in scoped)])
        elif not (isinstance(expr, ast.Constant) and expr.value is None):
            add("Working file storage", "The backend is selected by Python. Its storage location is determined at runtime.",
                [location(home, expr)], "runtime")
    return facts
