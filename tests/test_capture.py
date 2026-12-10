import asyncio
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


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

    def test_live_file_records_inflight_ancestry_and_preserves_failed_run(self):
        from agents.tracing import agent_span, function_span
        from agent_flow_studio.capture import capture_run

        with self.assertRaisesRegex(ValueError, "private failure"):
            with capture_run(self.folder, name="Slack support", live=True,
                             source_path="router.py", variant="TRIAGE") as run:
                file = self.folder / f"{run.trace_id}.json"
                initial = json.loads(file.read_text())
                self.assertEqual(initial["status"], "running")
                self.assertEqual(initial["observations"], [])
                self.assertIsNone(initial["endTime"])
                with agent_span("OrdersAgent"):
                    with function_span(name="lookup_order", input="private question"):
                        live = json.loads(file.read_text())
                        agent, tool = live["observations"]
                        self.assertEqual(tool["parentObservationId"], agent["id"])
                        self.assertIsNone(tool["endTime"])
                    self.assertIsNotNone(json.loads(file.read_text())["observations"][1]["endTime"])
                    raise ValueError("private failure")
        saved = json.loads(file.read_text())
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["source"], {"path": "router.py", "variant": "TRIAGE"})
        self.assertGreaterEqual(saved["endTime"], saved["startTime"])
        self.assertNotIn("private", file.read_text())
        self.assertEqual(list(self.folder.iterdir()), [file])

    @unittest.skipUnless(find_spec("duckdb"), "live database requires DuckDB")
    def test_slack_sends_current_turn_text_after_empty_handoff(self):
        from agents import Runner
        from agents.testing import ScriptedModel, assistant_message, function_call
        from agent_flow_studio.trace_db import TraceDB
        from examples.support.router import build_triage_routed_agents
        from examples.support.slack_bot import message_handler

        explanation = "Order A123-457 is in transit. The carrier hasn't provided a delay reason."
        model = ScriptedModel([
            [assistant_message("Order A123-457 is in transit.")],
            [assistant_message(explanation), function_call("transfer_to_ordersagent", {}, call_id="route")],
            [assistant_message("")],
            [assistant_message("  ")],
        ])
        runner = Runner.run

        async def offline(agent, question, *, session, run_config):
            run_config.model = model
            return await runner(agent, question, session=session, run_config=run_config)

        store = TraceDB(self.folder / "traces.duckdb")
        handler = message_handler(build_triage_routed_agents(), store=store)
        ctx = SimpleNamespace(bot_user_id="B", team_id="T", client=None)
        say = AsyncMock()
        async def conversation():
            for index, text in enumerate(("Where is A123-457?", "Why is it so slow?", "Another question")):
                await handler({"type":"message", "channel_type":"im", "channel":"D", "user":"U",
                               "ts":str(index + 1), "text":text}, ctx, say)
        with patch.object(Runner, "run", side_effect=offline):
            asyncio.run(conversation())
        model.assert_complete()
        sent = [call.kwargs["text"].split("\n\nTrace ID: ") for call in say.await_args_list]
        self.assertEqual(sent[1][0], explanation)
        self.assertIn("couldn't produce an answer", sent[2][0])
        self.assertEqual({trace_id for _, trace_id in sent}, {run["id"] for run in store.list()})

    @unittest.skipUnless(find_spec("duckdb"), "live database requires DuckDB")
    def test_slack_scripted_run_routes_and_calls_tool_in_duckdb(self):
        from agent_flow_studio.trace_db import TraceDB
        from agents import Runner
        from agents.testing import ScriptedModel, assistant_message, function_call
        from examples.support.router import build_triage_routed_agents
        from examples.support.slack_bot import message_handler

        agent = build_triage_routed_agents()
        store = TraceDB(self.folder / "traces.duckdb")
        handler = message_handler(agent, store=store)
        model = ScriptedModel([
            [function_call("transfer_to_ordersagent", {}, call_id="route")],
            [function_call("lookup_order", {"args": {"order_id": "A123-457"}}, call_id="lookup")],
            [assistant_message("In transit.")],
        ], emit_traces=True)
        runner = Runner.run

        async def offline(starting_agent, question, *, run_config, session):
            self.assertIs(starting_agent, agent)
            self.assertEqual(question, "Where is order A123-457?")
            self.assertFalse(run_config.trace_include_sensitive_data)
            run_config.model = model
            return await runner(starting_agent, question, run_config=run_config, session=session)

        event = {"type": "app_mention", "team": "T01SUPPORT", "channel": "C01ORDERS",
                 "user": "U01SHOPPER", "text": "<@U01BOT> Where is order A123-457?",
                 "ts": "1730000000.000001"}
        say = AsyncMock()
        with patch.object(Runner, "run", side_effect=offline):
            context = SimpleNamespace(bot_user_id="U01BOT", team_id=event["team"], client=None)
            asyncio.run(handler(event, context, say))
        model.assert_complete()
        summary, = store.list()
        saved = store.get(summary["id"])
        self.assertEqual(list(self.folder.iterdir()), [store.path])
        key = ":".join((event["team"], context.bot_user_id, event["channel"], event["ts"]))
        history = asyncio.run(TraceDB(store.path).session(key).get_items())
        self.assertEqual(history[0]["content"], "Where is order A123-457?")
        self.assertIn("In transit.", json.dumps(history[-1]))
        say.assert_awaited_once_with(text=f"In transit.\n\nTrace ID: {saved['id']}", thread_ts=event["ts"], mrkdwn=False)
        self.assertEqual(saved["status"], "completed")
        spans = {s["id"]: s for s in saved["observations"]}
        calls = {}
        for tool in (span for span in spans.values() if span["type"] == "TOOL"):
            owner = spans[tool["parentObservationId"]]
            while owner["type"] != "AGENT":
                owner = spans[owner["parentObservationId"]]
            calls[tool["name"]] = owner["name"]
        self.assertEqual(calls, {"handoff to OrdersAgent": "CentralSupport", "lookup_order": "OrdersAgent"})
        for content in ("A123-457", "In transit.", "Where is order"):
            self.assertNotIn(content, json.dumps(saved))

    @unittest.skipUnless(find_spec("duckdb"), "Slack conversation memory requires DuckDB")
    def test_slack_keeps_conversation_local_when_traces_stream_to_a_separate_store(self):
        from agent_flow_studio.trace_db import TraceDB
        from agents import Agent
        from agents.testing import ScriptedModel, assistant_message
        from examples.support.slack_bot import message_handler

        sessions = TraceDB(self.folder / "sessions.duckdb")
        remote = SimpleNamespace(start_run=Mock(), append_spans=Mock(), finish_run=Mock())
        model = ScriptedModel([[assistant_message("Your parcel arrives Tuesday.")]], emit_traces=True)
        handler = message_handler(Agent(name="Support", model=model), store=remote, session_store=sessions)
        event = {"type": "app_mention", "team": "T", "channel": "C", "user": "U",
                 "text": "Where is my parcel?", "ts": "100.001"}
        say = AsyncMock()
        asyncio.run(handler(event, SimpleNamespace(bot_user_id="B", team_id="T"), say))
        model.assert_complete()
        self.assertIn("Your parcel arrives Tuesday.", say.await_args.kwargs["text"])
        start = remote.start_run.call_args.args[0]
        self.assertEqual(remote.finish_run.call_args.args[0]["status"], "completed")
        self.assertEqual(remote.append_spans.call_args.args[0], start["id"])
        calls = repr(remote.append_spans.call_args_list)
        self.assertNotIn("my parcel", calls)
        self.assertNotIn("arrives Tuesday", calls)
        self.assertEqual(sessions.list(), [])
        history = asyncio.run(sessions.session("T:B:C:100.001").get_items())
        self.assertEqual(history[0]["content"], event["text"])

    @unittest.skipUnless(find_spec("duckdb"), "Slack conversation memory requires DuckDB")
    def test_slack_dm_failure_and_ignored_messages(self):
        from agents import Runner
        from examples.support.slack_bot import message_handler

        handler = message_handler(object(), self.folder)
        context = SimpleNamespace(bot_user_id="U01BOT", team_id="T01SUPPORT", client=None)
        dm = {"type": "message", "channel_type": "im", "text": "private", "team": "T01SUPPORT",
              "user": "U01SHOPPER", "channel": "D01SHOPPER", "ts": "1730000000.000001"}
        say = AsyncMock()
        with patch.object(Runner, "run", side_effect=ValueError("private")) as runner:
            for fields in [{"subtype": "message_changed"}, {"channel_type": "channel"},
                           {"user": context.bot_user_id}, {"bot_id": "B01BOT"}]:
                asyncio.run(handler({**dm, **fields}, context, say))
            runner.assert_not_awaited()
            say.assert_not_awaited()
            self.assertEqual(list(self.folder.glob("trace_*.json")), [])
            with self.assertLogs("examples.support.slack_bot", level="ERROR") as logs:
                asyncio.run(handler(dm, context, say))
            self.assertNotIn("private", str(logs.output))
        say.assert_awaited_once()
        self.assertIsNone(say.await_args.kwargs["thread_ts"])
        file, = self.folder.glob("trace_*.json")
        self.assertIn(file.stem, say.await_args.kwargs["text"])
        self.assertEqual(json.loads(file.read_text())["status"], "failed")
        self.assertEqual(set(self.folder.iterdir()), {file, self.folder / "sessions.duckdb"})

    @unittest.skipUnless(find_spec("duckdb"), "live database requires DuckDB")
    def test_database_updates_before_completion_and_preserves_failed_run(self):
        from agents.tracing import agent_span, function_span
        from agent_flow_studio.capture import capture_run
        from agent_flow_studio.trace_db import TraceDB

        store = TraceDB(self.folder / "traces.duckdb")
        with self.assertRaisesRegex(RuntimeError, "private failure"):
            with capture_run(store=store, name="Slack support",
                             source_path="router.py", variant="TRIAGE") as run:
                initial = store.get(run.trace_id)
                self.assertEqual(initial["status"], "running")
                self.assertEqual(initial["observations"], [])
                with agent_span("OrdersAgent"):
                    with function_span(name="lookup_order", input="private question"):
                        live = store.get(run.trace_id)
                        agent, tool = live["observations"]
                        self.assertEqual(tool["parentObservationId"], agent["id"])
                        self.assertIsNone(tool["endTime"])
                    raise RuntimeError("private failure")
        saved = store.get(run.trace_id)
        self.assertEqual(saved["status"], "failed")
        self.assertGreaterEqual(saved["endTime"], initial["startTime"])
        self.assertTrue(all(row["endTime"] for row in saved["observations"]))
        self.assertNotIn("private", json.dumps(saved))
        self.assertEqual(list(self.folder.glob("*.json")), [])

    @unittest.skipUnless(find_spec("dotenv") and find_spec("duckdb"), "requires Slack example extras")
    def test_slack_command_selects_one_store_and_explicit_flags_win(self):
        import os
        import sys
        from examples.support import slack_bot

        env_file = self.folder / ".env"
        env_file.touch()
        default = Path(slack_bot.__file__).resolve().parents[2] / "traces.duckdb"
        modes = [
            ({}, [], default, None),
            ({"AGENT_FLOW_TRACE_DIR": "old"}, [], None, Path("old")),
            ({"AGENT_FLOW_TRACE_DIR": "old", "AGENT_FLOW_TRACE_DB": "new.db"}, [], Path("new.db"), None),
            ({"AGENT_FLOW_TRACE_DB": "new.db"}, ["--trace-dir", "explicit"], None, Path("explicit")),
            ({"AGENT_FLOW_TRACE_DIR": "old"}, ["--trace-db", "explicit.db"], Path("explicit.db"), None),
        ]
        for env, flags, db, folder in modes:
            with self.subTest(flags=flags, db=db), patch.dict(os.environ, env, clear=True), \
                    patch.object(sys, "argv", ["slack_bot", "--env-file", str(env_file), *flags]), \
                    patch.object(slack_bot, "serve", new_callable=AsyncMock) as serve, \
                    patch("agent_flow_studio.trace_db.TraceDB") as store:
                slack_bot.main()
                if db:
                    store.assert_called_once_with(db)
                    serve.assert_awaited_once_with(store=store.return_value)
                else:
                    store.assert_not_called()
                    serve.assert_awaited_once_with(folder)

    @unittest.skipUnless(find_spec("duckdb"), "Slack conversation memory requires DuckDB")
    def test_followups_use_their_conversation_after_handler_restart(self):
        from agent_flow_studio.trace_db import TraceDB
        from agents import Agent
        from agents.testing import ScriptedModel, assistant_message
        from examples.support.slack_bot import message_handler

        ctx = SimpleNamespace(bot_user_id="U01BOT", team_id="T01SUPPORT", client=AsyncMock())
        ctx.client.conversations_history.return_value = {"ok": True, "messages": []}
        dm = {"type": "message", "team": ctx.team_id, "channel": "D01SHOPPER",
              "channel_type": "im", "user": "U01SHOPPER"}
        channel = {"type": "app_mention", "team": ctx.team_id,
                   "channel": "C01ORDERS", "channel_type": "channel", "user": "U01SHOPPER"}
        path = self.folder / "traces.duckdb"
        trace_ids = set()

        def send(event, question, reply):
            # A fresh agent, model, and handler on every turn exercise persisted history.
            model = ScriptedModel([[assistant_message(reply)]])
            agent = Agent(name="Support", model=model)
            store = TraceDB(path)
            handler = message_handler(agent, store=store)
            say = AsyncMock()
            asyncio.run(handler({**event, "text": question}, ctx, say))
            model.assert_complete()
            say.assert_awaited_once()
            text = say.await_args.kwargs["text"]
            self.assertTrue(text.startswith(reply + "\n\nTrace ID: "))
            trace_id = text.split("Trace ID: ")[-1]
            self.assertNotIn(trace_id, trace_ids)
            trace_ids.add(trace_id)
            snapshot = store.get(trace_id)
            self.assertEqual(snapshot["status"], "completed")
            self.assertNotIn(question, json.dumps(snapshot))
            actual = []
            for item in model.last_call.input:
                content = item["content"]
                text = content if isinstance(content, str) else "".join(part["text"] for part in content)
                actual.append((item["role"], text))
            return actual

        order = "Where is order A123-457?"
        update = "Order A123-457 is in transit."
        followup = "Can I change its address?"
        send({**dm, "ts": "1730000000.000001"}, order, update)
        self.assertEqual(send({**dm, "ts": "1730000001.000002"}, followup, "Yes."), [
            ("user", order), ("assistant", update), ("user", followup)])
        self.assertEqual(send({**dm, "user": "U02SHOPPER", "channel": "D02SHOPPER",
                               "ts": "1730000002.000003"}, followup, "Which order?"), [("user", followup)])

        root_ts = "1730000003.000004"
        send({**channel, "ts": root_ts}, "My order is A123-458.", "I found A123-458.")
        self.assertEqual(send({**channel, "user": "U02TEAMMATE", "ts": "1730000004.000005", "thread_ts": root_ts},
                              "What is its status?", "Delivered."), [
            ("user", "My order is A123-458."), ("assistant", "I found A123-458."),
            ("user", "What is its status?")])
        self.assertEqual(send({**channel, "ts": "1730000005.000006"},
                              "What is its status?", "Which order?"), [("user", "What is its status?")])

        self.assertEqual(list(self.folder.iterdir()), [path])
        self.assertEqual({row["id"] for row in TraceDB(path).list()}, trace_ids)

    @unittest.skipUnless(find_spec("duckdb"), "Slack conversation memory requires DuckDB")
    def test_dm_bootstrap_uses_only_prior_top_level_messages_from_the_two_participants(self):
        from agent_flow_studio.trace_db import TraceDB
        from examples.support.slack_bot import seed_dm_history

        client = AsyncMock()
        context = SimpleNamespace(bot_user_id="U01BOT", client=client)
        event = {"channel": "D01SHOPPER", "user": "U01SHOPPER", "ts": "1730000005.000006"}
        previous_trace = "trace_" + "a" * 32
        client.conversations_history.return_value = {"messages": [
            {"text": "unrelated bot", "user": "U02BOT", "bot_id": "B02BOT"},
            {"text": "unrelated sender", "user": "U02SHOPPER"},
            {"text": "thread-only reply", "user": "U01BOT", "thread_ts": "1730000000.000001"},
            {"text": f"Order is in transit.\n\nTrace ID: {previous_trace}", "user": "U01BOT", "bot_id": "B01BOT"},
            {"text": "Where is my order A123-457?", "user": "U01SHOPPER"},
        ]}

        async def seed_and_read():
            session = TraceDB(self.folder / "traces.duckdb").session("test-dm")
            await seed_dm_history(session, event, context)
            await seed_dm_history(session, event, context)
            return await session.get_items()

        self.assertEqual(asyncio.run(seed_and_read()), [
            {"role": "user", "content": "Where is my order A123-457?"},
            {"role": "assistant", "content": "Order is in transit."},
        ])
        client.conversations_history.assert_awaited_once_with(
            channel=event["channel"], latest=event["ts"], inclusive=False, limit=15)
