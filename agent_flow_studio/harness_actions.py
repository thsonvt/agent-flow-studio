"""Describe registered actions and the role filters connected to their tool collections."""

import ast
import re

from .deep_agents import FUNCTION, imported_name
from .harness_config import factory_settings, location
from .harness_links import argument_values
from .variants import positional, single_return


def _same(a, b):
    return a is not None and b is not None and ast.unparse(a) == ast.unparse(b)


def _iter_method(expr, name):
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == name and not expr.args and not expr.keywords):
        return expr.func.value


def _symbol(project, module, name, seen=frozenset()):
    """Find a local function/class, including imports re-exported by a package."""
    if (module, name) in seen:
        return None
    symbols = [node for node in module.tree.body
               if isinstance(node, (ast.ClassDef, *FUNCTION)) and node.name == name]
    if len(symbols) == 1:
        return module, symbols[0]
    ref = module.imports.get(name)
    if not ref:
        return None
    stmt, symbol = ref
    if module.parents[stmt] is not module.tree:
        return None
    if stmt.level:
        if stmt.level > len(module.path.parents):
            return None
        bases = (module.path.parents[stmt.level - 1],)
    else:
        bases = (project.root, project.root / "src")
    for base in bases:
        stem = base.joinpath(*(stmt.module or "").split("."))
        for path in (stem.with_suffix(".py"), stem / "__init__.py"):
            home = project.load(path)
            if home:
                return _symbol(project, home, symbol, seen | {(module, name)})
    return None


def _method(cls, name):
    matches = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name]
    if len(matches) == 1 and not matches[0].decorator_list:
        return matches[0]


def _policy_changed(scope, binding, initial):
    """A literal allowlist stops proving access after an in-place or conditional write."""
    def rooted(node):
        while isinstance(node, (ast.Attribute, ast.Subscript, ast.Name)):
            if ast.unparse(node) == binding:
                return True
            if isinstance(node, ast.Name):
                break
            node = node.value
        return False

    for node in ast.walk(scope):
        if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
            if node is not initial and rooted(node):
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and rooted(node.func.value):
            if node.func.attr not in {"items", "keys", "values", "get", "copy"}:
                return True
    return False


def _role_map(project, module, cls, expr, self_name):
    if isinstance(expr, ast.Attribute) and getattr(expr.value, "id", None) == self_name:
        init = _method(cls, "__init__")
        if not init or not positional(init):
            return None
        attr = positional(init)[0].arg + "." + expr.attr
        assignments = [(target, stmt.value) for stmt in init.body if isinstance(stmt, ast.Assign)
                       for target in stmt.targets if ast.unparse(target) == attr]
        if len(assignments) != 1:
            return None
        target, expr = assignments[0]
        for method in cls.body:
            if isinstance(method, FUNCTION) and positional(method):
                binding = positional(method)[0].arg + "." + target.attr
                if _policy_changed(method, binding, target):
                    return None
    if isinstance(expr, ast.DictComp) and len(expr.generators) == 1:
        gen = expr.generators[0]
        pair = gen.target
        if (gen.ifs or not isinstance(pair, ast.Tuple) or len(pair.elts) != 2
                or not _same(expr.key, pair.elts[0])):
            return None
        value = expr.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in {"set", "list", "tuple"}:
            if value.keywords or len(value.args) != 1 or module.lookup(value.func) or module.imports.get(value.func.id):
                return None
            value = value.args[0]
        if not _same(value, pair.elts[1]):
            return None
        expr = _iter_method(gen.iter, "items")
    home, literal = project.resolve(module, expr, certain=True)
    if not isinstance(literal, ast.Dict):
        return None
    assignment = home.parents.get(literal)
    if isinstance(assignment, (ast.Assign, ast.AnnAssign)):
        targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
        for target in targets:
            if isinstance(target, ast.Name) and _policy_changed(home.scope(assignment), target.id, target):
                return None
    roles = {}
    for key, names in zip(literal.keys, literal.values):
        if (not isinstance(key, ast.Constant) or not isinstance(key.value, str)
                or not isinstance(names, (ast.Set, ast.List, ast.Tuple))
                or not all(isinstance(item, ast.Constant) and isinstance(item.value, str) for item in names.elts)):
            return None
        roles[key.value] = {item.value for item in names.elts}
    return roles, location(home, literal)


