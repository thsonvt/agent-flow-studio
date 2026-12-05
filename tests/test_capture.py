import asyncio
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock


@unittest.skipUnless(find_spec("agents"), "capture requires the optional openai-agents SDK")
class CaptureTests(unittest.TestCase):
    def setUp(self):
        from agents.tracing import get_trace_provider, set_trace_provider
        from agents.tracing.provider import DefaultTraceProvider

        self.addCleanup(set_trace_provider, get_trace_provider())
        self.provider = DefaultTraceProvider()
        self.provider.set_disabled(False)
        set_trace_provider(self.provider)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_concurrent_runs_keep_their_spans_and_existing_processors(self):
        from agents.tracing import agent_span, function_span
        from agent_flow_studio.capture import capture_run

        existing = Mock()
        self.provider.register_processor(existing)

        async def capture(label):
            with capture_run(self.folder / label, name=label):
                with agent_span(label):
                    await asyncio.sleep(0)
                    with function_span(name="lookup", input="private input") as call:
                        call.span_data.output = "private output"
                        call.set_error({"message": "private error"})

        async def both():
            await asyncio.gather(capture("A"), capture("B"))

        asyncio.run(both())
        self.assertEqual(existing.on_span_end.call_count, 4)
        for label in ["A", "B"]:
            saved = (self.folder / label).read_text()
            self.assertNotIn("private", saved)
            tool, agent = json.loads(saved)["observations"]
            self.assertEqual((agent["type"], agent["name"]), ("AGENT", label))
            self.assertEqual((tool["type"], tool["level"]), ("TOOL", "ERROR"))
            self.assertEqual(tool["parentObservationId"], agent["id"])

    def test_failed_run_persists_finished_spans_and_propagates_exception(self):
        from agents.tracing import agent_span
        from agent_flow_studio.capture import capture_run

        path = self.folder / "failed.json"
        with self.assertRaisesRegex(ValueError, "original error"):
            with capture_run(path):
                with agent_span("Support"):
                    raise ValueError("original error")
        self.assertEqual(json.loads(path.read_text())["observations"][0]["name"], "Support")
