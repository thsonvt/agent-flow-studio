"""Read agent declarations as syntax. Inspected projects are never imported."""

import ast
import hashlib
import io
import json
import os
import sys
import tokenize
from pathlib import Path

from .deep_agents import deep_graph
from .variants import variants

SKIP = {"node_modules", "venv", "env", "__pycache__", "site-packages", "build", "dist"}
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE = FUNCTION + (ast.ClassDef, ast.Module)
RELATIONS = {
    "handoffs": ("handoff", "Hands off to"),
    "tools": ("tool", "Calls tool"),
    "input_guardrails": ("input_guardrail", "Checks input"),
    "output_guardrails": ("output_guardrail", "Checks output"),
}
COLLECTION_MUTATORS = {"append", "extend", "insert", "remove", "pop", "clear", "update", "popitem",
                       "setdefault", "sort", "reverse"}


def fields(call):
    return {kw.arg: kw.value for kw in call.keywords}


def arguments(call):
    return call.args[0] if call.args else None


def source_contains_comment(code):
    return any(token.type == tokenize.COMMENT for token in tokenize.generate_tokens(io.StringIO("(" + code + ")").readline))


def parse_notebook_cell(source, filename):
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Only mask lines Python rejects: a leading % or ! can be literal text in a string.
    while True:
        try:
            return ast.parse("\n".join(lines), filename=filename)
        except SyntaxError as error:
            i = (error.lineno or 0) - 1
            if not (0 <= i < len(lines) and lines[i].lstrip().startswith(("%", "!"))):
                raise
            lines[i] = lines[i][:len(lines[i]) - len(lines[i].lstrip())] + "pass"


