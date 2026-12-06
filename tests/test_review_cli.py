import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_flow_studio.review import format_markdown, main


class ReviewCommandTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "base": "1" * 40, "target": None, "warnings": [],
            "changes": [{
                "status": "removed", "workflow": "router.py", "variant": "TRIAGE",
                "from": "OrdersAgent", "to": "ComplaintsAgent", "kind": "handoff",
                "source": {"path": "router.py", "line": 17},
                "attribution": "working-tree", "commit": None, "author": None,
                "traceMatchable": True,
            }],
        }

    def test_report_is_advisory_by_default_and_can_fail_on_removal(self):
        with patch("agent_flow_studio.review.compare", return_value=self.report) as compare:
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["support", "--format", "json"]), 0)
            compare.assert_called_once_with(Path("support"), "HEAD", None)
            self.assertEqual(json.loads(output.getvalue()), self.report)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--base", "main", "--target", "topic", "--fail-on-removal"]), 1)
            compare.assert_called_with(Path.cwd(), "main", "topic")
            self.assertIn("Uncommitted change", output.getvalue())
            self.assertIn("router.py:17", output.getvalue())
            self.assertIn("ComplaintsAgent", output.getvalue())

    def test_markdown_keeps_multiline_names_and_inline_formatting_in_one_span(self):
        change = self.report["changes"][0]
        change.update(author="A`B\n# heading", commit="a" * 40, attribution="commit")
        rendered = format_markdown(self.report)
        self.assertIn("`` A`B # heading ``", rendered)
        self.assertIn("a" * 12, rendered)
        self.assertNotIn("\n# heading", rendered)
        self.report["changes"] = []
        self.report["warnings"] = ["Dynamic registration in router.py"]
        rendered = format_markdown(self.report)
        self.assertIn("No changes detected in the resolved routes", rendered)
        self.assertIn("Dynamic registration", rendered)

    def test_local_run_directory_attaches_a_matching_completed_trace(self):
        with tempfile.TemporaryDirectory() as folder:
            run_id = "trace_" + "a" * 32
            doc = {
                "id": run_id, "status": "completed", "startTime": "2026-01-01T00:00:00Z",
                "source": {"path": "router.py", "variant": "TRIAGE"},
                "observations": [
                    {"id": "agent", "type": "AGENT", "name": "OrdersAgent"},
                    {"id": "handoff", "parentObservationId": "agent", "type": "TOOL",
                     "name": "handoff to ComplaintsAgent"},
                ],
            }
            (Path(folder) / (run_id + ".json")).write_text(json.dumps(doc))
            with patch("agent_flow_studio.review.compare", return_value=self.report):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["--trace-dir", folder]), 0)
            self.assertIn(run_id, output.getvalue())
            self.assertIn(self.report["evidenceNote"], output.getvalue())

    def test_errors_exit_separately_from_route_removals(self):
        with patch("agent_flow_studio.review.compare", side_effect=ValueError("Unknown revision")):
            with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as exit:
                main(["--base", "nowhere"])
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("Unknown revision", error.getvalue())
