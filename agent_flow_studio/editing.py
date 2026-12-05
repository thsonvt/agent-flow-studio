"""Preview and apply small, source-preserving edits to Python SDK agent declarations."""

import ast
import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import tokenize

from .source import notebook_source, parse_notebook_cell, source_contains_comment


TEXT_FIELDS = ("name", "instructions", "handoff_description", "model")
_LOCK = threading.Lock()


class StaleRevision(ValueError):
    """The file has changed since the editor was opened."""


def _file(project, relative):
    if not isinstance(relative, str):
        raise ValueError("Select a Python source file.")
    root = Path(project).resolve()
    path = Path(relative)
    if (path.is_absolute() or path.suffix not in {".py", ".ipynb"} or any(
        part.startswith(".") or part in {"__pycache__", "node_modules", "site-packages", "venv"}
        for part in path.parts
    )):
        raise ValueError("Select a Python file or notebook inside this project.")
    if root.is_file():
        if path != Path(root.name) or root.suffix != ".ipynb":
            raise ValueError("Select the open notebook.")
        root = root.parent
    candidate = root / path
    if candidate.resolve() != candidate or not candidate.is_file():
        raise ValueError("The selected file was moved, removed, or linked elsewhere.")
    return candidate


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _sdk_call(node, agents, modules):
    if not isinstance(node, ast.Call):
        return False
    target = node.func.value if isinstance(node.func, ast.Subscript) else node.func
    return (isinstance(target, ast.Name) and target.id in agents
            or isinstance(target, ast.Attribute) and target.attr == "Agent"
            and isinstance(target.value, ast.Name) and target.value.id in modules)


def _assigned(stmt):
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        return stmt.targets[0]
    if isinstance(stmt, ast.AnnAssign):
        return stmt.target
    return None


def _json_member(text, start, key):
    """Find a member in validated JSON so other notebook bytes remain untouched."""
    decode = json.JSONDecoder().raw_decode
    spaces = re.compile(r"[ \t\r\n]*").match
    pos = spaces(text, start + 1).end()
    index = 0
    found = None
    while text[pos] not in "]}":
        member = index
        if text[start] == "{":
            member, end = decode(text, pos)
            colon = spaces(text, end).end()
            pos = spaces(text, colon + 1).end()
        _, end = decode(text, pos)
        if member == key:
            found = pos, end
            if type(key) is int:
                break
        pos = spaces(text, end).end()
        if text[pos] == ",":
            pos = spaces(text, pos + 1).end()
        index += 1
    if found is None:
        raise ValueError("The selected notebook cell or its source is missing.")
    return found