def _tool(project, module, expr):
    home, fn = project.resolve(module, expr, certain=True)
    if isinstance(fn, ast.Name) and home.lookup(fn, certain=True) is None:
        found = _symbol(project, home, fn.id)
        if found:
            home, fn = found
    if not isinstance(fn, FUNCTION):
        return None
    name = fn.name
    if fn.decorator_list:
        if len(fn.decorator_list) != 1:
            return None
        dec, = fn.decorator_list
        decorator = dec.func if isinstance(dec, ast.Call) else dec
        if imported_name(home, decorator) not in {"langchain.tools.tool", "langchain_core.tools.tool"}:
            return None
        if isinstance(dec, ast.Call) and dec.args:
            if len(dec.args) != 1 or not isinstance(dec.args[0], ast.Constant) or not isinstance(dec.args[0].value, str):
                return None
            name = dec.args[0].value
    return name, home, fn


def _bound_definitions(project, module, call):
    """Recognize a tool binder mapping every input to a copy with its name preserved."""
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return None
    found = _symbol(project, module, call.func.id)
    if not found:
        return None
    home, fn = found
    if not isinstance(fn, ast.FunctionDef) or not positional(fn) or not call.args:
        return None
    result = single_return(home, fn)
    if not isinstance(result, ast.ListComp) or len(result.generators) != 1:
        return None
    gen, = result.generators
    mapped = result.elt
    if (gen.ifs or getattr(gen.iter, "id", None) != positional(fn)[0].arg
            or not isinstance(mapped, ast.Call) or len(mapped.args) != 1 or mapped.keywords
            or not _same(mapped.args[0], gen.target)):
        return None
    _, binder = project.resolve(home, mapped.func, certain=True)
    if not isinstance(binder, ast.FunctionDef) or not positional(binder):
        return None
    copy = single_return(home, binder)
    if (not isinstance(copy, ast.Call) or not isinstance(copy.func, ast.Attribute)
            or getattr(copy.func.value, "id", None) != positional(binder)[0].arg
            or copy.func.attr != "model_copy" or copy.args):
        return None
    update = next((kw.value for kw in copy.keywords if kw.arg == "update"), None)
    if (not isinstance(update, ast.Dict) or len(copy.keywords) != 1 or not all(
            isinstance(key, ast.Constant) and key.value in {"func", "handle_tool_error"} for key in update.keys)):
        return None
    wrappers = [value for key, value in zip(update.keys, update.values) if key.value == "func"]
    if wrappers:
        _, wrapper = project.resolve(home, wrappers[0], certain=True)
        if not isinstance(wrapper, ast.FunctionDef):
            return None
        target = positional(binder)[0].arg + ".func"
        returns = [ret for ret in ast.walk(wrapper) if isinstance(ret, ast.Return) and home.scope(ret) is wrapper]
        if len(returns) != 1 or not isinstance(returns[0].value, ast.Call) or ast.unparse(returns[0].value.func) != target:
            return None
    return project.resolve(module, call.args[0], certain=True)


def _catalog(project, module, cls, selector, expr):
    home, expr = project.resolve(module, expr, certain=True)
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
            and getattr(expr.func.value, "id", None) == positional(selector)[0].arg):
        source = _method(cls, expr.func.attr)
        if not source:
            return []
        home, expr = project.resolve(module, single_return(module, source), certain=True)
    if isinstance(expr, ast.Dict):
        return [(key.value, tool) for key, item in zip(expr.keys, expr.values)
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
                and (tool := _tool(project, home, item))]
    if not isinstance(expr, ast.DictComp) or len(expr.generators) != 1:
        return []
    gen, = expr.generators
    if (gen.ifs or not _same(gen.target, expr.value) or not isinstance(expr.key, ast.Attribute)
            or expr.key.attr != "name" or not _same(expr.key.value, gen.target)):
        return []
    home, items = project.resolve(home, gen.iter, certain=True)
    if isinstance(items, ast.Call):
        resolved = _bound_definitions(project, home, items)
        if not resolved:
            return []
        home, items = resolved
    if isinstance(items, (ast.Tuple, ast.List)):
        return [(tool[0], tool) for item in items.elts if (tool := _tool(project, home, item))]
    return []


