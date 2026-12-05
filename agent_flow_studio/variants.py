"""Project static string-dispatch branches onto their reachable agent declarations."""

import ast


def single_return(module, fn):
    returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and module.scope(n) is fn]
    if len(returns) == 1 and returns[0] in fn.body:
        return returns[0].value


def positional(fn):
    return fn.args.posonlyargs + fn.args.args


def module_names(runner, expr, seen=frozenset()):
    """Trace a module alias/parameter through local calls back to its import."""
    if expr is None or expr in seen:
        return
    seen = seen | {expr}
    if isinstance(expr, ast.Name):
        scope = runner.scope(expr)
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for i, param in enumerate(positional(scope)):
                if param.arg == expr.id:
                    for call in runner.calls:
                        if isinstance(call.func, ast.Name) and runner.lookup(call.func) is scope:
                            actual = next((kw.value for kw in call.keywords if kw.arg == param.arg), None)
                            yield from module_names(runner, actual or (call.args[i] if i < len(call.args) else None), seen)
                    return
        bound = runner.lookup(expr)
        if bound is not None:
            yield from module_names(runner, bound, seen)
            return
        for stmt in runner.tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    if (alias.asname or alias.name) == expr.id:
                        prefix = ""
                        if isinstance(stmt, ast.ImportFrom):
                            prefix = "." * stmt.level + (stmt.module + "." if stmt.module else "")
                        yield prefix + alias.name
    elif isinstance(expr, ast.Call):
        if isinstance(expr.func, ast.Name):
            fn = runner.lookup(expr.func)
            if isinstance(fn, ast.FunctionDef):
                yield from module_names(runner, single_return(runner, fn), seen)
                return
        if ast.unparse(expr.func) == "importlib.import_module" and expr.args:
            name = expr.args[0]
            if isinstance(name, ast.Name):
                name = runner.lookup(name)
            candidates = (name.body, name.orelse) if isinstance(name, ast.IfExp) else (name,)
            for candidate in candidates:
                if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str):
                    if not candidate.value.startswith(".") or any(
                        isinstance(v, ast.Name) and v.id == "__package__"
                        for v in [*expr.args[1:2], *(k.value for k in expr.keywords if k.arg == "package")]
                    ):
                        yield candidate.value


def targets_module(project, runner, name, module):
    levels = len(name) - len(name.lstrip("."))
    parts = name[levels:].split(".")
    if not all(part.isidentifier() for part in parts):
        return False
    if levels > len(runner.path.parents):
        return False
    bases = [runner.path.parents[levels - 1]] if levels else [project.root, project.root / "src"]
    return any(module.path in (base.joinpath(*parts).with_suffix(".py"), base.joinpath(*parts, "__init__.py"))
               for base in bases)


def cli_choices(runner):
    choices = set()
    for call in runner.calls:
        if (isinstance(call.func, ast.Attribute) and call.func.attr == "add_argument"
                and any(isinstance(a, ast.Constant) and a.value == "--variant" for a in call.args)):
            values = next((k.value for k in call.keywords if k.arg == "choices"), None)
            if isinstance(values, (ast.List, ast.Tuple)):
                choices.update(v.value for v in values.elts if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return choices


def branch_labels(test, choices):
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return ()
    selector = test.left
    if (isinstance(selector, ast.Call) and isinstance(selector.func, ast.Attribute)
            and selector.func.attr in ("upper", "lower", "casefold") and not selector.args and not selector.keywords):
        selector = selector.func.value
    if not isinstance(selector, ast.Name) or selector.id != "variant":
        return ()
    value = test.comparators[0]
    if isinstance(test.ops[0], ast.In) and isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        values = value.elts
    elif isinstance(test.ops[0], ast.Eq):
        values = [value]
    elif isinstance(test.ops[0], ast.In) and isinstance(value, ast.Constant) and isinstance(value.value, str):
        # Python's `in ("NAME")` is substring membership. Only claim the full name
        # when the CLI choices make that comparison unambiguous.
        return [value.value] if {c for c in choices if c in value.value} == {value.value} else ()
    else:
        return ()
    return [v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str)
            and v.value and (not choices or v.value in choices)]


