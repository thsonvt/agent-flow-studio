"""Compare the registrations visible in the static graph, independently of line numbers."""

from collections import Counter
from pathlib import Path

from .source import discover


def _identity(node):
    return node["source"]["path"], node.get("builder", ""), node["kind"], node["name"]


def collect_routes(project: Path):
    """Return routes for each known run variant, or all definitions for an unbranched workflow."""
    routes = {}
    warnings = set()
    for flow in discover(project, review=True):
        workflow = flow["label"]
        if flow.get("framework"):
            workflow += f" · {flow['framework']}"
        nodes = {node["id"]: node for node in flow["nodes"]}
        views = flow["variants"] or [{"name": "", "nodes": nodes.keys(), "edges": flow["edges"]}]
        for view in views:
            variant = view["name"]
            context = f"{workflow} ({variant})" if variant else workflow
            visible = [nodes[node_id] for node_id in view["nodes"]]
            identities = Counter(map(_identity, visible))
            names = Counter((node["kind"], node["name"]) for node in visible)
            dynamic = any(node["kind"] == "reference" or node.get("unresolved") for node in visible)
            dynamic = dynamic or any(edge.get("unresolved_tool_name") for edge in view["edges"])
            calls = Counter()
            for edge in view["edges"]:
                if edge["kind"] in ("tool", "agent_as_tool"):
                    tool_name = edge.get("tool_name") or nodes[edge["to"]]["name"]
                    calls[edge["from"], tool_name] += 1

            for edge in view["edges"]:
                caller, target = nodes[edge["from"]], nodes[edge["to"]]
                kind = edge["kind"]
                unavailable = [node["name"] for node in (caller, target)
                               if node["kind"] == "reference" or node.get("unresolved")]
                if edge.get("unresolved_tool_name"):
                    unavailable.append(edge["tool_name"])
                if unavailable:
                    warnings.add(f"{context}: runtime configuration could not be resolved for "
                                 + ", ".join(unavailable) + ".")
                    continue

                origin, destination = _identity(caller), _identity(target)
                if identities[origin] > 1 or identities[destination] > 1:
                    warnings.add(f"{context}: ambiguous declaration in {caller['name']} → {target['name']}.")
                    continue

                tool_name = edge.get("tool_name", "")
                key = (flow["id"], variant, origin, kind, destination, tool_name)
                location = edge.get("registration_source", caller["source"])
                trace_matchable = (
                    flow["id"].startswith("source:") and not dynamic
                    and names["agent", caller["name"]] == 1 and names[target["kind"], target["name"]] == 1
                    and (kind == "handoff" or (
                        kind == "tool" and calls[caller["id"], target["name"]] == 1
                        and (not tool_name or tool_name == target["name"])
                    ))
                )
                routes[key] = {
                    "workflow": workflow, "workflowId": flow["id"], "variant": variant, "kind": kind,
                    "from": caller["name"], "to": target["name"],
                    "fromBuilder": origin[1], "toBuilder": destination[1],
                    "fromPath": origin[0], "toPath": destination[0], "toolName": tool_name,
                    "source": {k: location[k] for k in ("path", "line", "cell") if k in location},
                    "traceMatchable": trace_matchable,
                }
    return routes, sorted(warnings)
