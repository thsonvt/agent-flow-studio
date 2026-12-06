"""Capture one OpenAI Agents SDK run for local inspection in Studio."""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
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


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _write_json(target, document):
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False)
    try:
        with file:
            json.dump(document, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(file.name, target)
    finally:
        Path(file.name).unlink(missing_ok=True)


class _RunSnapshot:
    def __init__(self, save, run_id, name, live, source_path, variant):
        self.save = save
        self.live = live
        self.lock = Lock()
        self.closed = False
        self.observations = {}
        self.header = {"id": run_id, "name": name}
        if live:
            self.header.update(status="running", startTime=_now(), endTime=None)
            if source_path:
                self.header["source"] = {"path": source_path, "variant": variant}
            self.write()

    def write(self):
        document = {**self.header, "observations": list(self.observations.values())}
        self.save(document)

    def record(self, span):
        with self.lock:
            if self.closed or (not self.live and span.ended_at is None):
                return
            self.observations[span.span_id] = _observation(span)
            if self.live:
                self.write()

    def finish(self, status):
        with self.lock:
            self.closed = True
            if self.live:
                self.header.update(status=status, endTime=_now())
            self.write()


class _Recorder(TracingProcessor):
    def __init__(self):
        self.lock = Lock()
        self.runs = {}
        self.providers = WeakSet()

    def on_span_end(self, span):
        with self.lock:
            snapshot = self.runs.get(span.trace_id)
        if snapshot is not None:
            snapshot.record(span)

    def on_span_start(self, span):
        self.on_span_end(span)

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
def capture_run(path=None, *, store=None, name="Agent run", live=False, source_path=None, variant=None):
    """Save SDK spans from one run, including when the runner raises.

    Normally path is an output file. With live=True it is a directory where
    Studio can follow one trace-ID-named file per run, starting at context
    entry. Pass store=TraceDB(...) to save live snapshots in an existing store
    instead. source_path and variant identify the graph in that Studio project.
    Existing SDK exporters continue to operate.
    """
    if (path is None) == (store is None):
        raise ValueError("Pass exactly one trace file/directory path or trace store.")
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
    if store is None:
        target = Path(path)
        if live:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = target / f"{run.trace_id}.json"
        save = partial(_write_json, target)
    else:
        live = True
        save = store.save
    snapshot = _RunSnapshot(save, run.trace_id, name, live, source_path, variant)
    with _recorder.lock:
        _recorder.runs[run.trace_id] = snapshot
    status = "failed"
    try:
        with run:
            yield run
        status = "completed"
    finally:
        with _recorder.lock:
            del _recorder.runs[run.trace_id]
        snapshot.finish(status)
