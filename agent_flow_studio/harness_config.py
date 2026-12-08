"""Describe guidance and controls explicitly connected to a Deep Agents declaration."""

import ast
import re
from pathlib import Path

from .deep_agents import imported_name


def location(module, node):
    source = {"path": module.relative, "line": node.lineno}
    if module.cell_lines is not None:
        source["cell"], source["line"] = module.cell_lines[node.lineno - 1]
    return source


def factory_settings(project, module, call):
    """Expand literal configuration dictionaries without importing the project."""
    settings = {}
    unknown = False

    def expand(home, node, seen):
        nonlocal unknown
        if isinstance(node, ast.Call):
            entries = [(kw.arg, kw.value) for kw in node.keywords]
        else:
            entries = [(key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else key, expr)
                       for key, expr in zip(node.keys, node.values)]
        for key, expr in entries:
            if isinstance(key, str):
                settings[key] = home, expr
                continue
            if key is not None:  # A computed dictionary key can shadow an earlier literal.
                settings.clear()
                unknown = True
                continue
            owner, value = project.resolve(home, expr, certain=True)
            if isinstance(value, ast.Dict) and value not in seen:
                expand(owner, value, seen | {value})
            else:
                # A later dynamic dictionary unpack may override earlier keys.
                if isinstance(node, ast.Dict):
                    settings.clear()
                unknown = True

    expand(module, call, {call})
    return settings, unknown


def _literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return None


def _safe_path(root, raw):
    # Deep Agents uses virtual paths rooted at the backend. Look only for a repo copy.
    part = Path(raw.lstrip("/"))
    if not part.parts or any(p.startswith(".") for p in part.parts):
        return None
    result = root / part
    try:
        return result if result.resolve() == result else None
    except (OSError, ValueError, RuntimeError):
        return None


def _prose_lines(lines):
    fence = None
    metadata = bool(lines and lines[0].strip() == "---")
    for line, raw in enumerate(lines, 1):
        text = raw.strip()
        if metadata:
            if line > 1 and text == "---":
                metadata = False
            continue
        marker = re.match(r"^(`{3,}|~{3,})", text)
        if marker:
            if fence is None:
                fence = marker[1]
            elif text.startswith(fence) and not text.lstrip(fence[0]):
                fence = None
            continue
        if not fence and text and not text.startswith(("#", ">", "|", "<")) and not raw.startswith(("    ", "\t")):
            yield line, text


def _doc_facts(project, path, skill, sources):
    relative = path.relative_to(project.root)
    if (path.suffix.lower() != ".md" or any(part.startswith(".") for part in relative.parts)
            or re.search(r"secret|credential|password|private[_-]?key|token", str(relative), re.I)):
        return
    try:
        if not path.is_file() or path.resolve() != path:
            return
        with path.open("rb") as stream:
            lines = stream.read(32768).decode("utf-8-sig", errors="replace").splitlines()
    except (OSError, ValueError, RuntimeError):
        return
    derived = relative.as_posix()
    heading = next(((i, s[2:].strip()) for i, s in enumerate(lines, 1) if s.startswith("# ")), (1, path.stem))
    title = ("Skill · " if skill else "Handbook · ") + heading[1][:120]
    prose = list(_prose_lines(lines))
    bullets = [(i, match[1]) for i, line in prose
               if (match := re.match(r"\s*(?:[-*]|\d+\.)\s+(.+)", line))]
    summary = next(((i, line.removeprefix("description:").strip()) for i, line in enumerate(lines[:20], 1)
                    if skill and line.startswith("description:")), None)
    if summary is None and bullets:
        summary = bullets[0][0], " ".join(text for _, text in bullets[:2])
    line, detail = summary or (heading[0], f"Repository copy at {derived}.")
    yield dict(layer="context", title=title, detail=detail[:360], evidence="instruction",
               sources=[*sources, {"path": derived, "line": line}])
    for line, text in prose:
        if re.search(r"\b(?:review|approval|approve|approved by)\b", text, re.I):
            detail = re.sub(r"^(?:[-*]|\d+\.)\s+", "", text)
            yield dict(layer="boundaries", title="Written review guidance", detail=detail[:480], evidence="instruction",
                       sources=[*sources, {"path": derived, "line": line}])
            break


def _settings_sequence(project, module, expr):
    """Return the items of a literal sequence, including straight-line append/extend calls."""
    home, value = project.resolve(module, expr, certain=True)
    if isinstance(value, (ast.List, ast.Tuple)):
        return [(home, item) for item in value.elts]
    if not isinstance(expr, ast.Name) or value is not expr:
        return None
    scope = module.scope(expr)
    key = scope, expr.id
    prior = [v for v in module.bindings.get(key, ()) if v.lineno < expr.lineno]
    if not prior or module.parents.get(module.parents[prior[-1]]) is not scope:
        return None
    initial = prior[-1]
    writes = [ln for ln in module.collection_writes.get(key, ()) if initial.lineno <= ln <= expr.lineno]
    changes = [c for c in module.calls if c.lineno in writes and isinstance(c.func, ast.Attribute)
               and isinstance(c.func.value, ast.Name) and c.func.value.id == expr.id
               and c.func.attr in {"extend", "append"} and len(c.args) == 1 and not c.keywords
               and isinstance(module.parents[c], ast.Expr) and module.parents.get(module.parents[c]) is scope]
    if not writes or sorted(writes) != sorted(c.lineno for c in changes):
        return None
    # Follow the original binding, never a dynamic mutation or aliased collection.
    if isinstance(initial, ast.Name):
        return None
    owner, base = project.resolve(module, initial, certain=True)
    if not isinstance(base, (ast.List, ast.Tuple)):
        return None
    result = [(owner, item) for item in base.elts]
    for change in changes:
        if change.func.attr == "append":
            result.append((module, change.args[0]))
        else:
            owner, extra = project.resolve(module, change.args[0], certain=True)
            if not isinstance(extra, (ast.List, ast.Tuple)):
                return None
            result.extend((owner, item) for item in extra.elts)
    return result


