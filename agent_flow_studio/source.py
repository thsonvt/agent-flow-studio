"""Read OpenAI Agents SDK declarations as syntax. Inspected projects are never imported."""

import ast
import os
import sys
import tokenize
from pathlib import Path

SKIP = {"node_modules", "venv", "env", "__pycache__", "site-packages", "build", "dist"}
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE = FUNCTION + (ast.ClassDef, ast.Module)
RELATIONS = {
    "handoffs": ("handoff", "Hands off to"),
    "tools": ("tool", "Calls tool"),
    "input_guardrails": ("input_guardrail", "Checks input"),
    "output_guardrails": ("output_guardrail", "Checks output"),
}


def fields(call):
    return {kw.arg: kw.value for kw in call.keywords}


def arguments(call):
    return call.args[0] if call.args else None


class Module:
    def __init__(self, project, path):
        self.path = path
        self.relative = path.relative_to(project).as_posix()
        with tokenize.open(path) as stream:
            self.text = stream.read()
        self.tree = ast.parse(self.text, filename=self.relative)
        self.parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self.bindings = {}
        self.sdk = {}
        self.imports = {}
        self.updates = []
        self.calls = []
        for node in sorted(ast.walk(self.tree), key=lambda n: getattr(n, "lineno", 0)):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    name = alias.asname or alias.name
                    if node.module in ("agents", "agents.agent") and not node.level:
                        self.sdk[name] = alias.name
                    else:
                        self.imports[name] = (node, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "agents":
                        self.sdk[alias.asname or alias.name] = ""
            elif isinstance(node, FUNCTION):
                self.bind(node, node.name, node)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name):
                        self.bind(node, target.id, node.value)
                    elif isinstance(target, ast.Attribute) and target.attr in RELATIONS:
                        self.updates.append((target, node, "replace", node.value))
            elif isinstance(node, ast.Call):
                self.calls.append(node)
                method = node.func
                if (isinstance(method, ast.Attribute) and method.attr in {"append", "extend"}
                        and isinstance(method.value, ast.Attribute) and method.value.attr in RELATIONS
                        and len(node.args) == 1 and not node.keywords):
                    self.updates.append((method.value, self.parents[node], method.attr, node.args[0]))
        self.agents = [call for call in self.calls if self.sdk_name(call.func) == "Agent"]

    def scope(self, node):
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, SCOPE):
                return node
        return self.tree

    def bind(self, node, name, value):
        self.bindings.setdefault((self.scope(node), name), []).append(value)

    def lookup(self, node):
        scope = self.scope(node)
        line = node.lineno
        while True:
            values = self.bindings.get((scope, node.id), ())
            for value in reversed(values):
                if value.lineno <= line:
                    return value
            if scope is self.tree:
                return None
            scope = self.scope(scope)
            line = float("inf")

    def sdk_name(self, expression):
        if isinstance(expression, ast.Subscript):
            expression = expression.value
        if isinstance(expression, ast.Name):
            return self.sdk.get(expression.id)
        if isinstance(expression, ast.Attribute) and isinstance(expression.value, ast.Name):
            if self.sdk.get(expression.value.id) == "":
                return expression.attr
        return None

    def source(self, node):
        return {"path": self.relative, "line": node.lineno,
                "code": ast.get_source_segment(self.text, node) or ast.unparse(node)}


class Project:
    def __init__(self, root):
        self.root = root.resolve()
        self.modules = {}

    def load(self, path):
        if path not in self.modules:
            self.modules[path] = None
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(self.root):
                try:
                    self.modules[path] = Module(self.root, path)
                except (SyntaxError, OSError, UnicodeError) as error:
                    print(f"Skipped {path.relative_to(self.root)}: {error}", file=sys.stderr)
        return self.modules[path]

    def imported(self, module, name):
        ref = module.imports.get(name)
        if not ref:
            return None
        statement, symbol = ref
        if statement.level:
            bases = [module.path.parents[statement.level - 1]] if statement.level <= len(module.path.parents) else []
        else:
            bases = [self.root, self.root / "src"]
        for base in bases:
            target = base.joinpath(*(statement.module or "").split("."))
            paths = [target / "__init__.py"]
            if statement.module:
                paths.insert(0, target.with_suffix(".py"))
            for path in paths:
                imported = self.load(path)
                if imported:
                    values = imported.bindings.get((imported.tree, symbol), ())
                    if len(values) == 1:
                        return imported, values[0]
        return None

    def resolve(self, module, expression, seen=frozenset()):
        if expression is None or expression in seen:
            return module, expression
        seen = seen | {expression}
        if isinstance(expression, ast.Name):
            bound = module.lookup(expression)
            target = (module, bound) if bound else self.imported(module, expression.id)
            if target:
                return self.resolve(*target, seen)
        if isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name):
            # Follow simple no-argument factories. Calls with configuration require runtime context.
            if not expression.args and not expression.keywords:
                home, fn = self.resolve(module, expression.func, seen)
                if isinstance(fn, FUNCTION):
                    returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and home.scope(n) is fn]
                    if len(returns) == 1 and returns[0] in fn.body:
                        return self.resolve(home, returns[0].value, seen)
        return module, expression

    def display(self, module, expression):
        if expression is None:
            return ""
        _, value = self.resolve(module, expression)
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        return ast.unparse(expression)