class Declaration:
    def __init__(self, project, path, line, cell=None):
        self.path = _file(project, path)
        raw = self.path.read_bytes()
        self.revision = _hash(raw)
        self.cell = cell
        if self.path.suffix == ".ipynb":
            if type(cell) is not int or cell < 1:
                raise ValueError("Select a notebook cell.")
            self.encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
            self.document = raw.decode(self.encoding)
            notebook = json.loads(self.document)
            _, tree, locations = notebook_source(self.path, notebook)
            if type(line) is not int or (cell, line) not in locations:
                raise ValueError("Select a Python agent declaration in a notebook code cell.")
            self.cell_source = notebook["cells"][cell - 1]["source"]
            self.text = "".join(self.cell_source)
            absolute_line = locations.index((cell, line)) + 1
        else:
            if cell is not None:
                raise ValueError("Cell numbers apply to notebooks.")
            self.encoding = tokenize.detect_encoding(io.BytesIO(raw).readline)[0]
            self.text = raw.decode(self.encoding)
            tree = ast.parse(self.text)
            absolute_line = line
        self.lines = io.StringIO(self.text, newline="").readlines()
        # AST columns count UTF-8 bytes, independently of the file's original encoding.
        self.body = self.text.encode("utf-8")
        self.offsets = [0]
        for row in self.lines:
            self.offsets.append(self.offsets[-1] + len(row.encode("utf-8")))
        agents = set()
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in {"agents", "agents.agent"} and not node.level:
                agents.update(a.asname or a.name for a in node.names if a.name == "Agent")
            if isinstance(node, ast.Import):
                modules.update(a.asname or a.name for a in node.names if a.name == "agents")
        calls = [node for node in ast.walk(tree) if _sdk_call(node, agents, modules)]
        hits = [call for call in calls if call.lineno == absolute_line]
        if type(line) is not int or len(hits) != 1:
            raise ValueError("Select an unambiguous agent declaration.")
        self.call = hits[0]
        if cell is not None:
            ast.increment_lineno(self.call, line - absolute_line)
        self.kwargs = {kw.arg: kw.value for kw in self.call.keywords}
        self.fields = {}
        for key in TEXT_FIELDS:
            if cell is not None and key != "model":
                continue
            value = self.kwargs.get(key)
            if self.call.args and key not in self.kwargs:
                continue
            if value is None and None not in self.kwargs:
                self.fields[key] = ""
            elif key == "model" and isinstance(value, ast.Constant) and value.value is None:
                self.fields[key] = ""
            elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                if not source_contains_comment(ast.get_source_segment(self.text, value)):
                    self.fields[key] = value.value

        self.routes = {}
        self.selected = []
        self.binding = None
        self.late = None
        self.route_note = "Routing is defined by Python code in this declaration."
        if cell is not None:
            return
        self.parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        self.stmt = self.parents.get(self.call)
        scope = self.parents.get(self.stmt)
        if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            return
        binding = _assigned(self.stmt)
        if not isinstance(binding, ast.Name) or self.stmt.value is not self.call:
            return
        self.binding = binding.id
        self.statements = scope.body
        self.sites = {}
        for stmt in self.statements:
            variable = _assigned(stmt)
            if isinstance(variable, ast.Name) and getattr(stmt, "value", None) in calls:
                self.sites[variable.id] = stmt

        # A rebound variable is not a stable route to a particular agent.
        stores = {}
        for node in ast.walk(scope):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                stores[node.id] = stores.get(node.id, 0) + 1
        self.sites = {name: stmt for name, stmt in self.sites.items() if stores.get(name) == 1}
        if self.binding not in self.sites:
            return

        attrs = [n for n in ast.walk(scope) if isinstance(n, ast.Attribute) and n.attr == "handoffs"
                 and isinstance(n.value, ast.Name) and n.value.id == self.binding]
        if attrs:
            assignment = self.parents[attrs[0]]
            if (len(attrs) != 1 or assignment not in self.statements or assignment.lineno <= self.stmt.end_lineno
                    or _assigned(assignment) is not attrs[0]):
                return
            self.late = assignment
        original = self.late.value if self.late else self.kwargs.get("handoffs")
        if original is None and (self.call.args or None in self.kwargs):
            return
        if original is not None:
            if (not isinstance(original, (ast.List, ast.Tuple))
                    or not all(isinstance(item, ast.Name) and item.id in self.sites for item in original.elts)
                    or source_contains_comment(ast.get_source_segment(self.text, original))):
                return
            self.selected = [item.id for item in original.elts]
        if self.binding in self.selected:
            return

        start = self.late or self.stmt
        boundary = start.end_lineno
        if self.late is None:
            for stmt in self.statements[self.statements.index(start) + 1:]:
                if stmt not in self.sites.values():
                    break
                boundary = stmt.end_lineno
        for name, stmt in self.sites.items():
            if name == self.binding or stmt.end_lineno > boundary:
                continue
            keywords = {k.arg: k.value for k in stmt.value.keywords}
            title = keywords.get("name")
            self.routes[name] = title.value if isinstance(title, ast.Constant) and isinstance(title.value, str) else name
        if all(name in self.routes for name in self.selected):
            self.route_note = ""

    def metadata(self):
        return dict(revision=self.revision, source_code=ast.get_source_segment(self.text, self.call),
                    fields=self.fields, selected_routes=self.selected,
                    routes=[dict(id=key, label=value) for key, value in self.routes.items()],
                    routes_editable=not self.route_note, route_note=self.route_note)

    def span(self, node):
        return (self.offsets[node.lineno - 1] + node.col_offset,
                self.offsets[node.end_lineno - 1] + node.end_col_offset)

    def modified(self, fields, routes):
        if not isinstance(fields, dict) or fields.keys() - self.fields.keys():
            raise ValueError("Only editable text fields can be changed.")
        replacements = []
        keywords = []
        for name, value in fields.items():
            if not isinstance(value, str) or (name == "name" and not value.strip()):
                raise ValueError(f"Enter a valid {name.replace('_', ' ')}.")
            if value == self.fields[name]:
                continue
            literal = repr(value).encode(self.encoding, "backslashreplace").decode(self.encoding)
            if name == "model":
                if value != value.strip() or any(char.isspace() for char in value):
                    raise ValueError("Select a valid model identifier.")
                if not value:
                    literal = "None"  # The Agents SDK resolves its default model at runtime.
            if name in self.kwargs:
                replacements.append((*self.span(self.kwargs[name]), literal))
            else:
                keywords.append(f"{name}={literal}")

        if routes is not None:
            if (self.route_note or not isinstance(routes, list) or not all(isinstance(r, str) and r in self.routes for r in routes)
                    or len(set(routes)) != len(routes)):
                raise ValueError("Select available handoff destinations.")
            if routes != self.selected:
                value = "[" + ", ".join(routes) + "]"
                anchor = max([self.late or self.stmt] + [self.sites[r] for r in routes], key=lambda stmt: stmt.end_lineno)
                if anchor is self.late:
                    replacements.append((*self.span(self.late.value), value))
                elif anchor is self.stmt and "handoffs" in self.kwargs:
                    replacements.append((*self.span(self.kwargs["handoffs"]), value))
                elif anchor is self.stmt:
                    keywords.append("handoffs=" + value)
                else:
                    if self.late:
                        raise ValueError("This handoff assignment runs before the destination exists.")
                    end = self.offsets[anchor.end_lineno]
                    suffix = self.body[self.span(anchor)[1]:end].decode().strip()
                    if suffix and not suffix.startswith("#"):
                        raise ValueError("Split adjacent Python statements before connecting these agents.")
                    # New forward routes must be assigned only after both agents exist.
                    line = self.lines[anchor.lineno - 1]
                    indent = line[:len(line) - len(line.lstrip())]
                    newline = "\r\n" if "\r\n" in self.text else "\n"
                    prefix = "" if self.body[:end].endswith(b"\n") else newline
                    replacements.append((end, end, f"{prefix}{indent}{self.binding}.handoffs = {value}{newline}"))

        if keywords:
            if self.call.keywords:
                first = self.call.keywords[0]
                anchor = self.span(first)[0]
                prefix = self.body[self.offsets[first.lineno - 1]:anchor].decode()
                separator = ", " if prefix.strip() else (",\r\n" if "\r\n" in self.text else ",\n") + prefix
                replacements.append((anchor, anchor, separator.join(keywords) + separator))
            else:
                end = self.span(self.call)[1] - 1
                replacements.append((end, end, ", ".join(keywords)))
        updated = self.body
        for start, end, replacement in sorted(replacements, reverse=True):
            updated = updated[:start] + replacement.encode("utf-8") + updated[end:]
        text = updated.decode("utf-8")
        if self.cell is None:
            compile(text, str(self.path), "exec")
        else:
            parse_notebook_cell(text, f"{self.path.name} cell {self.cell}")
        return text

    def encode(self, text):
        if self.cell is None:
            return text.encode(self.encoding)
        start = len(self.document) - len(self.document.lstrip())
        for key in ("cells", self.cell - 1, "source"):
            start, end = _json_member(self.document, start, key)
        value = json.dumps(text, ensure_ascii=False)
        if isinstance(self.cell_source, list):
            # Keep the line layout of standard notebook files as well as compact JSON.
            prefix = re.match(r"\[([ \t\r\n]*)", self.document[start:end])[1]
            suffix = re.search(r"([ \t\r\n]*)\]$", self.document[start:end])[1]
            lines = [json.dumps(row, ensure_ascii=False) for row in io.StringIO(text, newline="")]
            value = "[" + prefix + ("," + (prefix or " ")).join(lines) + suffix + "]"
        return (self.document[:start] + value + self.document[end:]).encode(self.encoding)


