# Agent Flow Studio

Agent Flow Studio maps Python projects built with the OpenAI Agents SDK or LangChain Deep Agents. Follow a tool call, handoff, or subagent delegation to its Python source. OpenAI Agents SDK workflows also support configuration edits and recorded runs.

![Step 9 of a recorded support run highlights OrdersAgent calling lookup_order. The inspector identifies the caller and duration.](docs/run-trace.png)

## Run locally

With Python 3.10 or newer and `uv`, install the `afs` command and open the included support workflow.

```sh
git clone https://github.com/thsonvt/agent-flow-studio.git
cd agent-flow-studio
uv tool install --editable .
afs examples/support
```

Open [Agent Flow Studio on localhost](http://127.0.0.1:8765). The studio reads Python source on your computer. Exploring and editing Python source work offline without an API key or the SDK. The live model picker uses the internet to fetch model availability and OpenAI’s descriptions.

Run `afs .` in any project directory, or pass its path. Use `--port` to select another local port. To install `afs` in an existing Python environment, run `python -m pip install .` from this checkout. The full command name `agent-flow-studio` also works.

To inspect a Python Jupyter notebook directly, pass its path:

```sh
afs dispute_agent.ipynb
```

Directory scans also discover `.ipynb` files alongside `.py` files. Studio reads saved code cells in document order without starting a kernel. Select an agent or tool to see its notebook cell and line. Use the **Model** dropdown on an agent card to save a model change directly to that cell. For instructions, handoffs, or models computed in code, edit and save the notebook in Jupyter and click **Refresh from source**. Restart or rerun the relevant cells yourself to use the new model in an already-running kernel.

When a runner selects between agent builders, choose a **Run variant** below **Workflow** to see its entry agent, tools, handoffs, and guardrails. Switching variants updates the map and the component list. Choose **All definitions** to compare builders that give their agents the same name. Studio discovers these configurations from Python source without running the project.

## Review a change to an agent workflow

Open **Git changes** in a local Git checkout. Leave the base at `HEAD` and the target blank to include working changes, or enter two commits, branches, or tags. Click **Compare routes**. Each added or removed relationship shows the workflow, run variant, caller, destination, and source location. For a removal, the location refers to the base revision so you can still find the registration after it disappears from the current map.

For example, removing the handoff from `OrdersAgent` to `ComplaintsAgent` can leave the direct handoff from `CentralSupport` to `ComplaintsAgent` intact. Studio lists the particular relationship that changed. For committed changes it follows first-parent history and shows the Git author and commit when it can identify that transition. Local edits are marked **Uncommitted change**. Merge or incomplete history can leave attribution unavailable.

With local run history enabled, a changed tool call or handoff can also show the ID of a run that exercised it. Select **Open run on current map** to inspect the recorded steps if that workflow and variant still exist. Studio checks the latest 100 completed local runs for matching workflow, variant, and unambiguous caller and destination names. A match describes past execution. The recording may predate the compared revision. Changes to instructions, model choices, or tool implementation alone do not change a route. Check the review notes for dynamic registrations that require reading the Python.

The command line produces the same route review. From the repository root:

```sh
python -m agent_flow_studio.review examples/support --base HEAD
python -m agent_flow_studio.review examples/support --base HEAD~1 --target HEAD --format json
```

Add `--trace-dir /path/to/local-runs` to include evidence from local SDK run files. Add `--fail-on-removal` to return exit status 1 when a resolved route is removed. An invalid revision or analysis error returns status 2.

The [pull request workflow](.github/workflows/agent-flow-review.yml) writes the comparison to the GitHub Actions job summary. It reads source from the proposed revision without importing the proposed Python. A removal is advisory by default.

To use the [same action](action.yml) in another agent repository, save this workflow as `.github/workflows/agent-flow-review.yml`. It checks out the base revision with full history and pins the reviewer to a published commit. The optional `project` input narrows the review to an agent directory or notebook.

```yaml
name: Agent flow review
on: pull_request
permissions:
  contents: read
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          fetch-depth: 0
      - uses: thsonvt/agent-flow-studio@872c1e9acfaaaeeba053cc11a5ffa5b42dc5b08c
```

## Architecture

Studio reads the saved Python declarations to draw the available agents, handoffs, and tools. When you edit a supported field in Studio, it writes the change to Python and rebuilds the map. The Slack bot runs the workflow in a separate process. During a run, Studio overlays the calls the SDK actually observed on the matching workflow and variant.

```mermaid
flowchart LR
    Python["Python source"] -->|scan| Studio["Agent Flow Studio"]
    Studio -->|save edit| Python
    Python -->|build TRIAGE agent at startup| Runner["OpenAI Agents SDK runner"]
    Slack["Slack DM or mention"] --> Bot["Support bot"]
    Bot -->|one turn| Runner
    Runner -->|reply| Bot
    Bot -->|answer and trace ID| Slack
    subgraph DB["traces.duckdb · project root"]
        History["conversation_messages"]
        Traces["traces"]
    end
    Runner <-->|session history| History
    Runner -->|span recorder| Traces
    Traces -->|local HTTP API| Studio
```

| DuckDB table | What it stores | How the app uses it |
| --- | --- | --- |
| `conversation_messages` | Ordered SDK items keyed by session and position, including user messages, assistant replies, and tool interactions | The next turn in the same Slack DM or thread can refer to an earlier order number, even after the bot restarts. |
| `traces` | One row per run with a trace ID, status, timestamps, source workflow, variant, and span observations | Studio follows parent span IDs to identify which agent made each call. The trace contains execution metadata. Conversation text stays in the session table. |

Each Slack message starts a new trace. A follow-up shares conversation history with earlier turns in its DM or thread. For example, an order lookup can take the path `CentralSupport → OrdersAgent → lookup_order`. A request for a person can take the path `CentralSupport → ComplaintsAgent → raise_complaint`. The bundled complaint tool returns a demo confirmation. A real escalation requires a ticketing or human-support integration.

The bot and Studio use short-lived connections to the same local database. When testing live, disconnect any DBeaver connection to `traces.duckdb` after inspecting the tables so the bot can resume writing. The default database is excluded from Git and contains conversation content. Langfuse is an optional source for importing existing traces. [Langfuse setup](#load-a-run-from-langfuse)

## See which agent made a call

### Manual test with Slack

The support bot passes each nonempty direct message or channel mention to the TRIAGE entry agent, `CentralSupport`. The model chooses the handoff and tools for the message. Each question starts a fresh run against the example's mock support data.

Follow-ups in the same direct message or Slack thread share an Agents SDK conversation session. For example, after “Where is order A123-457?”, you can ask “Why is it so slow?” and the agent receives the earlier exchange. Each channel thread and each threaded DM has its own history. On first use in an existing top-level DM, the bot requests up to 15 preceding Slack messages so it can pick up a recent conversation.

From the repository root, install the optional bot dependencies in your Python environment:

```sh
python -m pip install '.[duckdb]' 'openai-agents==0.26.2' slack-bolt aiohttp python-dotenv
```

Start Studio in one terminal and the bot in another from the repository root. Both commands use the same local DuckDB database:

```sh
python -m agent_flow_studio examples/support --port 8766 --trace-db ./traces.duckdb
```

```sh
python -m examples.support.slack_bot --env-file /path/to/your/.env --trace-db ./traces.duckdb
```

The environment file supplies `OPENAI_API_KEY`, `SLACK_BOT_TOKEN`, and `SLACK_APP_TOKEN` for a Slack app using Socket Mode. The app needs the `message.im` and `app_mention` events, bot scopes `im:history`, `app_mentions:read`, and `chat:write`, and an app-level token with `connections:write`. Run one listener for that app during the test.

Open [the manual-test Studio](http://127.0.0.1:8766) and select **router.py → TRIAGE**. Under **Run trace → Local runs**, choose **Follow newest run** and send the bot a DM. To revisit a particular reply, match the last eight characters of its Slack trace ID to a saved run in the dropdown. Select the handoff or tool call in the timeline to highlight the caller and destination on the map.

To count runs by outcome from the project root, use a short-lived connection:

```sh
python -c "import duckdb; db = duckdb.connect('traces.duckdb', read_only=True); db.sql('SELECT status, count(*) AS runs FROM traces GROUP BY status').show(); db.close()"
```

### Try the offline recording

1. Start `afs examples/support`. Choose **router.py** under **Workflow** and **TRIAGE** under **Run variant**.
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

In an OpenAI Agents SDK workflow, choosing a model in the dropdown saves that field immediately to the agent’s Python declaration. Instruction and handoff edits keep their separate preview and save step. **SDK default** lets the SDK choose the model. Opening an OpenAI workflow loads the public model index, or your project’s model list when the server has `OPENAI_API_KEY`. **Refresh models** fetches the list again. The catalog includes specialized models whose supported endpoints and tools vary. [OpenAI model catalog](https://developers.openai.com/api/docs/models/all) · [Models API](https://developers.openai.com/api/reference/resources/models/methods/list)

The panel button beside the Studio title collapses or expands navigation. Drag the right edge of the navigation to give long agent names more room. On desktop, drag the inspector’s left edge to adjust its width independently. Keyboard users can focus the divider and use the arrow keys. Studio remembers both settings in this browser. Click empty canvas space to close the inspector. Select a component to reopen it.

## Source support

### Harness overview

Open a Python agent project with `afs .`. Deep Agents workflows open on **Harness overview**. Choose an agent in the sidebar or switch to **Relationship map** to follow its connections. OpenAI Agents SDK workflows start on the map and also offer an overview of declared instructions, tools, handoffs, and guardrails.

The overview groups findings into **Context** (guidance and skills), **Actions** (tools and delegation), **Boundaries** (approval, access, and limits), and **Persistence** (checkpoints and working files). Use **Employee role** when the scanner finds a connected role policy. An action can link to its approval rule. Expand **Show sources** for the file, line, or notebook cell behind a finding.

**Configured in code** identifies a recognized registration or implementation. **Described in instructions** identifies guidance, including a tool's declared purpose. **Chosen at runtime** marks a value that depends on the application. The scan follows supported Python patterns and reads referenced repository copies of Markdown guidance; it describes configuration, not a completed run. A layer without findings may still have runtime behavior. **Refresh from source** rescans changes, and `afs . --export overview.html` saves an offline copy.

### Frameworks

For **LangChain Deep Agents**, run `afs .` in the project directory and select the Python file or notebook that calls `create_deep_agent(...)`. Follow **Delegates to** to inspect a specialist declared in `subagents=`, including dictionaries returned by simple helper functions. The inspector shows the declared model, system prompt, tools, and source. Collections chosen at runtime appear as Python references. To change a Deep Agent, edit its source and click **Refresh from source**. [LangChain subagent configuration](https://docs.langchain.com/oss/python/deepagents/subagents)

The studio recognizes explicit Python `Agent(...)` declarations from the OpenAI Agents SDK. The example uses literal names, instructions, handoff descriptions, and local agent variables as handoff targets. These forms support visual editing. Source expressions built dynamically, imported definitions, and other Python logic can require inspection in the original file. Each displayed component includes its source location. The map describes configured relationships. A model run determines which available route it actually takes.

To execute the baseline example against a live model, install `openai-agents` and `python-dotenv`, select a model available to your project, set `OPENAI_API_KEY`, and run `python -m examples.support.agent` from the repository root.

## Tests

```sh
python -m unittest discover -s tests
node --test tests/*.test.cjs
```

## Feedback

If a call on the graph is hard to explain, share the workflow variant, the route you expected, and the route Studio displayed. A small example using mock data is enough to reproduce it. [Open a GitHub issue](https://github.com/thsonvt/agent-flow-studio/issues/new)

[Changelog](CHANGELOG.md) · [MIT license](LICENSE)
