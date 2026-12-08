"""Assemble source-backed overview facts for each agent in the selected workflow."""

from .deep_agents import FACTORIES, imported_name
from .harness_actions import action_facts
from .harness_config import configuration_facts
from .harness_storage import storage_facts


def _location(source):
    return {k: source[k] for k in ("path", "line", "cell") if k in source}


def _graph_facts(nodes, edges, owners, deep, tool_owners=()):
    facts = {key: [] for key in owners if nodes[key]["kind"] == "agent"}
    if not deep:
        for key, items in facts.items():
            agent = nodes[key]
            if prompt := agent.get("instructions"):
                dynamic = agent.get("instructions_dynamic")
                items.append(dict(layer="context", title="Agent instructions",
                                  detail="The application supplies the instructions at runtime." if dynamic else prompt[:480],
                                  evidence="runtime" if dynamic else "instruction", sources=[_location(agent["source"])]))
    for edge in edges:
        owner = edge["from"]
        if owner not in facts:
            continue
        target = nodes[edge["to"]]
        kind, name = edge["kind"], target["name"]
        runtime = target["kind"] == "reference" or target.get("unresolved")
        layer = "actions"
        if kind in {"handoff", "subagent", "agent_as_tool"}:
            if runtime:
                title, detail = "Agent chosen at runtime", f"The application selects the destination using {name}."
            else:
                title = ("Hand work to " if kind == "handoff" else "Ask ") + name
                detail = (target.get("description") or target.get("handoff_description")
                          or ("This agent can hand over the conversation." if kind == "handoff"
                              else "This agent can delegate a task and use the result."))
        elif kind == "tool":
            if owner in tool_owners:
                continue
            title = "Tool chosen at runtime" if runtime else name.replace("_", " ").capitalize()
            detail = name if runtime else target.get("description") or "Available to this agent."
        elif kind in {"input_guardrail", "output_guardrail"}:
            layer = "boundaries"
            title = "Check incoming requests" if kind == "input_guardrail" else "Check outgoing responses"
            detail = f"Registered check: {name}."
        else:
            continue
        sources = [_location(edge.get("registration_source", nodes[owner]["source"]))]
        destination = _location(target["source"])
        if destination not in sources:
            sources.append(destination)
        fact = dict(layer=layer, title=title, detail=detail[:480],
                    evidence="runtime" if runtime else "code", sources=sources)
        if kind == "tool" and not runtime:
            fact["action"] = edge.get("tool_name") or name
        facts[owner].append(fact)
    return facts


def attach_harness(project, flow, declarations=None):
    nodes = {node["id"]: node for node in flow["nodes"]}
    deep = declarations is not None
    details = {}
    tool_owners = set()
    for key, (module, expr) in (declarations or {}).items():
        configured = configuration_facts(project, module, expr)
        if imported_name(module, getattr(expr, "func", None)) in FACTORIES:
            actions = action_facts(project, module, expr)
            if actions:
                tool_owners.add(key)
                configured.extend(actions)
            configured.extend(storage_facts(project, module, expr))
        details[key] = configured
    facts = _graph_facts(nodes, flow["edges"], nodes, deep, tool_owners)
    for key, items in details.items():
        facts[key].extend(items)
    flow["harness"] = facts
    for variant in flow.get("variants", []):
        variant["harness"] = _graph_facts(nodes, variant["edges"], variant["nodes"], deep)