def configuration_facts(project, module, call):
    settings, unknown = factory_settings(project, module, call)
    facts = []
    registration = location(module, call)

    def add(layer, title, detail, home, expr, evidence="code", action=None):
        source = location(home, expr)
        fact = dict(layer=layer, title=title, detail=detail, evidence=evidence,
                    sources=[registration] if registration == source else [registration, source])
        if action is not None:
            fact["action"] = action
        facts.append(fact)
        return fact

    if unknown:
        add("context", "Additional settings", "Python supplies additional configuration when the agent starts.",
            module, call, "runtime")

    for field, (home, expr) in settings.items():
        owner, value = project.resolve(home, expr, certain=True)
        if isinstance(value, ast.Constant) and value.value is None:
            continue
        if field == "system_prompt":
            prompt = _literal(value)
            add("context", "Agent instructions", prompt[:480] if isinstance(prompt, str)
                else "Python supplies the instructions when the agent starts.", owner, value,
                "instruction" if isinstance(prompt, str) else "runtime")
        elif field in {"memory", "skills"}:
            items = _settings_sequence(project, home, expr)
            if items is None:
                add("context", "Reference material", f"Python selects the {field} sources at runtime.", home, expr, "runtime")
                continue
            for item_home, item in items:
                doc_home, doc = project.resolve(item_home, item, certain=True)
                raw = _literal(doc)
                if not isinstance(raw, str):
                    add("context", "Reference material", "Python supplies this path at runtime.", item_home, item, "runtime")
                    continue
                skill = field == "skills"
                fact = add("context", "Skill directory" if skill else "Handbook path",
                           f"The agent is configured to read {'procedures under' if skill else 'guidance from'} {raw}.",
                           doc_home, doc)
                path = _safe_path(project.root, raw)
                if path is None:
                    continue
                try:
                    docs = (sorted(child / "SKILL.md" for child in path.iterdir()
                                   if not child.name.startswith(".") and not child.is_symlink() and child.is_dir())
                            if skill else [path])
                    for candidate in docs:
                        facts.extend(_doc_facts(project, candidate, skill, fact["sources"]))
                except (OSError, ValueError):
                    continue
        elif field == "interrupt_on":
            if not isinstance(value, ast.Dict):
                add("boundaries", "Approval settings", "Python selects which actions pause for review.", home, expr, "runtime")
                continue
            gates, unresolved = factory_settings(project, owner, value)
            if unresolved:
                add("boundaries", "Approval settings", "Python supplies other approval settings at runtime.", owner, value, "runtime")
            for action, (gate_home, gate) in gates.items():
                rule_home, rule = project.resolve(gate_home, gate, certain=True)
                if isinstance(rule, ast.Constant) and rule.value is False:
                    continue
                decisions = None
                if isinstance(rule, ast.Dict):
                    options, _ = factory_settings(project, rule_home, rule)
                    if "allowed_decisions" in options:
                        _, choices = project.resolve(*options["allowed_decisions"], certain=True)
                        decisions = _literal(choices)
                valid = isinstance(decisions, list) and decisions and all(
                    isinstance(d, str) and d in {"approve", "reject", "edit", "respond"} for d in decisions)
                if (isinstance(rule, ast.Constant) and rule.value is True) or valid:
                    detail = "When this action is available, the agent pauses for a person to review it."
                    if valid:
                        choices = " or ".join(decisions) if len(decisions) < 3 else ", ".join(decisions[:-1]) + ", or " + decisions[-1]
                        detail += " The reviewer can choose " + choices + "."
                    add("boundaries", "Approval for “" + action.replace("_", " ").capitalize() + "”",
                        detail, rule_home, rule, action=action)
                else:
                    add("boundaries", "Review setting for " + action.replace("_", " "),
                        "The available review decisions could not be established from source.", rule_home, rule, "runtime", action)
        elif field in {"permissions", "middleware"}:
            items = _settings_sequence(project, home, expr)
            if items is None:
                add("boundaries", "Runtime configuration", f"Python supplies {field} when the agent starts.", home, expr, "runtime")
                continue
            for item_home, item in items:
                control_home, control = project.resolve(item_home, item, certain=True)
                if not isinstance(control, ast.Call):
                    continue
                name = imported_name(control_home, control.func)
                options = {kw.arg: _literal(project.resolve(control_home, kw.value, certain=True)[1]) for kw in control.keywords}
                if field == "permissions" and name in {"deepagents.middleware.filesystem.FilesystemPermission", "deepagents.FilesystemPermission"}:
                    paths, ops = options.get("paths"), options.get("operations")
                    mode = options.get("mode")
                    if mode in ("allow", "deny") and all(isinstance(v, list) and v and all(isinstance(s, str) for s in v)
                                                         for v in (paths, ops)):
                        verb = "allows" if mode == "allow" else "denies"
                        detail = f"When this is the first matching file rule, it {verb} {', '.join(ops)} on {', '.join(paths)}."
                        add("boundaries", "File access rule", detail, control_home, control)
                if field == "middleware" and name in {"langchain.agents.middleware.ModelCallLimitMiddleware",
                                                       "langchain.agents.middleware.model_call_limit.ModelCallLimitMiddleware"}:
                    for key, span in (("run_limit", "run"), ("thread_limit", "conversation thread")):
                        limit = options.get(key)
                        if type(limit) is int:
                            add("boundaries", "Model call limit", f"This agent allows up to {limit} model calls per {span}.",
                                control_home, control)
    return facts
