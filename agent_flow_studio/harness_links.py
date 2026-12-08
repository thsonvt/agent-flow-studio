"""Follow direct calls in the scanned source to find configuration supplied by callers."""

import ast

from .variants import positional


def project_modules(project):
    from .source import source_paths

    if not hasattr(project, "_harness_modules"):
        paths = source_paths(project.scan_root)
        project._harness_modules = tuple(module for path in paths
                                         if path.suffix == ".py" and (module := project.load(path)))
    return project._harness_modules


def callers(project, module, fn):
    if not hasattr(project, "_harness_callers"):
        by_function = {}
        for owner in project_modules(project):
            for call in owner.calls:
                if not isinstance(call.func, ast.Name):
                    continue
                home, target = project.resolve(owner, call.func, certain=True)
                if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    by_function.setdefault((home, target), []).append((owner, call))
        project._harness_callers = by_function
    return project._harness_callers.get((module, fn), ())


def supplied_argument(fn, name, call):
    """Return the argument expression or None when expansion makes its binding unknown."""
    if any(isinstance(item, ast.Starred) for item in call.args) or any(k.arg is None for k in call.keywords):
        return None
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    for param, value in zip(positional(fn), call.args):
        if param.arg == name:
            return value


def argument_values(project, module, expr):
    """Return possible concrete values from connected call sites, keeping source provenance."""
    pending = [(module, expr)]
    visited = set()
    results = []
    while pending:
        owner, value = pending.pop()
        if value is None or (owner, value) in visited:
            continue
        visited.add((owner, value))
        home, resolved = project.resolve(owner, value, certain=True)
        if not isinstance(resolved, ast.Name):
            results.append((home, resolved))
            continue
        scope = home.scope(resolved)
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = positional(scope) + scope.args.kwonlyargs
        if resolved.id not in {p.arg for p in params} or home.bindings.get((scope, resolved.id)):
            continue
        for caller, call in callers(project, home, scope):
            actual = supplied_argument(scope, resolved.id, call)
            if actual is not None:
                pending.append((caller, actual))
    return list(dict.fromkeys(results))
