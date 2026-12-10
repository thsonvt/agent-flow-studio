"""Local UI for inspecting and editing OpenAI Agents SDK source files."""

import argparse
import json
import secrets
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import editing, langfuse
from .local_runs import LocalRuns
from .source import discover
from .models import model_catalog


def render_page(project, extra_workflows=None, token=None, *, local_traces=False, trace_backend="local"):
    workflows = extra_workflows() if extra_workflows else []
    covered = {
        (node["source"]["path"], node["source"]["line"])
        for flow in workflows for node in flow["nodes"] if node["kind"] == "agent"
    }
    workflows.extend(discover(project, covered))
    assets = files("agent_flow_studio")
    page = assets.joinpath("studio.html").read_text(encoding="utf-8")
    client = assets.joinpath("editor.js").read_text(encoding="utf-8")
    style = assets.joinpath("editor.css").read_text(encoding="utf-8")
    page = page.replace("/*__EDITOR_STYLE__*/", style)
    page = page.replace("/*__EDITOR_SCRIPT__*/", client)
    for marker, filename in (("/*__GIT_REVIEW_SCRIPT__*/", "git-review.js"),
                             ("/*__TRACE_SCRIPT__*/", "trace.js"),
                             ("/*__TRACE_VIEW_SCRIPT__*/", "trace-view.js")):
        page = page.replace(marker, assets.joinpath(filename).read_text(encoding="utf-8"))
    config = {"live": bool(token), "token": token, "langfuse": bool(token) and langfuse.configured(),
              "localTraces": bool(token and local_traces),
              "traceBackend": trace_backend if token and local_traces else None,
              "gitReview": bool(token) and any((root / ".git").exists()
                                               for root in (project, *project.parents)),
              "notebook": project.name if project.is_file() else None}
    page = page.replace("__LIVE_CONFIG__", json.dumps(config).replace("<", r"\u003c"))
    data = json.dumps({"project": project.name, "workflows": workflows}, ensure_ascii=False)
    return page.replace("__AGENT_DATA__", data.replace("<", r"\u003c"))


def source_location(project, relative, source_roots):
    """Resolve a UI source path against a root explicitly registered by the launcher."""
    if not isinstance(relative, str):
        raise ValueError("Select a source file.")
    if project.is_file():
        if relative != project.name:
            raise ValueError("Only the selected notebook can be edited in this session.")
        return project.parent, relative
    for prefix, root in source_roots.items():
        if relative.startswith(prefix + "/"):
            return root, relative[len(prefix) + 1:]
    return project, relative