def notebook_source(path, notebook, *, strict=False):
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        raise ValueError("Expected a notebook with a cells array.")
    metadata = notebook.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("Invalid notebook metadata.")
    for field, key in (("language_info", "name"), ("kernelspec", "language")):
        info = metadata.get(field, {})
        if not isinstance(info, dict):
            raise ValueError("Invalid notebook language metadata.")
        if info.get(key) and str(info[key]).lower() != "python":
            raise ValueError("Only Python notebooks are supported.")

    tree = ast.Module(body=[], type_ignores=[])
    chunks, locations = [], []
    for cell_number, cell in enumerate(notebook["cells"], 1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source")
        if isinstance(source, list) and all(isinstance(s, str) for s in source):
            source = "".join(source)
        if not isinstance(source, str):
            if strict:
                raise ValueError(f"Cell {cell_number} has invalid source.")
            print(f"Skipped {path.name} cell {cell_number}: invalid source", file=sys.stderr)
            continue
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        if source.lstrip().startswith("%%"):
            continue
        try:
            parsed = parse_notebook_cell(source, f"{path.name} cell {cell_number}")
        except SyntaxError as error:
            if strict:
                raise ValueError(f"Cell {cell_number}: {error.msg}") from error
            print(f"Skipped {path.name} cell {cell_number}: {error}", file=sys.stderr)
            continue
        ast.increment_lineno(parsed, len(locations))
        tree.body.extend(parsed.body)
        chunks.append(source + "\n")
        locations.extend((cell_number, i) for i in range(1, source.count("\n") + 2))
    return "".join(chunks), tree, locations


class Module:
    def __init__(self, project, path, *, strict=False):
        self.path = path
        self.relative = path.relative_to(project).as_posix()
        self.cell_lines = None
        if path.suffix == ".ipynb":
            raw = path.read_bytes()
            self.revision = hashlib.sha256(raw).hexdigest()
            self.text, self.tree, self.cell_lines = notebook_source(path, json.loads(raw.decode("utf-8-sig")), strict=strict)
        else:
            with tokenize.open(path) as stream:
                self.text = stream.read()
            self.tree = ast.parse(self.text, filename=self.relative)
        self.parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self.bindings = {}
        self.collection_writes = {}
        self.sdk = {}
        self.imports = {}
        self.import_names = {}
        self.updates = []
        self.calls = []
        for node in sorted(ast.walk(self.tree), key=lambda n: getattr(n, "lineno", 0)):
            mutated = None
            if isinstance(node, ast.AugAssign):
                mutated = node.target
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                mutated = node.value
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in COLLECTION_MUTATORS:
                mutated = node.func.value
            if isinstance(mutated, ast.Name):
                self.collection_writes.setdefault((self.scope(node), mutated.id), []).append(node.lineno)
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    name = alias.asname or alias.name
                    qualified = "." * node.level + (node.module or "") + "." + alias.name
                    self.import_names.setdefault((self.scope(node), name), []).append((node, qualified))
                    if node.module in ("agents", "agents.agent") and not node.level:
                        self.sdk[name] = alias.name
                    else:
                        self.imports[name] = (node, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.asname or alias.name.split(".")[0]
                    qualified = alias.name if alias.asname else name
                    self.import_names.setdefault((self.scope(node), name), []).append((node, qualified))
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

    def lookup(self, node, *, certain=False):
        scope = self.scope(node)
        line = node.lineno
        while True:
            values = self.bindings.get((scope, node.id), ())
            for value in reversed(values):
                if value.lineno <= line:
                    if certain:
                        stmt = value if isinstance(value, FUNCTION) else self.parents[value]
                        if self.parents.get(stmt) is not scope:
                            return node  # A branch or loop controls this binding.
                        if any(value.lineno <= write <= line for write in self.collection_writes.get((scope, node.id), ())):
                            return node
                    return value
            if certain and (values or isinstance(scope, FUNCTION) and any(
                    isinstance(arg, ast.arg) and arg.arg == node.id for arg in ast.walk(scope.args))):
                return node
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
        source = {"path": self.relative, "line": node.lineno,
                  "code": ast.get_source_segment(self.text, node) or ast.unparse(node)}
        if self.cell_lines is not None:
            source["cell"], source["line"] = self.cell_lines[node.lineno - 1]
            source["revision"] = self.revision
        return source


class Project:
    def __init__(self, root, *, review=False):
        self.root = root.resolve()
        self.scan_root = self.root
        self.review = review
        self.modules = {}

    def load(self, path):
        if path not in self.modules:
            self.modules[path] = None
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(self.root):
                try:
                    self.modules[path] = Module(self.root, path, strict=self.review)
                except (SyntaxError, OSError, ValueError) as error:
                    if self.review:
                        raise ValueError(f"Could not analyze {path.relative_to(self.root)}: {error}") from error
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

    def resolve(self, module, expression, seen=frozenset(), *, certain=False):
        if expression is None or expression in seen:
            return module, expression
        seen = seen | {expression}
        if isinstance(expression, ast.Name):
            bound = module.lookup(expression, certain=certain)
            target = (module, bound) if bound else self.imported(module, expression.id)
            if target:
                return self.resolve(*target, seen, certain=certain)
        if isinstance(expression, ast.Call) and isinstance(expression.func, ast.Name):
            # Follow simple no-argument factories. Calls with configuration require runtime context.
            if not expression.args and not expression.keywords:
                home, fn = self.resolve(module, expression.func, seen, certain=certain)
                if isinstance(fn, FUNCTION) and (not certain or not fn.decorator_list):
                    returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and home.scope(n) is fn]
                    if len(returns) == 1 and returns[0] in fn.body:
                        return self.resolve(home, returns[0].value, seen, certain=certain)
        return module, expression

    def display(self, module, expression, *, certain=False):
        if expression is None:
            return ""
        _, value = self.resolve(module, expression, certain=certain)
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
        if text["instructions"]:
            _, instructions = project.resolve(home, config.get("instructions"), certain=True)
            if not isinstance(instructions, ast.Constant) or not isinstance(instructions.value, str):
                text["instructions_dynamic"] = True
        model = config.get("model")
        editable = (isinstance(model, ast.Constant) and (model.value is None or isinstance(model.value, str))
                    or model is None and None not in config and not call.args)
        if isinstance(model, ast.Constant) and model.value is None:
            text["model"] = ""
        if editable and home.cell_lines is not None:
            editable = (sum(a.lineno == call.lineno for a in home.agents) == 1
                        and (model is None or not source_contains_comment(ast.get_source_segment(home.text, model))))
        scope = home.scope(call)
        if isinstance(scope, FUNCTION):
            text["builder"] = scope.name
        if project.review:
            _, resolved_name = project.resolve(home, config.get("name") or arguments(call))
            if not isinstance(resolved_name, ast.Constant) or not isinstance(resolved_name.value, str):
                text["unresolved"] = True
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

    def tool_alias(home, expression):
        _, configured = project.resolve(home, expression)
        if isinstance(configured, ast.Constant) and configured.value is None:
            return {}
        alias = {"tool_name": project.display(home, expression)}
        if project.review and not (isinstance(configured, ast.Constant) and isinstance(configured.value, str)):
            alias["unresolved_tool_name"] = True
        return alias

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
                if "tool_name" in cfg:
                    extra.update(tool_alias(home, cfg["tool_name"]))
                if "tool_description" in cfg:
                    extra["description"] = project.display(home, cfg["tool_description"])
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
                dest = node(owner, item, "guardrail", ast.unparse(item), unresolved=True,
                            description="Guardrail implementation is resolved at runtime.")
        elif kind == "tool" and isinstance(value, FUNCTION):
            if project.review:
                for decorator in value.decorator_list:
                    if isinstance(decorator, ast.Call) and home.sdk_name(decorator.func) == "function_tool":
                        override = fields(decorator).get("name_override")
                        if override is not None:
                            extra.update(tool_alias(home, override))
            dest = node(home, value, "tool", value.name, description=ast.get_docstring(value) or "")
        else:
            dest = node(owner, item, "reference", ast.unparse(item), description="Declared reference. Its implementation could not be resolved from this source.")
        if key is not None:
            if project.review:
                extra["registration_source"] = owner.source(item)
            edge(key, dest, kind, label, **extra)
        return dest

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
    if module.cell_lines is not None and not has_entry:
        routes = [e for e in edges if e["kind"] == "handoff"]
        origins = {e["from"] for e in routes} - {e["to"] for e in routes}
        if len(origins) == 1:
            root, = origins
    run_variants = variants(project, module, nodes, edges, connect, RELATIONS)
    return dict(variants=run_variants, id="source:" + module.relative, label=module.relative, root=root, has_entry=has_entry, nodes=list(nodes.values()), edges=edges)


def source_paths(search_root):
    if search_root.is_file():
        if search_root.suffix in {".py", ".ipynb"}:
            yield search_root
        return
    for directory, names, files in os.walk(search_root):
        names[:] = sorted(name for name in names if name not in SKIP and not name.startswith(".")
                          and not (Path(directory, name) / ".git").exists())
        for name in sorted(files):
            if name.endswith((".py", ".ipynb")):
                yield Path(directory, name)


def discover(project: Path, covered=None, *, directory=None, review=False):
    if not review:
        from .harness import attach_harness

    project = Path(project)
    if project.is_file():
        index = Project(project.parent, review=review)
        search_root = index.root / project.name
    else:
        index = Project(project, review=review)
        search_root = index.root
    if directory is not None:
        search_root = Path(directory).resolve()
    if not search_root.is_relative_to(index.root):
        raise ValueError("The scan directory must belong to the project.")
    index.scan_root = search_root
    workflows = []
    for path in source_paths(search_root):
        module = index.load(path)
        if module:
            flow = graph(index, module, covered or set())
            if flow:
                if not review:
                    attach_harness(index, flow)
                workflows.append(flow)
            declarations = None if review else {}
            deep = deep_graph(index, module, covered or set(), declarations)
            if deep:
                if not review:
                    attach_harness(index, deep, declarations)
                workflows.append(deep)
    return workflows