def branches(fn, choices):
    if not any(arg.arg == "variant" for arg in positional(fn)):
        return []
    result = []
    for statement in fn.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
            continue
        if isinstance(statement, ast.Raise):
            break
        while isinstance(statement, ast.If):
            labels = branch_labels(statement.test, choices)
            body = statement.body
            if not labels or len(body) != 1 or not isinstance(body[0], ast.Return):
                return []
            call = body[0].value
            if not isinstance(call, ast.Call) or call.args or call.keywords:
                return []
            result.extend((label, call.func) for label in labels)
            if not statement.orelse:
                break
            if len(statement.orelse) != 1 or not isinstance(statement.orelse[0], ast.If):
                return []
            statement = statement.orelse[0]
        else:
            return []
    return result if len({name for name, _ in result}) > 1 else []


def builder(project, runner, target, module):
    if isinstance(target, ast.Name):
        home, fn = project.resolve(runner, target)
        if home is module:
            return fn
    if isinstance(target, ast.Attribute) and any(
        targets_module(project, runner, name, module) for name in module_names(runner, target.value)
    ):
        matches = module.bindings.get((module.tree, target.attr), ())
        if len(matches) == 1:
            return matches[0]


def fixed_argument(module, expr, bound):
    if not isinstance(expr, ast.Name):
        return module, expr
    fn = module.scope(expr)
    if expr.id in bound:
        if all(n is expr or n.lineno > expr.lineno for n in ast.walk(fn)
               if isinstance(n, ast.Name) and n.id == expr.id):
            return bound[expr.id]
        return module, expr
    values = module.bindings.get((fn, expr.id), ())
    if len(values) == 1 and module.parents[values[0]] in fn.body:
        # Another use could mutate or replace the value before it reaches the builder.
        uses = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == expr.id]
        if len(uses) == 2 and module.lookup(expr) is values[0]:
            return module, values[0]
    return module, expr


def entry(project, module, fn, supplied, seen=frozenset()):
    """Follow straight-line factory returns and carry explicit arguments to the leaf."""
    if fn in seen or fn.args.vararg or fn.args.kwarg:
        return
    params = positional(fn)
    defaults = dict(zip([p.arg for p in reversed(params)], reversed(fn.args.defaults)))
    defaults.update((p.arg, v) for p, v in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if v is not None)
    bound = {k: (module, v) for k, v in defaults.items()}
    bound.update(supplied)
    if {p.arg for p in [*params, *fn.args.kwonlyargs]} != bound.keys():
        return
    result = single_return(module, fn)
    if isinstance(result, ast.Name):
        values = module.bindings.get((fn, result.id), ())
        if len(values) != 1 or module.parents[values[0]] not in fn.body:
            return
        result = module.lookup(result)
    if result in module.agents:
        return result, bound
    if not isinstance(result, ast.Call) or not isinstance(result.func, ast.Name):
        return
    home, nested = project.resolve(module, result.func)
    if home is not module or not isinstance(nested, ast.FunctionDef):
        return
    params = positional(nested)
    if len(result.args) > len(params) or any(k.arg is None for k in result.keywords):
        return
    kwargs = {p.arg: v for p, v in zip(params, result.args)}
    kwargs.update((k.arg, k.value) for k in result.keywords)
    actual = {k: fixed_argument(module, v, bound) for k, v in kwargs.items()}
    return entry(project, module, nested, actual, seen | {fn})


