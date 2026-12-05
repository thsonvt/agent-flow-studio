"""Record an offline SDK run of the TRIAGE workflow with a scripted model."""

import argparse
import asyncio
from pathlib import Path

from agents import RunConfig, Runner, set_trace_processors
from agents.testing import ScriptedModel, assistant_message, function_call

from agent_flow_studio.capture import capture_run
from examples.support.router import build_triage_routed_agents


async def record_example(path):
    model = ScriptedModel([
        [function_call("transfer_to_ordersagent", {}, call_id="route")],
        [function_call("lookup_order", {"args": {"order_id": "A123-457"}}, call_id="lookup")],
        [assistant_message("Your example order is in transit.")],
    ], emit_traces=True)
    with capture_run(path, name="Order lookup · scripted model") as trace:
        result = await Runner.run(
            build_triage_routed_agents(),
            "Where is order A123-457?",
            run_config=RunConfig(model=model, trace_include_sensitive_data=False),
        )
        model.assert_complete()
        assert result.last_agent.name == "OrdersAgent"
    print(f"Saved {trace.trace_id} to {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=Path("support-trace.json"))
    args = parser.parse_args()
    # This standalone demo uses only the local recorder, even when API keys are set.
    set_trace_processors([])
    asyncio.run(record_example(args.output))
