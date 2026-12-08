"""Map explicitly configured LangChain Deep Agents without executing their source."""

import ast

from .variants import positional, single_return

FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
FACTORIES = {"deepagents.create_deep_agent", "deepagents.graph.create_deep_agent"}
SPEC_TYPES = {
    f"{prefix}.{name}" for prefix in ("deepagents", "deepagents.middleware.subagents")
    for name in ("SubAgent", "CompiledSubAgent", "AsyncSubAgent")
}


def imported_name(module, expr):
    """Resolve direct imports and qualified aliases in the scope containing the call."""
    if isinstance(expr, ast.Attribute):
        base = imported_name(module, expr.value)
        return f"{base}.{expr.attr}" if base else None
    if not isinstance(expr, ast.Name):
        return None
    scope, line = module.scope(expr), expr.lineno
    while True:
        key = scope, expr.id
        imports = module.import_names.get(key, ())
        latest = next(((stmt, name) for stmt, name in reversed(imports) if stmt.lineno <= line), None)
        bound = module.bindings.get(key, ())
        if latest:
            stmt, name = latest
            if module.parents[stmt] is scope and not any(stmt.lineno <= v.lineno <= line for v in bound):
                return name
            return None
        if bound or imports or (isinstance(scope, FUNCTION) and any(
                isinstance(arg, ast.arg) and arg.arg == expr.id for arg in ast.walk(scope.args))):
            return None
        if scope is module.tree:
            return None
        scope, line = module.scope(scope), float("inf")


def config_fields(expr):
    """Preserve unknown ** expansions as references in the graph."""
    if isinstance(expr, ast.Dict):
        return [(key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else None, value)
                for key, value in zip(expr.keys, expr.values)]
    return [(kw.arg, kw.value) for kw in expr.keywords]


def helper_spec(project, module, expr):
    """Follow a direct dictionary-returning helper, binding positional and named arguments."""
    home, value = project.resolve(module, expr, certain=True)
    bindings = {}
    if isinstance(value, ast.Call) and imported_name(home, value.func) not in SPEC_TYPES:
        caller, call = home, value
        home, fn = project.resolve(caller, call.func, certain=True)
        if not isinstance(fn, ast.FunctionDef) or fn.decorator_list:
            return None
        params = positional(fn)
        if (len(call.args) > len(params) or any(isinstance(arg, ast.Starred) for arg in call.args)
                or any(kw.arg is None for kw in call.keywords)):
            return None
        defaults = list(zip(params[len(params) - len(fn.args.defaults):], fn.args.defaults))
        defaults += list(zip(fn.args.kwonlyargs, fn.args.kw_defaults))
        bindings = {(fn, arg.arg): (home, default) for arg, default in defaults if default is not None}
        bindings.update(((fn, arg.arg), (caller, supplied)) for arg, supplied in zip(params, call.args))
        bindings.update(((fn, kw.arg), (caller, kw.value)) for kw in call.keywords)
        home, value = project.resolve(home, single_return(home, fn), certain=True)
    if isinstance(value, ast.Dict) or isinstance(value, ast.Call) and imported_name(home, value.func) in SPEC_TYPES:
        return home, value, bindings


