import unittest
from unittest.mock import Mock

from agent_flow_studio.review_evidence import attach_evidence


def change(kind="handoff", target="ComplaintsAgent", **overrides):
    return {"workflow": "router.py", "variant": "TRIAGE", "kind": kind, "from": "OrdersAgent",
            "to": target, "traceMatchable": True, **overrides}


def span(id, type, name, parent=None):
    return {"id": id, "type": type, "name": name, "parentObservationId": parent}


def run(id, spans, **overrides):
    return {"id": id, "startTime": "2026-01-01T00:00:00Z", "status": "completed",
            "source": {"path": "router.py", "variant": "TRIAGE"}, "observations": spans, **overrides}


def history(*runs):
    store = Mock()
    store.list.return_value = [{key: value for key, value in item.items() if key != "observations"}
                               for item in runs]
    store.get.side_effect = {item["id"]: item for item in runs}.__getitem__
    return store


class EvidenceTests(unittest.TestCase):
    def test_latest_matching_run_per_route_using_nearest_agent(self):
        spans = [span("handoff", "TOOL", "handoff to ComplaintsAgent", "turn"),
                 span("turn", "SPAN", "Turn 2", "orders"),
                 span("orders", "AGENT", "OrdersAgent", "central"),
                 span("central", "AGENT", "CentralSupport")]
        newest = run("new", spans)
        older = run("old", spans + [span("lookup", "TOOL", "lookup_order", "orders")])
        store = history(run("other", spans, source={"path": "router.py", "variant": "GUARDRAIL"}),
                        run("unfinished", spans, status="running"), newest, older)
        matched, lookup, wrong_caller = change(), change("tool", "lookup_order"), change(**{"from": "CentralSupport"})
        report = {"changes": [matched, lookup, wrong_caller]}
        attach_evidence(report, store)
        self.assertEqual(matched["lastObserved"], {"id": "new", "startTime": newest["startTime"]})
        self.assertEqual(lookup["lastObserved"]["id"], "old")
        self.assertNotIn("lastObserved", wrong_caller)
        self.assertEqual([c.args for c in store.get.call_args_list], [("new",), ("old",)])

    def test_ambiguous_and_broken_traces_abstain(self):
        calls = [span("orders", "AGENT", "OrdersAgent"), span("lookup", "TOOL", "lookup_order", "orders")]
        store = history(run("duplicates", calls + calls), run("cycle", [
            span("orders", "AGENT", "OrdersAgent", "orders"), calls[1]]),
            run("missing", [span("orders", "AGENT", "OrdersAgent", "absent"), calls[1]]),
            run("unnamed", [calls[0], span("agent", "AGENT", None, "orders"),
                            span("lookup", "TOOL", "lookup_order", "agent")]))
        candidate = change("tool", "lookup_order")
        report = {"changes": [candidate]}
        attach_evidence(report, store)
        self.assertNotIn("lastObserved", candidate)
        store = history(run("valid", calls))
        report = {"changes": [candidate, candidate.copy(), change(traceMatchable=False)]}
        attach_evidence(report, store)
        self.assertFalse(any("lastObserved" in c for c in report["changes"]))

    def test_reads_at_most_one_hundred_recent_completed_summaries(self):
        scope = {"path": "other.py", "variant": "TRIAGE"}
        store = history(*(run(str(i), [], source=scope) for i in range(100)),
                        run("older", [span("owner", "AGENT", "OrdersAgent"),
                                      span("tool", "TOOL", "lookup_order", "owner")]))
        report = {"changes": [change("tool", "lookup_order")]}
        attach_evidence(report, store)
        store.get.assert_not_called()
        self.assertNotIn("lastObserved", report["changes"][0])
        self.assertIn("100", report["evidenceNote"])

    def test_unavailable_history_preserves_review(self):
        store = Mock()
        store.list.side_effect = OSError("unavailable")
        report = {"changes": [change()]}
        attach_evidence(report, store)
        self.assertNotIn("lastObserved", report["changes"][0])
        self.assertIn("could not be read", report["evidenceNote"])
