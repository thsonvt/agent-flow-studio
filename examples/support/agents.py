"""A customer can move from order support to complaint resolution and back."""

from agents import Agent, GuardrailFunctionOutput, Runner, function_tool, input_guardrail


@function_tool
def delivery_window() -> str:
    """Get the standard delivery estimate for this demo store."""
    return "Standard delivery takes three to five business days."


@input_guardrail(run_in_parallel=False)
async def check_message_length(ctx, agent, message) -> GuardrailFunctionOutput:
    """Accept a plain-text support request between 1 and 4,000 characters."""
    valid = isinstance(message, str) and 0 < len(message.strip()) <= 4000
    return GuardrailFunctionOutput(
        output_info="Accepted" if valid else "Enter 1 to 4,000 characters of plain text.",
        tripwire_triggered=not valid,
    )


orders = Agent(
    name="Order support",
    instructions="Answer delivery questions. If the customer asks to escalate a complaint, hand off to complaint resolution.",
    handoff_description="Handles order tracking and shipping estimates.",
    tools=[delivery_window],
)

complaints = Agent(
    name="Complaint resolution",
    instructions="Acknowledge the complaint and ask what outcome the customer wants. If the customer returns to a shipping question, hand off to order support.",
    handoff_description="Handles unresolved issues when a customer asks for escalation.",
    handoffs=[orders],
)

triage = Agent(
    name="Customer support",
    instructions="Route delivery questions to order support and escalated complaints to complaint resolution. Ask for clarification when the request is unclear.",
    handoff_description="Receives incoming customer requests.",
    handoffs=[orders, complaints],
    input_guardrails=[check_message_length],
)

orders.handoffs = [complaints]


if __name__ == "__main__":
    request = input("Customer request: ")
    result = Runner.run_sync(triage, request, max_turns=8)
    print(result.final_output)
