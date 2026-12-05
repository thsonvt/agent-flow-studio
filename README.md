# Agent Flow Studio

Agent Flow Studio turns an OpenAI Agents SDK Python project into an interactive workflow map. Follow a handoff, inspect the guardrail that runs before an agent, or change an agent’s model and preview the exact Python edit.

![Order support configuration and its two-way handoff with complaint resolution](docs/studio.png)

## Run locally

With Python 3.10 or newer, clone the standalone repository and start the included support workflow.

```sh
git clone https://github.com/thsonvt/agent-flow-studio.git
cd agent-flow-studio
python -m agent_flow_studio examples/support
```

Open [Agent Flow Studio on localhost](http://127.0.0.1:8765). The studio reads Python source on your computer. Exploring and editing Python source work offline without an API key or the SDK. The live model picker uses the internet to fetch model availability and OpenAI’s descriptions.

To open your own project, replace `examples/support` with its directory. Use `--port` to select another local port. To install the command into an existing Python environment, run `python -m pip install .` and then `agent-flow-studio /path/to/project`.

To inspect a Python Jupyter notebook directly, pass its path:

```sh
python -m agent_flow_studio dispute_agent.ipynb
```

Directory scans also discover `.ipynb` files alongside `.py` files. Studio reads saved code cells in document order without starting a kernel. Select an agent or tool to see its notebook cell and line. Use the **Model** dropdown on an agent card to save a model change directly to that cell. For instructions, handoffs, or models computed in code, edit and save the notebook in Jupyter and click **Refresh from source**. Restart or rerun the relevant cells yourself to use the new model in an already-running kernel.

When a runner selects between agent builders, choose a **Run variant** below **Workflow** to see its entry agent, tools, handoffs, and guardrails. Switching variants updates the map and the component list. Choose **All definitions** to compare builders that give their agents the same name. Studio discovers these configurations from Python source without running the project.

## Try a change

1. Open **Order support** in the example. Follow its handoff to **Complaint resolution** and the return route for a shipping question.
2. Choose **Configure agent** and change when the order agent should escalate. Handoffs determine which agents it can transfer to. The instructions describe when the model should choose a transfer.
3. Click **Sync with Python** to preview an edit, then click it again to save and rebuild the diagram. With no pending edit, the same button rescans Python immediately. Open `examples/support/agents.py` or run `git diff -- examples/support/agents.py` to see the change. If someone edits the file during your session, refresh and review the new version before saving.
4. Follow the flow from top to bottom. A return arrow shows a handoff back to an earlier agent. Select the guardrail above **Customer support** to inspect its check. It checks the length of the incoming message before the entry agent runs.

Each agent card shows its Python model. Choosing a model in the dropdown saves that field immediately to the agent’s Python declaration. Instruction and handoff edits keep their separate preview and save step. **SDK default** lets the SDK choose the model. Studio loads OpenAI’s public model index on opening, or your project’s model list when the server has `OPENAI_API_KEY`. **Refresh models** fetches the list again. The catalog includes specialized models whose supported endpoints and tools vary. [OpenAI model catalog](https://developers.openai.com/api/docs/models/all) · [Models API](https://developers.openai.com/api/reference/resources/models/methods/list)

The panel button beside the Studio title collapses or expands navigation. Drag the right edge of the navigation to give long agent names more room. On desktop, drag the inspector’s left edge to adjust its width independently. Keyboard users can focus the divider and use the arrow keys. Studio remembers both settings in this browser. Click empty canvas space to close the inspector. Select a component to reopen it.

## Source support

The studio recognizes explicit Python `Agent(...)` declarations from the OpenAI Agents SDK. The example uses literal names, instructions, handoff descriptions, and local agent variables as handoff targets. These forms support visual editing. Source expressions built dynamically, imported definitions, and other Python logic can require inspection in the original file. Each displayed component includes its source location. The map describes configured relationships. A model run determines which available route it actually takes.

To execute the sample as a conversation, install `openai-agents` in your Python environment, set `OPENAI_API_KEY`, and run `python -m examples.support.agents` from the repository root.

## Tests

```sh
python -m unittest discover -s tests
```

[Changelog](CHANGELOG.md) · [MIT license](LICENSE)
