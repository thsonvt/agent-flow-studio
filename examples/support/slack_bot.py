"""Answer Slack DMs and mentions using the support TRIAGE workflow."""

import argparse
import asyncio
import logging
import os
import re
from pathlib import Path
from weakref import WeakValueDictionary


def slack_reply(result):
    from agents.items import ItemHelpers, MessageOutputItem

    if result.final_output is not None and str(result.final_output).strip():
        return str(result.final_output)
    # A receiving agent can finish empty after the router already answered this turn.
    for item in reversed(result.new_items):
        if isinstance(item, MessageOutputItem):
            text = ItemHelpers.text_message_output(item) or ItemHelpers.extract_last_content(item.raw_item)
            if text.strip():
                return text
    return "I couldn't produce an answer to that message. Please try again."


async def seed_dm_history(session, event, context):
    """Restore recent messages from this DM on first use after enabling memory."""
    client = getattr(context, "client", None)
    if client is None or await session.get_items(limit=1):
        return
    try:
        history = await client.conversations_history(
            channel=event["channel"], latest=event["ts"], inclusive=False, limit=15
        )
    except Exception as error:
        logging.getLogger(__name__).warning("Slack DM history unavailable (%s)", type(error).__name__)
        return
    items = []
    for message in reversed(history["messages"]):
        if message.get("thread_ts") or message.get("subtype") not in (None, "bot_message"):
            continue
        text = message.get("text", "")
        if message.get("user") == context.bot_user_id:
            role = "assistant"
            text = re.sub(r"\n\nTrace ID: trace_[0-9a-f]{32}$", "", text)
        elif message.get("user") == event["user"] and not message.get("bot_id"):
            role = "user"
        else:
            continue
        if text:
            items.append({"role": role, "content": text})
    if items:
        await session.add_items(items)


def message_handler(agent, trace_dir=None, *, store=None, session_store=None):
    from agents import RunConfig, Runner

    from agent_flow_studio.capture import capture_run
    from agent_flow_studio.trace_db import TraceDB

    if (store is None) == (trace_dir is None):
        raise ValueError("Choose a trace store or a JSON trace directory.")
    if session_store is None:
        session_store = store if store is not None else TraceDB(Path(trace_dir) / "sessions.duckdb")
    include_sensitive = os.getenv("AGENT_FLOW_TRACE_SENSITIVE") == "1"
    # Hold a conversation's lock across history retrieval, generation, and reply.
    locks = WeakValueDictionary()

    async def answer_message(event, context, say):
        is_dm = event.get("channel_type") == "im"
        if event["type"] == "message" and (not is_dm or event.get("subtype")):
            return
        if event.get("bot_id") or event.get("user") == context.bot_user_id:
            return
        question = event["text"].replace(f"<@{context.bot_user_id}>", "").strip()
        thread = event.get("thread_ts")
        if not thread and not is_dm:
            thread = event["ts"]
        reply = "What would you like to know about your order?"
        if not question:
            await say(text=reply, thread_ts=thread, mrkdwn=False)
            return
        team = getattr(context, "team_id", None) or event.get("team") or ""
        key = ":".join((team, context.bot_user_id, event["channel"], thread or "dm"))
        lock = locks.setdefault(key, asyncio.Lock())
        run = None
        async with lock:
            try:
                with capture_run(trace_dir, store=store, name="Slack support", live=True,
                                 source_path="router.py", variant="TRIAGE") as run:
                    session = session_store.session(key)
                    if is_dm and not thread:
                        await seed_dm_history(session, event, context)
                    result = await Runner.run(agent, question, session=session,
                                              run_config=RunConfig(trace_include_sensitive_data=include_sensitive))
                    reply = slack_reply(result)
            except Exception as error:
                logging.getLogger(__name__).error("Support run failed (%s)", type(error).__name__)
                reply = "I couldn't finish that request. Please check the lab terminal."
            if run:
                reply += f"\n\nTrace ID: {run.trace_id}"
            await say(text=reply, thread_ts=thread, mrkdwn=False)

    return answer_message


async def serve(trace_dir=None, *, store=None, session_store=None):
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
    from slack_bolt.async_app import AsyncApp
    from .router import build_triage_routed_agents

    app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])
    handler = message_handler(build_triage_routed_agents(), trace_dir, store=store, session_store=session_store)
    app.event("app_mention")(handler)
    app.event("message")(handler)
    await AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start_async()


def main():
    # DuckDB's transient WAL can contain the same private messages as its main file.
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=os.getenv("AGENT_FLOW_ENV_FILE"))
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument("--trace-db", type=Path, help="DuckDB file for run history and conversation memory")
    storage.add_argument("--trace-dir", type=Path, help="Write a JSON file per run to this directory")
    storage.add_argument("--supabase", action="store_true", help="Write structural agent traces to Supabase")
    parser.add_argument("--session-db", type=Path,
                        help="Local conversation database for --supabase (default: existing traces.duckdb)")
    args = parser.parse_args()
    if args.session_db and not args.supabase:
        parser.error("--session-db requires --supabase.")
    from dotenv import load_dotenv

    env_file = args.env_file or Path(__file__).resolve().parents[2] / ".env"
    if args.env_file and not env_file.is_file():
        parser.error("The selected environment file does not exist.")
    load_dotenv(env_file, override=True)
    logging.basicConfig(level=logging.INFO)
    default_db = Path(__file__).resolve().parents[2] / "traces.duckdb"
    if args.supabase:
        from agent_flow_studio.supabase_store import SupabaseStore
        from agent_flow_studio.trace_db import TraceDB

        try:
            store = SupabaseStore.from_env()
            sessions = TraceDB(args.session_db or os.getenv("AGENT_FLOW_TRACE_DB") or default_db)
        except (OSError, ValueError) as exc:
            parser.exit(1, f"Could not configure the trace or session store: {exc}\n")
        asyncio.run(serve(store=store, session_store=sessions))
        return
    db, folder = args.trace_db, args.trace_dir
    if db is None and folder is None:
        db = os.getenv("AGENT_FLOW_TRACE_DB")
        folder = os.getenv("AGENT_FLOW_TRACE_DIR")
    if folder and not db:
        asyncio.run(serve(Path(folder).expanduser()))
    else:
        from agent_flow_studio.trace_db import TraceDB

        path = Path(db).expanduser() if db else default_db
        asyncio.run(serve(store=TraceDB(path)))


if __name__ == "__main__":
    main()
