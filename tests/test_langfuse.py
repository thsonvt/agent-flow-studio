import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from agent_flow_studio import langfuse


def page(rows, cursor=None):
    return io.BytesIO(json.dumps({"data": rows, "meta": {"cursor": cursor}}).encode())


class LangfuseTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "LANGFUSE_HOST": "https://example.test/instance/",
            "LANGFUSE_PUBLIC_KEY": "public",
            "LANGFUSE_SECRET_KEY": "secret",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        opener = patch.object(langfuse, "build_opener", autospec=True)
        self.opener = opener.start()
        self.addCleanup(opener.stop)
        self.fetch = self.opener.return_value.open

    def test_fetches_complete_filtered_trace_without_payloads(self):
        self.fetch.side_effect = [
            page([], "a+b"), page([{
                "id": "one", "traceId": "run", "type": "AGENT", "name": "Triage",
                "input": "private", "statusMessage": "sensitive", "metadata": {
                    "attributes": {"agent.name": "Triage", "input.value": "private"},
                    "other": "private",
                },
            }]),
        ]
        self.assertTrue(langfuse.configured())
        result = langfuse.fetch_trace("run")
        self.assertEqual(result, {"id": "run", "observations": [{
            "id": "one", "traceId": "run", "type": "AGENT", "name": "Triage",
            "metadata": {"agent.name": "Triage"},
        }]})
        self.assertEqual(self.fetch.call_count, 2)
        request = self.fetch.call_args.args[0]
        url = urlsplit(request.full_url)
        self.assertEqual((url.netloc, url.path), ("example.test", "/instance/api/public/v2/observations"))
        query = parse_qs(url.query)
        self.assertEqual(query["fields"], ["core,basic,metadata"])
        self.assertEqual(query["traceId"], ["run"])
        self.assertEqual(query["cursor"], ["a+b"])
        self.assertEqual(request.get_header("Authorization"), "Basic cHVibGljOnNlY3JldA==")

    def test_checks_ids_and_server_configuration_before_network(self):
        for invalid in (None, ["trace"], "", "https://elsewhere.test/trace", "a\nb"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                langfuse.fetch_trace(invalid)
        with patch.dict(os.environ, LANGFUSE_BASE_URL="http://remote.test"):
            with self.assertRaisesRegex(RuntimeError, "HTTPS"):
                langfuse.fetch_trace("run")
        with patch.dict(os.environ, LANGFUSE_PUBLIC_KEY=""):
            self.assertFalse(langfuse.configured())
            with self.assertRaisesRegex(RuntimeError, "Configure"):
                langfuse.fetch_trace("run")
        self.fetch.assert_not_called()

    def test_rejects_partial_malformed_and_oversized_results(self):
        cases = (
            ([page([{"traceId": "different"}])], "outside"),
            ([page([])], "No observations"),
            ([io.BytesIO(b'{"data": []}')], "invalid observations page"),
            ([page([], "same"), page([], "same")], "pagination cursor"),
            ([page([{"traceId": "run"}] * 2001)], "2,000"),
        )
        for responses, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                self.fetch.side_effect = responses
                langfuse.fetch_trace("run")
        with patch.object(langfuse, "MAX_BYTES", 8), self.assertRaisesRegex(RuntimeError, "read limit"):
            self.fetch.side_effect = [page([])]
            langfuse.fetch_trace("run")

    def test_redirects_and_http_errors_do_not_expose_credentials(self):
        self.fetch.side_effect = HTTPError("https://example.test/", 302, "secret", {}, io.BytesIO(b"secret"))
        with self.assertRaisesRegex(RuntimeError, "HTTP 302") as caught:
            langfuse.fetch_trace("run")
        self.assertNotIn("secret", str(caught.exception))
        redirect_handler = self.opener.call_args.args[0]()
        self.assertIsNone(redirect_handler.redirect_request(None, None, 302, "", {}, "https://elsewhere.test"))
