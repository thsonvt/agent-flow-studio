"""Exercise the Supabase trace backend at the two CLI entry points."""

import os
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from agent_flow_studio import server


class SupabaseCliTests(unittest.TestCase):
    def test_studio_serves_remote_runs_only_to_authorized_local_requests(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("agent_flow_studio.supabase_store.SupabaseStore.from_env") as connect, \
                patch.object(server, "ThreadingHTTPServer") as http, \
                patch.object(server.secrets, "token_urlsafe", return_value="launch-token"), \
                patch.dict(os.environ, {"SUPABASE_SECRET_KEY": "private-test-key"}), \
                patch.object(sys, "argv", ["afs", directory, "--supabase"]), patch("builtins.print"):
            connect.return_value.list.return_value = [{"id": "trace_test"}]
            connect.return_value.get.return_value = {"id": "trace_test", "observations": []}
            server.main()
            handler = http.call_args.args[1]
            request = handler.__new__(handler)
            request.server = SimpleNamespace(server_port=8765)
            request.headers = {"Host": "localhost:8765"}
            request.reply = Mock()
            request.path = "/"
            request.do_GET()
            page = request.reply.call_args.args[1]
            self.assertIn('"traceBackend": "supabase"', page)
            self.assertNotIn("private-test-key", page)
            request.path = "/api/runs"
            request.do_GET()
            self.assertEqual(request.reply.call_args.args[0], 403)
            connect.return_value.list.assert_not_called()
            request.headers["X-Agent-Flow-Token"] = "launch-token"
            request.do_GET()
            self.assertEqual(request.reply.call_args.args, (200, {"runs": [{"id": "trace_test"}]}))
            request.path = "/api/runs/trace_test"
            request.do_GET()
            self.assertEqual(request.reply.call_args.args, (200, {"id": "trace_test", "observations": []}))
            request.headers["Host"] = "elsewhere.test"
            request.do_GET()
            self.assertEqual(request.reply.call_args.args[0], 403)
            connect.return_value.get.assert_called_once_with("trace_test")

    def test_workflow_export_does_not_connect_or_embed_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            html = Path(directory) / "flow.html"
            with patch.object(sys, "argv", ["afs", directory, "--supabase", "--export", str(html)]), \
                    patch.dict(os.environ, {"SUPABASE_SECRET_KEY": "private-export-test-key"}), \
                    patch("agent_flow_studio.supabase_store.SupabaseStore.from_env") as connect:
                server.main()
            connect.assert_not_called()
            self.assertIn('"localTraces": false', html.read_text())
            self.assertNotIn("private-export-test-key", html.read_text())

    @unittest.skipUnless(find_spec("dotenv"), "requires optional Slack example dependencies")
    def test_slack_writes_remote_traces_with_selected_local_session_store(self):
        from examples.support import slack_bot

        with tempfile.TemporaryDirectory() as directory:
            session_db = Path(directory) / "memory.duckdb"
            env = Path(directory) / ".env"
            env.touch()
            with patch.object(sys, "argv", ["slack_bot", "--env-file", str(env), "--supabase",
                                           "--session-db", str(session_db)]), \
                    patch("agent_flow_studio.supabase_store.SupabaseStore.from_env") as remote, \
                    patch("agent_flow_studio.trace_db.TraceDB") as local, \
                    patch.object(slack_bot, "serve", new_callable=AsyncMock) as serve:
                slack_bot.main()
            remote.assert_called_once_with()
            local.assert_called_once_with(session_db)
            serve.assert_awaited_once_with(store=remote.return_value, session_store=local.return_value)
