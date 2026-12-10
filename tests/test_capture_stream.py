import asyncio
import json
import os
import unittest
from importlib.util import find_spec
from unittest.mock import Mock, patch


@unittest.skipUnless(find_spec("agents"), "capture requires the optional openai-agents SDK")
class CaptureStreamTests(unittest.TestCase):
    def setUp(self):
        from agents.tracing import get_trace_provider, set_trace_provider
        from agents.tracing.provider import DefaultTraceProvider

        self.addCleanup(set_trace_provider, get_trace_provider())
        provider = DefaultTraceProvider()
        provider.set_disabled(False)
        set_trace_provider(provider)
        self.store = Mock()

    def test_sdk_runner_writes_structural_spans_and_revision(self):
        from agents import Agent, Runner, RunConfig, function_tool
        from agents.testing import ScriptedModel, assistant_message, function_call
        from agent_flow_studio.capture import capture_run

        @function_tool
        def lookup(value: str) -> str:
            """Look up an order."""
            return f"private answer for {value}"

        model = ScriptedModel([
            [function_call("lookup", {"value": "private argument"}, call_id="lookup-id")],
            [assistant_message("private model output")],
        ], emit_traces=True)
        agent = Agent(name="Support", tools=[lookup], model=model)
        revision = "1" * 40
        with patch.dict(os.environ, AFS_COMMIT_SHA=revision):
            with capture_run(store=self.store, source_path="router.py", variant="TRIAGE") as run:
                header, = self.store.start_run.call_args.args
                self.assertEqual(header["id"], run.trace_id)
                self.assertEqual(header["status"], "running")
                self.assertEqual(header["commit"], revision)
                self.assertEqual(header["source"], {"path": "router.py", "variant": "TRIAGE"})
                asyncio.run(Runner.run(agent, "private question",
                                       run_config=RunConfig(trace_include_sensitive_data=True)))
                self.store.append_spans.assert_called()
                self.store.finish_run.assert_not_called()
        model.assert_complete()
        spans = [span for call in self.store.append_spans.call_args_list for span in call.args[1]]
        self.assertIn("lookup", [span["name"] for span in spans])
        self.assertEqual(len(spans), len({s["id"] for s in spans}))
        self.assertTrue(all(span["endTime"] for span in spans))
        self.assertNotIn("private", json.dumps(spans))
        by_id = {s["id"]: s for s in spans}
        node = next(s for s in spans if s["name"] == "lookup")
        ancestors = []
        while node["parentObservationId"]:
            node = by_id[node["parentObservationId"]]
            ancestors.append(node["name"])
        self.assertIn("Support", ancestors)
        terminal, = self.store.finish_run.call_args.args
        self.assertEqual(terminal["status"], "completed")
        self.assertGreaterEqual(terminal["endTime"], header["startTime"])

    def test_failed_run_flushes_bounded_batches(self):
        from agents.tracing import function_span
        from agent_flow_studio.capture import capture_run

        with patch.dict(os.environ, AFS_COMMIT_SHA=""), \
                patch("agent_flow_studio.capture.monotonic", return_value=1.0), \
                self.assertRaisesRegex(ValueError, "original error"):
            with capture_run(store=self.store):
                for i in range(36):
                    with function_span(f"tool-{i}"):
                        pass
                raise ValueError("original error")
        self.assertNotIn("commit", self.store.start_run.call_args.args[0])
        batches = [c.args[1] for c in self.store.append_spans.call_args_list]
        self.assertEqual([len(batch) for batch in batches], [1, 32, 3])
        self.assertEqual([s["name"] for batch in batches for s in batch],
                         [f"tool-{i}" for i in range(36)])
        self.assertEqual(self.store.finish_run.call_args.args[0]["status"], "failed")

    def test_failed_batch_is_retried_before_terminal_status(self):
        from agents.tracing import function_span
        from agent_flow_studio.capture import capture_run

        self.store.append_spans.side_effect = [OSError("temporary failure"), None]
        with capture_run(store=self.store):
            with function_span("lookup"):
                pass
        attempted, retried = self.store.append_spans.call_args_list
        self.assertEqual(attempted.args, retried.args)
        self.assertEqual(self.store.finish_run.call_args.args[0]["status"], "completed")

    def test_final_write_error_keeps_original_run_error_and_leaves_header_incomplete(self):
        from agents.tracing import function_span
        from agent_flow_studio.capture import capture_run

        self.store.append_spans.side_effect = OSError("store unavailable")
        with self.assertRaisesRegex(ValueError, "agent failed") as caught:
            with capture_run(store=self.store):
                with function_span("lookup"):
                    raise ValueError("agent failed")
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.store.finish_run.assert_not_called()
