"""Run the support order lookup and capture its SDK trace in a file or Supabase."""

import argparse
import asyncio
from pathlib import Path

from agents import RunConfig, Runner, set_trace_processors
from agents.testing import ScriptedModel, assistant_message, function_call

from agent_flow_studio.capture import capture_run
from agent_flow_studio.supabase_store import SupabaseStore
from examples.support.router import build_triage_routed_agents


async def record_example(path=None, *, store=None, scripted=True, model=None):
    if scripted:
        model = ScriptedModel([
            [function_call("transfer_to_ordersagent", {}, call_id="route")],
            [function_call("lookup_order", {"args": {"order_id": "A123-457"}}, call_id="lookup")],
            [assistant_message("Your example order is in transit.")],
        ], emit_traces=True)
    label = "Order lookup · " + ("scripted model" if scripted else "live model")
    with capture_run(path, store=store, name=label, source_path="router.py", variant="TRIAGE") as trace:
        print(f"Running {trace.trace_id}", flush=True)
        result = await Runner.run(
            build_triage_routed_agents(),
            "Please transfer me to the orders specialist and look up the current status of my "
            "confirmed order A123-457 using the order lookup tool.",
            run_config=RunConfig(model=model, trace_include_sensitive_data=False),
        )
        if scripted:
            model.assert_complete()
            assert result.last_agent.name == "OrdersAgent"
    print(result.final_output)
    print(f"Saved {trace.trace_id} to {path if store is None else 'Supabase'}")
    return trace.trace_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", help="JSON output path for the offline demo")
    parser.add_argument("--supabase", action="store_true", help="Capture a live model run in Supabase")
    parser.add_argument("--scripted", action="store_true", help="Use scripted model replies for rehearsal")
    models = parser.add_mutually_exclusive_group()
    models.add_argument("--model", help="Override the agents' configured live model")
    models.add_argument("--ollama", metavar="MODEL", help="Run an installed model on local Ollama")
    args = parser.parse_args()
    if args.output and args.supabase:
        parser.error("Choose a JSON output file or --supabase.")
    if (args.model or args.ollama) and (not args.supabase or args.scripted):
        parser.error("Selecting a model requires a live --supabase run.")
    # Keep this standalone demo's tracing destination explicit.
    set_trace_processors([])
    if args.supabase:
        try:
            store = SupabaseStore.from_env()
        except ValueError as error:
            parser.error(str(error))
        model = args.model
        if args.ollama:
            from agents import OpenAIChatCompletionsModel
            from openai import AsyncOpenAI

            client = AsyncOpenAI(base_url="http://127.0.0.1:11434/v1", api_key="ollama")
            model = OpenAIChatCompletionsModel(model=args.ollama, openai_client=client)
        asyncio.run(record_example(store=store, scripted=args.scripted, model=model))
    else:
        asyncio.run(record_example(args.output or Path("support-trace.json")))
