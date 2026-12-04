# Agent Flow Studio

See how a Python support workflow handles a customer request. Select an agent to read its responsibilities, follow its handoffs, inspect tools and guardrails, or edit its configuration. Saving an edit updates the Python file in your local project.

![Order support configuration and its two-way handoff with complaint resolution](docs/studio.png)

## Run locally

Clone or download this project, open a terminal in its root, and run the included example with Python 3.10 or newer.

```sh
python -m agent_flow_studio examples/support
```

Open [Agent Flow Studio on localhost](http://127.0.0.1:8765). The studio reads Python source on your computer. Exploring and editing work offline without an API key or the OpenAI Agents SDK.

To open your own project, replace `examples/support` with its directory. Use `--port` to select another local port. To install the command into an existing Python environment, run `python -m pip install .` and then `agent-flow-studio /path/to/project`.

## Try a change

1. Open **Order support** in the example. Follow its handoff to **Complaint resolution** and the return route for a shipping question.
2. Choose **Configure agent** and change when the order agent should escalate. Handoffs determine which agents it can transfer to. The instructions describe when the model should choose a transfer.
3. Preview the Python changes and save. Open `examples/support/agents.py` or run `git diff -- examples/support/agents.py` to see the change. If someone edits the file during your session, refresh and review the new version before saving.
4. Select **Customer support** to inspect its blocking input guardrail. It checks the length of the incoming message before the entry agent runs.

## Source support

The studio recognizes explicit Python `Agent(...)` declarations from the OpenAI Agents SDK. The example uses literal names, instructions, handoff descriptions, and local agent variables as handoff targets. These forms support visual editing. Source expressions built dynamically, imported definitions, and other Python logic can require inspection in the original file. Each displayed component includes its source location. The map describes configured relationships. A model run determines which available route it actually takes.

To execute the sample as a conversation, install `openai-agents` in your Python environment, set `OPENAI_API_KEY`, and run `python -m examples.support.agents` from the repository root.

## Tests

```sh
python -m unittest discover -s tests
```

[MIT license](LICENSE)
