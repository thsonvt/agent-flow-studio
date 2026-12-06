import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent_flow_studio.local_runs import LocalRuns
from agent_flow_studio.server import render_page, serve


class LocalRunTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.directory = self.root / "runs"
        self.runs = LocalRuns(self.directory)

    def publish(self, digit, minute, status="running"):
        trace_id = "trace_" + digit * 32
        doc = {"id": trace_id, "name": "Support", "startTime": f"2026-12-05T12:{minute}:00+00:00",
               "endTime": None, "status": status, "source": {"path": "router.py", "variant": "TRIAGE"},
               "observations": [{"id": "span"}]}
        self.directory.mkdir(exist_ok=True)
        temporary = self.directory / ".snapshot"
        temporary.write_text(json.dumps(doc))
        os.replace(temporary, self.directory / (trace_id + ".json"))
        return trace_id

    def test_history_handles_live_replacement_and_caches_unchanged_runs(self):
        self.assertEqual(self.runs.list(), [])
        older = self.publish("a", "04")
        newer = self.publish("b", "05")
        with patch.object(self.runs, "_read", wraps=self.runs._read) as read:
            first = self.runs.list()
            self.assertEqual([run["id"] for run in first], [newer, older])
            self.assertNotIn("observations", first[0])
            self.assertEqual(self.runs.list(), first)
            self.assertEqual(read.call_count, 2)
            self.publish("a", "04", status="failed")
            newest, previous = self.runs.list()
            self.assertEqual(read.call_count, 3)
            self.assertEqual((newest["id"], previous["status"]), (newer, "failed"))
            self.assertEqual(previous["source"], {"path": "router.py", "variant": "TRIAGE"})
        self.assertEqual(self.runs.get(older)["observations"], [{"id": "span"}])

    def test_ignores_unrelated_invalid_and_linked_files(self):
        valid = self.publish("1", "10")
        unrelated = self.root / "private.json"
        unrelated.write_text('{"private":"data"}')
        linked_id = "trace_" + "2" * 32
        (self.directory / (linked_id + ".json")).symlink_to(unrelated)
        (self.directory / "trace_unrelated.json").write_text("{}")
        (self.directory / (("trace_" + "3" * 32) + ".json")).write_text("{")
        self.assertEqual([run["id"] for run in self.runs.list()], [valid])
        for invalid in (linked_id, "../private", "trace_unrelated"):
            with self.subTest(invalid=invalid), self.assertRaises(FileNotFoundError):
                self.runs.get(invalid)
        alias = self.root / "link"
        alias.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(NotADirectoryError):
            LocalRuns(alias).get(valid)

    def test_local_routes_require_opt_in_and_session_token(self):
        trace_id = self.publish("c", "06")

        def handler(directory):
            with (patch("agent_flow_studio.server.ThreadingHTTPServer") as server,
                  patch("agent_flow_studio.server.secrets.token_urlsafe", return_value="test-token"),
                  patch("builtins.print")):
                serve(self.root, trace_dir=directory)
            handler_class = server.call_args.args[1]
            request = handler_class.__new__(handler_class)
            request.server = SimpleNamespace(server_port=8765)
            request.headers = {"Host": "localhost:8765"}
            request.reply = Mock()
            return request

        def get(request, path):
            request.path = path
            request.do_GET()
            return request.reply.call_args.args

        disabled = handler(None)
        self.assertEqual(get(disabled, "/api/runs")[0], 404)
        request = handler(self.directory)
        self.assertIn('"localTraces": true', get(request, "/")[1])
        self.assertIn('"localTraces": false', render_page(self.root, local_traces=True))
        self.assertEqual(get(request, "/api/runs")[0], 403)
        self.assertEqual(get(request, "/api/runs/" + trace_id)[0], 403)
        request.headers["X-Agent-Flow-Token"] = "test-token"
        code, content = get(request, "/api/runs")
        self.assertEqual((code, content["runs"][0]["id"]), (200, trace_id))
        self.assertEqual(get(request, "/api/runs/" + trace_id)[1]["observations"], [{"id": "span"}])
        self.assertEqual(get(request, "/api/runs/../../private")[0], 404)
        request.headers["Host"] = "elsewhere.test"
        self.assertEqual(get(request, "/api/runs")[0], 403)