def serve(project, port=8765, extra_workflows=None, *, source_roots=None, trace_dir=None, trace_db=None,
          supabase=False):
    token = secrets.token_urlsafe(32)
    source_roots = source_roots or {}
    if supabase:
        from .supabase_store import SupabaseStore
        runs = SupabaseStore.from_env()
    elif trace_db is not None:
        from .trace_db import TraceDB
        runs = TraceDB(trace_db)
    else:
        runs = LocalRuns(trace_dir) if trace_dir is not None else None

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, content, mime="application/json"):
            body = (json.dumps(content) if mime == "application/json" else content).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def local_request(self):
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.headers.get("Host") not in hosts:
                self.reply(403, {"error": "Open the local address printed in your terminal."})
                return False
            return True

        def authorized(self):
            value = self.headers.get("X-Agent-Flow-Token", "")
            if not secrets.compare_digest(value.encode(), token.encode()):
                self.reply(403, {"error": "Reload this local workspace and try again."})
                return False
            return True

        def do_GET(self):
            if not self.local_request():
                return
            url = urlsplit(self.path)
            if url.path == "/":
                page = render_page(project, extra_workflows, token, local_traces=runs is not None,
                                   trace_backend="supabase" if supabase else "local")
                self.reply(200, page, "text/html")
            elif runs is not None and (url.path == "/api/runs" or url.path.startswith("/api/runs/")):
                if not self.authorized():
                    return
                try:
                    data = {"runs": runs.list()} if url.path == "/api/runs" else runs.get(url.path[len("/api/runs/"):])
                    self.reply(200, data)
                except FileNotFoundError:
                    self.reply(404, {"error": "Run not found."})
                except (OSError, ValueError, RecursionError, RuntimeError):
                    self.reply(422, {"error": "Could not read run history. Check the trace store."})
            elif url.path == "/api/models":
                try:
                    self.reply(200, model_catalog())
                except ValueError as exc:
                    self.reply(502, {"error": str(exc)})
            elif url.path == "/api/edit":
                query = parse_qs(url.query)
                try:
                    path = query["path"][0]
                    root, relative = source_location(project, path, source_roots)
                    cell = int(query["cell"][0]) if "cell" in query else None
                    info = editing.metadata(root, relative, int(query["line"][0]), cell=cell)
                    info["path"] = path
                    self.reply(200, info)
                except (KeyError, IndexError, ValueError, OSError, SyntaxError) as exc:
                    self.reply(400, {"error": str(exc)})
            else:
                self.reply(404, {"error": "Page not found"})

        def do_POST(self):
            if not self.local_request():
                return
            if self.path not in {"/api/preview", "/api/save", "/api/trace", "/api/git-review"}:
                self.reply(404, {"error": "Unknown operation"})
                return
            if not self.authorized():
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if size < 1 or size > 200_000:
                    raise ValueError("The request is empty or too large.")
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected JSON.")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object.")
                if self.path == "/api/git-review":
                    from .git_review import compare

                    if payload.keys() - {"base", "target"}:
                        raise ValueError("Expected a base revision and an optional target revision.")
                    base, target = payload.get("base", "HEAD"), payload.get("target")
                    if not isinstance(base, str) or not base.strip() or len(base) > 256:
                        raise ValueError("Enter a base revision, such as HEAD.")
                    if target is not None and (not isinstance(target, str) or len(target) > 256):
                        raise ValueError("Enter a target revision or leave it blank for working changes.")
                    report = compare(project, base.strip(), (target or "").strip() or None)
                    if runs is not None and not supabase and report["changes"]:
                        from .review_evidence import attach_evidence

                        try:
                            attach_evidence(report, runs)
                        except (OSError, ValueError, RuntimeError):
                            report["evidenceNote"] = "Local run history could not be read."
                    self.reply(200, report)
                    return
                if self.path == "/api/trace":
                    try:
                        trace = langfuse.fetch_trace(payload.get("id"))
                    except RuntimeError as exc:
                        self.reply(502, {"error": str(exc)})
                        return
                    self.reply(200, trace)
                    return
                path = payload["path"]
                root, relative = source_location(project, path, source_roots)
                result = editing.change(root, {**payload, "path": relative}, save=self.path == "/api/save")
                result["path"] = path
                self.reply(200, result)
            except editing.StaleRevision as exc:
                self.reply(HTTPStatus.CONFLICT, {"error": str(exc)})
            except (KeyError, TypeError, ValueError, OSError, SyntaxError) as exc:
                self.reply(400, {"error": str(exc)})

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Agent Flow Studio · http://127.0.0.1:{server.server_port}/ · {project}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, nargs="?", default=Path.cwd(),
                        help="Project directory or Python Jupyter notebook (.ipynb)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--export", type=Path, help="Save a workflow-only HTML snapshot (run history is live)")
    history = parser.add_mutually_exclusive_group()
    history.add_argument("--trace-db", type=Path, help="Use this DuckDB database for local run history")
    history.add_argument("--trace-dir", type=Path, help="Read legacy JSON run history from this directory")
    history.add_argument("--supabase", action="store_true", help="Read run history from Supabase using server credentials")
    args = parser.parse_args()
    project = args.project.resolve()
    if not (project.is_dir() or (project.is_file() and project.suffix == ".ipynb")):
        parser.error(f"Expected a project directory or .ipynb file: {project}")
    if args.export:
        if args.export.exists() and args.export.samefile(project):
            parser.error("Choose an export path separate from the input.")
        args.export.write_text(render_page(project), encoding="utf-8")
    else:
        try:
            serve(project, args.port, trace_dir=args.trace_dir, trace_db=args.trace_db, supabase=args.supabase)
        except (OSError, ValueError) as exc:
            parser.exit(1, f"Could not start Studio: {exc}\n")