def graph(project, module, covered):
    if not module.agents or all((module.relative, call.lineno) in covered for call in module.agents):
        return None
    nodes, edges = {}, []

    def node(home, expr, kind, name, key=None, **data):
        key = key or f"{kind}:{home.relative}:{expr.lineno}:{expr.col_offset}"
        nodes[key] = dict(id=key, kind=kind, name=name, source=home.source(expr), **data)
        return key

    def edge(start, target, kind, label, **data):
        item = {"from": start, "to": target, "kind": kind, "label": label, **data}
        if item not in edges:
            edges.append(item)

    def agent(home, call):
        key = f"agent:{home.relative}:{call.lineno}:{call.col_offset}"
        if key in nodes:
            return key
        config = fields(call)
        name = project.display(home, config.get("name") or arguments(call)) or f"Agent at line {call.lineno}"
        text = {field: project.display(home, config.get(field)) for field in ("instructions", "handoff_description", "model")}
        model = config.get("model")
        editable = (isinstance(model, ast.Constant) and (model.value is None or isinstance(model.value, str))
                    or model is None and None not in config and not call.args)
        if isinstance(model, ast.Constant) and model.value is None:
            text["model"] = ""
        node(home, call, "agent", name, description="", model_editable=editable, **text)
        attachments = {field: expr for field, expr in config.items() if field in RELATIONS}
        for kw in call.keywords:
            if kw.arg is None:
                reference = node(home, kw.value, "reference", "**" + ast.unparse(kw.value),
                                 description="Additional agent settings are supplied by Python.")
                edge(key, reference, "reference", "Uses configuration")
        additions = {}
        for target, statement, operation, value in home.updates:
            if home.scope(target) is home.scope(call) and project.resolve(home, target.value)[1] is call:
                if home.parents.get(statement) is home.scope(target):
                    if operation == "replace":
                        attachments[target.attr] = value
                        additions.pop(target.attr, None)
                    else:
                        additions.setdefault(target.attr, []).append((operation, value))
                else:
                    ref = node(home, statement, "reference", ast.unparse(target),
                               description="This registration depends on a branch in the Python code.")
                    edge(key, ref, "reference", "Conditional registration")
        for field, expr in attachments.items():
            owner, values = project.resolve(home, expr)
            kind, label = RELATIONS[field]
            if not isinstance(values, (ast.List, ast.Tuple)):
                ref = node(home, expr, "reference", ast.unparse(expr),
                           description="Python determines the members of this collection at runtime.")
                edge(key, ref, kind, label)
                continue
            for item in values.elts:
                connect(key, owner, item, kind, label)
        for field, mutations in additions.items():
            kind, label = RELATIONS[field]
            for operation, expr in mutations:
                if operation == "append":
                    connect(key, home, expr, kind, label)
                else:
                    owner, items = project.resolve(home, expr)
                    if isinstance(items, (ast.List, ast.Tuple)):
                        for item in items.elts:
                            connect(key, owner, item, kind, label)
                    else:
                        ref = node(home, expr, "reference", ast.unparse(expr),
                                   description="Python determines the additional destinations at runtime.")
                        edge(key, ref, kind, label)
        return key

    def connect(key, owner, item, kind, label):
        home, value = project.resolve(owner, item)
        extra = {}
        if isinstance(value, ast.Call):
            cfg = fields(value)
            if kind == "handoff" and home.sdk_name(value.func) == "handoff":
                if "tool_description_override" in cfg:
                    extra["description"] = project.display(home, cfg["tool_description_override"])
                extra["registration_source"] = home.source(value)
                if "on_handoff" in cfg:
                    extra["on_handoff"] = ast.unparse(cfg["on_handoff"])
                home, value = project.resolve(home, cfg.get("agent") or arguments(value))
            elif kind == "tool" and isinstance(value.func, ast.Attribute) and value.func.attr == "as_tool":
                kind, label = "agent_as_tool", "Calls agent as tool"
                for prop, field in (("tool_name", "tool_name"), ("description", "tool_description")):
                    if field in cfg:
                        extra[prop] = project.display(home, cfg[field])
                home, value = project.resolve(home, value.func.value)
        if value in home.agents:
            dest = agent(home, value)
        elif "guardrail" in kind:
            registration = None
            guard_kind = "InputGuardrail" if kind == "input_guardrail" else "OutputGuardrail"
            if isinstance(value, ast.Call) and home.sdk_name(value.func) == guard_kind:
                registration = (home, value)
                home, value = project.resolve(home, fields(value).get("guardrail_function") or arguments(value))
            if isinstance(value, FUNCTION):
                if registration is None:
                    for decorator in value.decorator_list:
                        fn = decorator.func if isinstance(decorator, ast.Call) else decorator
                        if home.sdk_name(fn) == kind:
                            registration = (home, decorator)
                detail = {}
                guard_id = None
                if registration:
                    reg_home, reg = registration
                    detail["registration_source"] = reg_home.source(reg)
                    guard_id = f"guardrail:{reg_home.relative}:{reg.lineno}:{reg.col_offset}"
                    parallel = fields(reg).get("run_in_parallel") if isinstance(reg, ast.Call) else None
                    if kind == "input_guardrail" and parallel is None:
                        detail["blocking"] = False
                    elif kind == "input_guardrail" and isinstance(parallel, ast.Constant) and type(parallel.value) is bool:
                        detail["blocking"] = not parallel.value
                dest = node(home, value, "guardrail", value.name, key=guard_id, instructions="",
                            description=ast.get_docstring(value) or "", **detail)
                for check in ast.walk(value):
                    if isinstance(check, ast.Call) and isinstance(check.func, ast.Attribute) and check.func.attr in ("run", "run_sync") and home.sdk_name(check.func.value) == "Runner":
                        check_home, target = project.resolve(home, arguments(check) or fields(check).get("starting_agent"))
                        if target in check_home.agents:
                            edge(dest, agent(check_home, target), "evaluates", "Runs evaluator")
            else:
                dest = node(owner, item, "guardrail", ast.unparse(item), description="Guardrail implementation is resolved at runtime.")
        elif kind == "tool" and isinstance(value, FUNCTION):
            dest = node(home, value, "tool", value.name, description=ast.get_docstring(value) or "")
        else:
            dest = node(owner, item, "reference", ast.unparse(item), description="Declared reference. Its implementation could not be resolved from this source.")
        if key is not None:
            edge(key, dest, kind, label, **extra)

    has_entry = False
    root = agent(module, module.agents[0])
    for call in module.agents[1:]:
        agent(module, call)
    # A factory may pass a guardrail through **kwargs. Surface its declaration even when ownership is dynamic.
    for call in module.calls:
        registration_kind = {"InputGuardrail": "input_guardrail", "OutputGuardrail": "output_guardrail"}.get(module.sdk_name(call.func))
        if registration_kind:
            connect(None, module, call, registration_kind, "")
    for call in module.calls:
        if isinstance(call.func, ast.Attribute) and call.func.attr in ("run", "run_sync", "run_streamed") and module.sdk_name(call.func.value) == "Runner" and module.scope(call) is module.tree:
            home, target = project.resolve(module, arguments(call) or fields(call).get("starting_agent"))
            if target in home.agents:
                root = agent(home, target)
                has_entry = True
                break
    return dict(id="source:" + module.relative, label=module.relative, root=root, has_entry=has_entry, nodes=list(nodes.values()), edges=edges)


def discover(project: Path, covered=None, *, directory=None):
    index = Project(project)
    workflows = []
    search_root = Path(directory).resolve() if directory is not None else index.root
    if not search_root.is_relative_to(index.root):
        raise ValueError("The scan directory must belong to the project.")
    for directory, names, files in os.walk(search_root):
        names[:] = sorted(name for name in names if name not in SKIP and not name.startswith(".")
                          and not (Path(directory, name) / ".git").exists())
        for name in sorted(files):
            if name.endswith(".py"):
                module = index.load(Path(directory, name))
                if module:
                    flow = graph(index, module, covered or set())
                    if flow:
                        workflows.append(flow)
    return workflows
