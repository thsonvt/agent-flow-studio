"""Capture one OpenAI Agents SDK run for local inspection in Studio."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from weakref import WeakSet

from agents.tracing import TracingProcessor, get_current_trace, get_trace_provider, trace


def _observation(span):
    data = span.span_data
    kind = data.type
    observation_type = {
        "agent": "AGENT", "function": "TOOL", "generation": "GENERATION",
        "response": "GENERATION", "handoff": "TOOL", "guardrail": "GUARDRAIL",
    }.get(kind, "SPAN")
    name = getattr(data, "name", None) or kind
    if kind == "handoff" and data.to_agent:
        name = f"handoff to {data.to_agent}"
    elif kind == "turn":
        name = f"Turn {data.turn}"
    elif kind == "generation":
        name = data.model or "Model call"
    return {
        "id": span.span_id,
        "parentObservationId": span.parent_id,
        "type": observation_type,
        "name": name,
        "startTime": span.started_at,
        "endTime": span.ended_at,
        "level": "ERROR" if span.error or getattr(data, "triggered", False) else "DEFAULT",
    }


class _Recorder(TracingProcessor):
    def __init__(self):
        self.lock = Lock()
        self.runs = {}
        self.providers = WeakSet()

    def on_span_end(self, span):
        with self.lock:
            observations = self.runs.get(span.trace_id)
            if observations is not None:
                observations.append(_observation(span))

    def on_span_start(self, span):
        pass

    def on_trace_start(self, trace):
        pass

    def on_trace_end(self, trace):
        pass

    def force_flush(self):
        pass

    def shutdown(self):
        pass


# The SDK can add processors but cannot unregister one. Share one idle recorder.
_recorder = _Recorder()


@contextmanager
def capture_run(path, *, name="Agent run"):
    """Wrap a Runner call and save its completed spans, including on exceptions.

    Install openai-agents in the application that runs the agent. Existing trace
    exporters still run. Open this context outside any active SDK trace.
    """
    if get_current_trace() is not None:
        raise RuntimeError("Start capture_run outside the active SDK trace.")
    provider = get_trace_provider()
    with _recorder.lock:
        if provider not in _recorder.providers:
            provider.register_processor(_recorder)
            _recorder.providers.add(provider)
    run = trace(name)
    if run.export() is None:
        raise RuntimeError("Enable SDK tracing before capturing a run.")
    observations = []
    with _recorder.lock:
        _recorder.runs[run.trace_id] = observations
    try:
        with run:
            yield run
    finally:
        with _recorder.lock:
            del _recorder.runs[run.trace_id]
        document = {"id": run.trace_id, "name": name, "observations": observations}
        target = Path(path)
        file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False)
        try:
            with file:
                json.dump(document, file, ensure_ascii=False, indent=2)
                file.write("\n")
            os.replace(file.name, target)
        finally:
            Path(file.name).unlink(missing_ok=True)