def _role_tools(project, module, call):
    if not isinstance(call.func, ast.Attribute):
        return []
    candidates = argument_values(project, module, call.func.value)
    classes = set()
    for home, instance in candidates:
        if not isinstance(instance, ast.Call) or not isinstance(instance.func, ast.Name):
            return []
        found = _symbol(project, home, instance.func.id)
        if not found or not isinstance(found[1], ast.ClassDef):
            return []
        classes.add(found)
    if len(classes) != 1:
        return []
    home, cls = classes.pop()
    selector = _method(cls, call.func.attr)
    if not selector or len(positional(selector)) != 2:
        return []
    self_param, role = positional(selector)
    result = single_return(home, selector)
    if not isinstance(result, ast.ListComp) or len(result.generators) != 1:
        return []
    gen, = result.generators
    pair = gen.target
    if (not isinstance(pair, ast.Tuple) or len(pair.elts) != 2 or not _same(result.elt, pair.elts[1])
            or len(gen.ifs) != 1 or not isinstance(gen.ifs[0], ast.Compare)):
        return []
    check, = gen.ifs
    allowed = check.comparators[0]
    if (len(check.ops) != 1 or not isinstance(check.ops[0], ast.In) or not _same(check.left, pair.elts[0])
            or not isinstance(allowed, ast.Subscript) or getattr(allowed.slice, "id", None) != role.arg):
        return []
    policy = _role_map(project, home, cls, allowed.value, self_param.arg)
    if not policy:
        return []
    roles, source = policy
    supplied = None
    if len(call.args) == 1 and not call.keywords:
        supplied = call.args[0]
    elif not call.args and len(call.keywords) == 1 and call.keywords[0].arg == role.arg:
        supplied = call.keywords[0].value
    if supplied is None or isinstance(supplied, ast.Starred):
        return []
    _, fixed = project.resolve(module, supplied, certain=True)
    if isinstance(fixed, ast.Constant):
        roles = {r: names for r, names in roles.items() if r == fixed.value}
    facts = []
    for key, tool in _catalog(project, home, cls, selector, _iter_method(gen.iter, "items")):
        permitted = sorted(r for r, names in roles.items() if key in names)
        if permitted:
            facts.append(_action(*tool, [location(module, call), location(home, check), source], permitted))
    return facts


def _action(name, module, fn, sources, roles=None):
    title = name.replace("_", " ").strip().capitalize()
    doc = ast.get_docstring(fn)
    detail = doc.splitlines()[0][:240] if doc else "The agent can call this tool."
    evidence = "instruction" if doc else "code"
    sources = [*sources, location(module, fn)]
    # Only describe writes performed through a cursor tied to sqlite3.connect().
    for stmt in fn.body:
        if not isinstance(stmt, ast.With) or len(stmt.items) != 1:
            continue
        item, = stmt.items
        if (not isinstance(item.context_expr, ast.Call)
                or imported_name(module, item.context_expr.func) != "sqlite3.connect"):
            continue
        for command in stmt.body:
            operation = getattr(command, "value", None)
            if (not isinstance(operation, ast.Call) or not operation.args or not isinstance(operation.func, ast.Attribute)
                    or operation.func.attr != "execute" or not _same(operation.func.value, item.optional_vars)):
                continue
            sql = operation.args[0]
            match = isinstance(sql, ast.Constant) and isinstance(sql.value, str) and re.match(
                r'\s*INSERT(?:\s+OR\s+\w+)?\s+INTO\s+([\w]+)\b', sql.value, re.I)
            if match:
                table = match.group(1)
                evidence = "code"
                detail = f"Records an entry in the local SQLite table “{table}”."
                if table.lower() == "outbox":
                    title = "Record in the local outbox"
                    detail = "Records an entry in the local SQLite outbox."
                sources.append(location(module, sql))
                result = next((s.value for s in fn.body if isinstance(s, ast.Return)), None)
                if isinstance(result, ast.Dict) and any(
                        isinstance(k, ast.Constant) and k.value == "status"
                        and isinstance(v, ast.Constant) and v.value == "simulated_send"
                        for k, v in zip(result.keys, result.values)):
                    detail += " Its receipt reports a simulated send, without evidence of email delivery."
                    sources.append(location(module, result))
    return dict(layer="actions", title=title, detail=detail, evidence=evidence, action=name,
                sources=sources, **({"roles": roles} if roles is not None else {}))


def action_facts(project, module, call):
    settings, _ = factory_settings(project, module, call)
    tools = settings.get("tools")
    if tools is None and len(call.args) > 1:
        tools = module, call.args[1]
    if tools is None:
        return []
    home, expr = project.resolve(*tools, certain=True)
    if isinstance(expr, (ast.Tuple, ast.List)):
        facts = []
        for item in expr.elts:
            tool = _tool(project, home, item)
            if tool:
                facts.append(_action(*tool, [location(home, item)]))
            else:
                facts.append(dict(layer="actions", title="Tool chosen by the application", evidence="runtime",
                                  detail=ast.unparse(item), sources=[location(home, item)]))
        return facts
    if isinstance(expr, ast.Call):
        facts = _role_tools(project, home, expr)
        if facts:
            return facts
    source_home, source_expr = tools
    return [dict(layer="actions", title="Tools chosen by the application", evidence="runtime",
                 detail=ast.unparse(source_expr), sources=[location(source_home, source_expr)])]