def deep_graph(project, module, covered, declarations=None):
    if "deepagents" not in module.text:
        return None
    calls = [call for call in module.calls if (module.relative, call.lineno) not in covered
             and imported_name(module, call.func) in FACTORIES]
    if not calls:
        return None

    nodes, edges = {}, []

    def node(home, expr, kind, name, *, key=None, **info):
        key = key or f"{kind}:{home.relative}:{expr.lineno}:{expr.col_offset}"
        nodes[key] = dict(id=key, kind=kind, name=name, source=home.source(expr), **info)
        return key

    def edge(start, end, kind, label, home, registration):
        relation = {"from": start, "to": end, "kind": kind, "label": label}
        if project.review:
            relation["registration_source"] = home.source(registration)
        if relation not in edges:
            edges.append(relation)

    def agent(home, declaration, fallback, bindings, identity):
        def argument(expr):
            if isinstance(expr, ast.Name):
                parameter = home.scope(expr), expr.id
                if parameter in bindings and not any(
                        value.lineno <= expr.lineno for value in home.bindings.get(parameter, ())):
                    return bindings[parameter]
            return home, expr

        entries = config_fields(declaration)
        cfg = dict(entries)
        if isinstance(declaration, ast.Call) and imported_name(home, declaration.func) in FACTORIES:
            for field, arg in zip(("model", "tools"), declaration.args):
                cfg.setdefault(field, arg)

        def text(field):
            owner, expr = argument(cfg.get(field))
            if isinstance(expr, ast.Constant) and expr.value is None:
                return ""
            return project.display(owner, expr, certain=True)

        owner, name = argument(cfg.get("name"))
        _, name = project.resolve(owner, name, certain=True)
        static_name = isinstance(name, ast.Constant) and isinstance(name.value, str) and name.value
        key = node(home, declaration, "agent", name.value if static_name else fallback, key=identity,
                   description=text("description"), model=text("model"), instructions=text("system_prompt"),
                   model_editable=False)
        if declarations is not None:
            declarations[key] = home, declaration
        scope = home.scope(declaration)
        if isinstance(scope, FUNCTION):
            nodes[key]["builder"] = scope.name
        if cfg.get("name") is not None and not static_name:
            nodes[key]["unresolved"] = True

        for field, expression in entries:
            if field is None:
                ref = node(home, expression, "reference", "**" + ast.unparse(expression),
                           description="Python supplies additional settings at runtime.")
                edge(key, ref, "reference", "Uses configuration", home, expression)

        for field, kind, label in (("tools", "tool", "Calls tool"), ("subagents", "subagent", "Delegates to")):
            collection = cfg.get(field)
            if collection is None:
                continue
            owner, expr = argument(collection)
            items_home, items = project.resolve(owner, expr, certain=True)
            if isinstance(items, ast.Constant) and items.value is None:
                continue
            if not isinstance(items, (ast.List, ast.Tuple)):
                ref = node(owner, expr, "reference", ast.unparse(expr),
                           description=f"Python selects these {field} at runtime.")
                edge(key, ref, kind, label, owner, expr)
                continue
            for item in items.elts:
                src, value = (argument(item) if items_home is home else (items_home, item))
                resolved_home, resolved = project.resolve(src, value, certain=True)
                if kind == "tool" and isinstance(resolved, FUNCTION):
                    dest = node(resolved_home, resolved, "tool", resolved.name,
                                description=ast.get_docstring(resolved) or "")
                elif kind == "subagent" and (spec := helper_spec(project, src, value)):
                    spec_home, spec_expr, params = spec
                    # The same parameterized helper can describe different specialists at its call sites.
                    identifier = f"agent:{resolved_home.relative}:{resolved.lineno}:{resolved.col_offset}"
                    dest = identifier if identifier in nodes else agent(
                        spec_home, spec_expr, ast.unparse(value), params, identifier)
                else:
                    dest = node(src, value, "reference", ast.unparse(value),
                                description="Python resolves this registration at runtime.")
                edge(key, dest, kind, label, items_home, item)
        return key

    roots = []
    for call in calls:
        parent, scope = module.parents[call], module.scope(call)
        name = scope.name if isinstance(scope, FUNCTION) else f"Deep agent at line {module.source(call)['line']}"
        if isinstance(parent, (ast.Assign, ast.AnnAssign)):
            target = parent.targets[0] if isinstance(parent, ast.Assign) else parent.target
            if isinstance(target, ast.Name):
                name = target.id
        roots.append(agent(module, call, name, {}, None))
    return dict(id="deepagents:" + module.relative, label=module.relative, framework="LangChain Deep Agents",
                root=roots[0], has_entry=False, variants=[], nodes=list(nodes.values()), edges=edges)