def metadata(project, path, line, cell=None):
    location = {"path": path, "line": line}
    if cell is not None:
        location["cell"] = cell
    return {**location, **Declaration(project, path, line, cell).metadata()}


def change(project, payload, save=False):
    expected = {"path", "line", "cell", "revision", "fields", "selected_routes"}
    if not isinstance(payload, dict) or payload.keys() - expected or not {"path", "line", "revision"} <= payload.keys():
        raise ValueError("Invalid edit request.")
    relative = payload["path"]
    with _LOCK:
        if _hash(_file(project, relative).read_bytes()) != payload["revision"]:
            raise StaleRevision("The source file changed. Reload the flow before saving.")
        source = Declaration(project, relative, payload["line"], payload.get("cell"))
        if source.revision != payload["revision"]:
            raise StaleRevision("The source file changed. Reload the flow before saving.")
        if "selected_routes" in payload and payload["selected_routes"] is None:
            raise ValueError("Select available handoff destinations.")
        text = source.modified(payload.get("fields", {}), payload.get("selected_routes"))
        location = relative if source.cell is None else f"{relative} (cell {source.cell})"
        diff = "".join(difflib.unified_diff(source.text.splitlines(True), text.splitlines(True),
                                           fromfile="a/" + location, tofile="b/" + location))
        revision = source.revision
        if save and diff:
            data = source.encode(text)
            with tempfile.NamedTemporaryFile(dir=source.path.parent, delete=False) as temp:
                temp_path = Path(temp.name)
            try:
                temp_path.write_bytes(data)
                os.chmod(temp_path, stat.S_IMODE(source.path.stat().st_mode))
                if _hash(_file(project, relative).read_bytes()) != revision:
                    raise StaleRevision("The source file changed during this edit. Reload the flow.")
                os.replace(temp_path, source.path)
            finally:
                temp_path.unlink(missing_ok=True)
            revision = _hash(data)
        result = {"path": relative, "line": payload["line"], "revision": revision, "diff": diff, "saved": bool(save and diff)}
        if source.cell is not None:
            result["cell"] = source.cell
        return result