def forwarded_guardrail(module, spread, bindings):
    """Recognize an empty kwargs dict with one optional guardrail assignment."""
    if not isinstance(spread, ast.Name):
        return
    fn = module.scope(spread)
    initial = module.lookup(spread)
    if not isinstance(initial, ast.Dict) or initial.keys or module.parents[initial] not in fn.body:
        return
    uses = [n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == spread.id]
    if len(uses) != 3:  # initialization, item assignment, **expansion
        return
    writes = [module.parents[n] for n in uses if isinstance(module.parents[n], ast.Subscript)]
    if len(writes) != 1:
        return
    target = writes[0]
    statement = module.parents[target]
    if (not isinstance(statement, ast.Assign) or statement.targets != [target]
            or not isinstance(statement.value, ast.Name) or statement.value.id not in bindings
            or not isinstance(target.slice, ast.Constant) or target.slice.value not in ("input_guardrails", "output_guardrails")):
        return
    param = statement.value.id
    guard = module.parents[statement]
    if (not isinstance(guard, ast.If) or guard not in fn.body or guard.orelse
            or ast.unparse(guard.test) != f"{param} is not None"
            or not initial.lineno < guard.lineno < spread.lineno or guard.body[-1] is not statement):
        return
    # Support the common single-item-to-list normalization used by the lab builder.
    normalize = f"if not isinstance({param}, list):\n    {param} = [{param}]"
    if [ast.unparse(s) for s in guard.body[:-1]] not in ([], [normalize]):
        return
    guard_nodes = set(ast.walk(guard))
    if any(n not in guard_nodes for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == param):
        return
    return target.slice.value, bindings[param]


def view(name, call, bindings, module, root, nodes, edges, connect, relations):
    variant_edges = list(edges)
    base_count = len(edges)
    for kw in call.keywords:
        if kw.arg is None:
            rule = forwarded_guardrail(module, kw.value, bindings)
        elif kw.arg in ("input_guardrails", "output_guardrails") and isinstance(kw.value, ast.Name) and kw.value.id in bindings:
            rule = kw.arg, fixed_argument(module, kw.value, bindings)
        else:
            continue
        if not rule:
            continue  # Preserve the overview's source reference for dynamic configuration.
        field, (home, value) = rule
        if isinstance(value, ast.Constant) and value.value is None:
            items = []
        elif isinstance(value, (ast.List, ast.Tuple)):
            items = value.elts
        else:
            if kw.arg is not None:
                return None  # An unresolved direct parameter could already look concrete in the overview.
            continue
        kind, label = relations[field]
        if kw.arg is None:
            ref = f"reference:{module.relative}:{kw.value.lineno}:{kw.value.col_offset}"
            variant_edges = [e for e in variant_edges if (e["from"], e["to"]) != (root, ref)]
        else:
            variant_edges = [e for e in variant_edges if (e["from"], e["kind"]) != (root, kind)]
        for item in items:
            dest = connect(None, home, item, kind, label)
            variant_edges.append(dict(kind=kind, label=label, **{"from": root, "to": dest}))
    variant_edges.extend(edges[base_count:])  # Include evaluator edges from newly resolved registrations.
    visited, pending = set(), [root]
    while pending:
        node = pending.pop()
        if node not in visited:
            visited.add(node)
            pending.extend(e["to"] for e in variant_edges if e["from"] == node)
    return dict(name=name, root=root, nodes=[k for k in nodes if k in visited],
                edges=[e for e in variant_edges if e["from"] in visited])


def variants(project, module, nodes, edges, connect, relations):
    if module.cell_lines is not None:
        return []
    result = {}
    runners = [module]
    sibling = module.path.with_name("run.py")
    if sibling != module.path and sibling.is_file():
        runners.append(project.load(sibling))
    for runner in filter(None, runners):
        choices = cli_choices(runner)
        for fn in runner.tree.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for label, target in branches(fn, choices):
                factory = builder(project, runner, target, module)
                if not isinstance(factory, ast.FunctionDef):
                    continue
                found = entry(project, module, factory, {})
                if found:
                    agent, bindings = found
                    root = f"agent:{module.relative}:{agent.lineno}:{agent.col_offset}"
                    projected = view(label, agent, bindings, module, root, nodes, edges, connect, relations)
                    result[label] = projected if label not in result or projected == result[label] else None
    return [v for v in result.values() if v]
