"""Run the Lab 02 support agent on Slack with Socket Mode."""

import asyncio
import logging
import os

from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from .agent import build_baseline_agent, run_once


async def main():
    app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])
    agent = build_baseline_agent()

    @app.event("app_mention")
    @app.event("message")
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
        if question:
            try:
                reply = await run_once(agent, question)
            except Exception:
                logging.getLogger(__name__).exception("Lab agent run failed")
                reply = "I couldn't finish that request. Please check the lab terminal."
        await say(text=reply, thread_ts=thread, mrkdwn=False)

    await AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start_async()


if __name__ == "__main__":
    asyncio.run(main())
