# Agent Flow Studio

Agent Flow Studio turns an OpenAI Agents SDK Python project into an interactive workflow map. Overlay a recorded run to see which agent called each tool, follow a handoff to its Python definition, or preview a configuration edit.

![Step 9 of a recorded support run highlights OrdersAgent calling lookup_order. The inspector identifies the caller and duration.](docs/run-trace.png)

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

## See which agent made a call

1. Start `python -m agent_flow_studio examples/support`. Choose **router.py** under **Workflow** and **TRIAGE** under **Run variant**.
2. Open **Run trace**, click **Import trace JSON**, and select [examples/support-trace.json](examples/support-trace.json). This file records a real SDK run with a scripted model and the bundled order lookup tool. You can inspect it offline.
3. Select **lookup_order** in the timeline. Its caller is **OrdersAgent**. The highlighted connection shows the call on the Python map. Select **handoff to OrdersAgent** to see how **CentralSupport** transferred the request. **ComplaintsAgent** was available in Python and received no call in this run.

Studio follows parent observation IDs through intermediate spans to find the calling agent. Repeated calls appear separately. A missing parent, an ambiguous name, or code that has changed since capture can leave a step unmatched. Choosing the workflow and variant from the run gives the most reliable match. Clearing the overlay returns to the configuration view.

### Capture your own SDK run

In the Python environment that runs your agents, install Studio and the OpenAI Agents SDK. Wrap a single invocation outside any active SDK trace:

```python
from agent_flow_studio.capture import capture_run
from agents import Runner

with capture_run("run.json", name="Support request"):
    result = await Runner.run(agent, user_message)
```

Import `run.json` on the matching workflow. The local recorder saves span names, types, parent IDs, timestamps, and error levels. Prompts, tool arguments, and responses are omitted. Your application's existing SDK exporters continue to operate according to their own settings.

To reproduce the bundled run from the repository root, install `openai-agents==0.26.2` in a separate Python environment and run `python -m examples.trace_demo /tmp/support-trace.json`. The demo uses a scripted handoff and tool call and needs no API keys.

### Load a run from Langfuse

For an application already sending traces to Langfuse, set `LANGFUSE_BASE_URL` to your deployment or regional cloud URL and supply `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` in the shell that launches Studio. Restart Studio, open **Run trace**, paste the Langfuse trace ID, and click **Load trace**. The local server reads observations through the v2 API. Credentials stay on the server. The UI displays call metadata and excludes conversation content. [Langfuse Observations API](https://langfuse.com/docs/api-and-data-platform/features/public-api#observations-api-v2)

To start emitting Langfuse traces from an OpenAI Agents application, follow the OpenInference instrumentation setup in the official integration guide. Use the Langfuse trace ID from that deployment for **Load trace**. A local SDK capture file can be imported directly. [OpenAI Agents SDK integration](https://langfuse.com/integrations/frameworks/openai-agents)

## Try a change

1. With **router.py** and **TRIAGE** selected, open **CentralSupport**. Follow its handoff to **OrdersAgent**, then select the agent that owns the instructions you want to edit.
2. Choose **Configure agent** and change the instructions. Handoffs determine which agents it can transfer to. The instructions describe when the model should choose a transfer.
3. Click **Sync with Python** to preview the edit, then click it again to save and rebuild the diagram. With no pending edit, the same button rescans Python immediately. Run `git diff -- examples/support/router.py` to see the change. If someone edits the file during your session, refresh and review the new version before saving.

Each agent card shows its Python model. Choosing a model in the dropdown saves that field immediately to the agent’s Python declaration. Instruction and handoff edits keep their separate preview and save step. **SDK default** lets the SDK choose the model. Studio loads OpenAI’s public model index on opening, or your project’s model list when the server has `OPENAI_API_KEY`. **Refresh models** fetches the list again. The catalog includes specialized models whose supported endpoints and tools vary. [OpenAI model catalog](https://developers.openai.com/api/docs/models/all) · [Models API](https://developers.openai.com/api/reference/resources/models/methods/list)

The panel button beside the Studio title collapses or expands navigation. Drag the right edge of the navigation to give long agent names more room. On desktop, drag the inspector’s left edge to adjust its width independently. Keyboard users can focus the divider and use the arrow keys. Studio remembers both settings in this browser. Click empty canvas space to close the inspector. Select a component to reopen it.

## Source support

The studio recognizes explicit Python `Agent(...)` declarations from the OpenAI Agents SDK. The example uses literal names, instructions, handoff descriptions, and local agent variables as handoff targets. These forms support visual editing. Source expressions built dynamically, imported definitions, and other Python logic can require inspection in the original file. Each displayed component includes its source location. The map describes configured relationships. A model run determines which available route it actually takes.

To execute the baseline example against a live model, install `openai-agents` and `python-dotenv`, select a model available to your project, set `OPENAI_API_KEY`, and run `python -m examples.support.agent` from the repository root.

## Tests

```sh
python -m unittest discover -s tests
node --test tests/trace.test.cjs
```

[Changelog](CHANGELOG.md) · [MIT license](LICENSE)
