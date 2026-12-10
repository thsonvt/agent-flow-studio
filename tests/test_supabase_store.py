import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from agent_flow_studio import supabase_store


def reply(rows=None):
    return io.BytesIO(json.dumps(rows).encode() if rows is not None else b"")


class SupabaseStoreTests(unittest.TestCase):
    def setUp(self):
        opener = patch.object(supabase_store, "build_opener", autospec=True)
        self.open = self.enter_patch(opener).return_value.open
        self.enter_patch(patch.object(supabase_store.time, "sleep"))
        self.store = supabase_store.SupabaseStore("http://127.0.0.1:54321", "sb_secret_test")
        self.run = {"id": "trace_1", "name": "Support", "startTime": "2026-12-10T00:00:00Z",
                    "source": {"path": "router.py", "variant": "TRIAGE"}, "commit": "a" * 40}

    def enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def test_writes_structural_rows_and_finishes_same_run(self):
        self.open.side_effect = [reply(), reply(), reply([{"id": self.run["id"]}])]
        self.store.start_run({**self.run, "metadata": {"conversation": "private"}})
        self.store.append_spans(self.run["id"], [{
            "id": "span_1", "type": "TOOL", "name": "lookup", "input": "private",
            "output": "private", "startTime": self.run["startTime"], "endTime": self.run["startTime"],
            "level": "DEFAULT", "metadata": {"message": "private"},
        }])
        self.store.finish_run({**self.run, "status": "completed", "endTime": self.run["startTime"]})
        requests = [call.args[0] for call in self.open.call_args_list]
        self.assertEqual([request.method for request in requests], ["POST", "POST", "PATCH"])
        self.assertEqual([urlsplit(request.full_url).path for request in requests],
                         ["/rest/v1/afs_runs", "/rest/v1/afs_spans", "/rest/v1/afs_runs"])
        for request in requests:
            self.assertEqual(request.get_header("Apikey"), "sb_secret_test")
            self.assertIsNone(request.get_header("Authorization"))
            self.assertNotIn(b"private", request.data)
        self.assertIn("ignore-duplicates", requests[0].get_header("Prefer"))
        self.assertIn("ignore-duplicates", requests[1].get_header("Prefer"))
        self.assertEqual(json.loads(requests[0].data)["commit_sha"], self.run["commit"])
        self.assertEqual(json.loads(requests[1].data)[0]["run_id"], "trace_1")
        self.assertEqual(json.loads(requests[2].data)["status"], "completed")

    def test_reads_all_span_pages_even_if_project_caps_the_page_size(self):
        run = {"id": "trace_1", "name": "Support", "status": "completed",
               "start_time": "now", "updated_at": "later", "end_time": "later",
               "source_path": "router.py", "variant": "TRIAGE", "commit_sha": None}
        row = {"id": "span_1", "parent_id": "span_2", "start_time": "later", "end_time": "later",
               "name": "lookup", "type": "TOOL", "level": "DEFAULT"}
        parent = {**row, "id": "span_2", "parent_id": None, "start_time": "earlier", "type": "AGENT"}
        self.open.side_effect = [reply([run]), reply([run]), reply([row]), reply([parent]), reply([])]
        listed = self.store.list()
        result = self.store.get("trace_1")
        self.assertEqual(listed, [{key: value for key, value in result.items() if key != "observations"}])
        self.assertEqual(result["source"], self.run["source"])
        self.assertIsNone(result["commit"])
        self.assertEqual([span["id"] for span in result["observations"]], ["span_2", "span_1"])
        self.assertEqual(result["observations"][1]["parentObservationId"], "span_2")
        queries = [parse_qs(urlsplit(call.args[0].full_url).query) for call in self.open.call_args_list]
        self.assertEqual(queries[0]["order"], ["start_time.desc,id.desc"])
        self.assertEqual([query.get("id") for query in queries[2:]], [None, ["gt.span_1"], ["gt.span_2"]])

    def test_legacy_service_role_key_and_missing_run(self):
        with patch.dict(os.environ, {"SUPABASE_URL": "https://project.supabase.co",
                                     "SUPABASE_SERVICE_ROLE_KEY": "jwt.payload.sig"}, clear=True):
            store = supabase_store.SupabaseStore.from_env()
        self.open.return_value = reply([])
        with self.assertRaises(FileNotFoundError):
            store.get("trace_missing")
        self.assertEqual(self.open.call_args.args[0].get_header("Authorization"), "Bearer jwt.payload.sig")
        with self.assertRaises(FileNotFoundError):
            store.get("../afs_spans")
        self.open.assert_called_once()

    def test_unsafe_url_and_errors_do_not_expose_keys(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            supabase_store.SupabaseStore("http://example.com", "secret")
        self.open.side_effect = HTTPError("http://localhost", 401, "secret", {}, io.BytesIO(b"secret"))
        with self.assertRaisesRegex(OSError, "HTTP 401") as error:
            self.store.start_run(self.run)
        self.assertNotIn("secret", str(error.exception))
        self.open.assert_called_once()
        self.assertIsNone(supabase_store._NoRedirect().redirect_request(None, None, 302, "", {}, "https://other"))

    def test_retries_identical_batch_after_uncertain_response(self):
        self.open.side_effect = [ConnectionResetError(), reply()]
        self.store.append_spans("trace_1", [{"id": "span_1", "name": "lookup"}])
        first, second = (call.args[0] for call in self.open.call_args_list)
        self.assertEqual((first.data, first.get_header("Prefer")), (second.data, second.get_header("Prefer")))
        self.assertIn("resolution=ignore-duplicates", first.get_header("Prefer"))
