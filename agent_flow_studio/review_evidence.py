"""Match changed source routes to caller and callee names in local SDK runs."""

from collections import defaultdict, deque
from itertools import islice


def _calls(observations):
    # Walk from roots, so a broken or cyclic parent chain cannot provide evidence.
    if not isinstance(observations, list) or len(observations) > 2000:
        return
    children = defaultdict(list)
    ids = set()
    for span in observations:
        if not isinstance(span, dict):
            return
        span_id, parent = span.get("id"), span.get("parentObservationId")
        if not isinstance(span_id, str) or not span_id or span_id in ids:
            return
        if parent is not None and not isinstance(parent, str):
            return
        ids.add(span_id)
        children[parent].append(span)

    pending = deque((root, None) for root in children[None])
    while pending:
        span, caller = pending.popleft()
        kind, name = span.get("type"), span.get("name")
        if kind == "AGENT":
            caller = name if isinstance(name, str) else None
        elif kind == "TOOL" and caller and isinstance(name, str):
            if name.startswith("handoff to "):
                yield "handoff", caller, name.removeprefix("handoff to ")
            else:
                yield "tool", caller, name
        pending.extend((child, caller) for child in children[span["id"]])


def _scope(run):
    source = run.get("source")
    if isinstance(source, dict) and isinstance(source.get("path"), str):
        variant = source.get("variant")
        if variant is None or isinstance(variant, str):
            return source["path"], variant or ""
    return None


def attach_evidence(report, runs):
    """Annotate a report using the first matching completed run, newest first."""
    if runs is None or not report["changes"]:
        return
    report["evidenceNote"] = (
        "Matches use caller and callee names within the same workflow and variant in the latest "
        "100 completed local runs. Git revisions and test coverage require separate verification."
    )
    candidates = defaultdict(list)
    for change in report["changes"]:
        if change["kind"] in {"tool", "handoff"}:
            scope = change["workflow"], change["variant"]
            route = change["kind"], change["from"], change["to"]
            candidates[scope, route].append(change)
    by_scope = defaultdict(dict)
    for (scope, route), matches in candidates.items():
        # Distinct source routes on opposite sides of the diff can share runtime names.
        if len(matches) == 1 and matches[0].get("traceMatchable") is True:
            by_scope[scope][route] = matches[0]
    if not by_scope:
        return
    try:
        summaries = runs.list()
    except (OSError, ValueError):
        report["evidenceNote"] = "Local run history could not be read."
        return
    unreadable = 0
    completed = (run for run in summaries if run.get("status") == "completed")
    for summary in islice(completed, 100):
        scope = _scope(summary)
        routes = by_scope.get(scope)
        if not routes:
            continue
        try:
            run = runs.get(summary["id"])
        except (OSError, ValueError):
            unreadable += 1
            continue
        if (run.get("id") != summary["id"] or run.get("status") != "completed"
                or _scope(run) != scope or run.get("startTime") != summary["startTime"]):
            continue
        for route in _calls(run.get("observations")):
            change = routes.pop(route, None)
            if change is not None:
                change["lastObserved"] = {"id": run["id"], "startTime": run["startTime"]}
        if not routes:
            del by_scope[scope]
            if not by_scope:
                break
    if unreadable:
        report["evidenceNote"] += f" Unreadable run records: {unreadable}."
