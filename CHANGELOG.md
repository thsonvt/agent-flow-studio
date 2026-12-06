# Changelog

## Unreleased

### 2026-12-06 · Live Slack runs and conversation memory

- Follow a Slack request on the Python graph as it runs. Each Slack reply includes a trace ID. Match its last eight characters in **Local runs** to inspect the agents, handoffs, and tools for that turn.
- Keep conversation history and traces in one local `traces.duckdb` file. Follow-up questions can reuse an order number from the same DM or thread across bot restarts. Each turn retains its own trace.
- Recover the latest nonempty assistant message from the current turn when the agent receiving a handoff finishes with empty text. Slack now shows a customer-facing reply alongside the trace ID.

[Architecture](README.md#architecture) · [Try the Slack workflow](README.md#manual-test-with-slack) · [Share feedback](https://github.com/thsonvt/agent-flow-studio/issues/new)

### Earlier changes

- Overlay one recorded run on the Python map. Import an SDK capture or fetch a Langfuse trace by ID, inspect the calling agent for each step, and follow observed handoffs and tool calls to their source definitions. A recorded support example runs offline.

- The workflow canvas displays agents, tools, and guardrails together. Directed connections show handoffs, including return paths in cyclic workflows.
- **Sync with Python** discovers source changes or previews and applies a pending visual edit. Source scanning follows handoffs added with `.append()` and `.extend()`.
- Agent cards show the configured model. The model picker fetches OpenAI’s public catalog or a configured project’s available models, with OpenAI descriptions where available. Selecting a model saves it directly to the agent’s Python declaration and reloads the diagram. Other pending edits stay separate.
- The navigation can collapse, and both navigation and inspector widths can be adjusted by dragging their dividers or using arrow keys. The browser remembers both settings. A left-click on empty canvas space closes the inspector and selecting a component reopens it.

## Initial version

- Local Python source discovery for OpenAI Agents SDK agents, handoffs, tools, and guardrails.
- Source-linked inspection and editing of supported names, instructions, handoff descriptions, and destinations, with revision checks before saving.
- A standalone HTML export and an editable customer support example.
