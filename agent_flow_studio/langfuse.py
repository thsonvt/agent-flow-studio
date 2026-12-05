"""Load the structure of one run from the Langfuse Observations API v2."""

import base64
import json
import os
import re
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_BYTES = 8 * 1024 * 1024
MAX_OBSERVATIONS = 2000
FIELDS = ("id", "traceId", "type", "name", "parentObservationId", "startTime", "endTime", "level")
ATTRIBUTES = ("agent.name", "graph.node.id", "tool.name", "openinference.span.kind")


def _base_url():
    return os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST", "")


def configured():
    return bool(_base_url() and os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _observation(row, trace_id):
    if not isinstance(row, dict) or row.get("traceId") != trace_id:
        raise RuntimeError("Langfuse returned an observation outside the requested trace.")
    result = {key: row[key] for key in FIELDS if isinstance(row.get(key), str)}
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        attributes = metadata.get("attributes")
        sources = (metadata, attributes) if isinstance(attributes, dict) else (metadata,)
        result["metadata"] = {key: src[key] for src in sources for key in ATTRIBUTES
                              if isinstance(src.get(key), str)}
    return result


def fetch_trace(trace_id):
    """Fetch all pages or raise. Credentials and conversation payloads stay off the UI."""
    if not isinstance(trace_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", trace_id):
        raise ValueError("Enter a trace ID containing letters, numbers, underscores or hyphens.")
    if not configured():
        raise RuntimeError("Configure the Langfuse base URL and both project keys on the Studio server.")
    base = _base_url().rstrip("/")
    try:
        url = urlsplit(base)
        local_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or (url.scheme != "https" and not local_http)):
            raise ValueError
        endpoint = base + "/api/public/v2/observations"
    except ValueError:
        raise RuntimeError("Set the Langfuse base URL to HTTPS or a loopback HTTP address.") from None
    credentials = os.environ["LANGFUSE_PUBLIC_KEY"] + ":" + os.environ["LANGFUSE_SECRET_KEY"]
    headers = {"Authorization": "Basic " + base64.b64encode(credentials.encode()).decode("ascii")}
    params = {"traceId": trace_id, "fields": "core,basic,metadata", "expandMetadata": "attributes", "limit": 100}
    opener = build_opener(_NoRedirect)
    rows = []
    cursors = set()
    remaining = MAX_BYTES
    deadline = monotonic() + 30
    while len(cursors) < 64:
        timeout = min(8, deadline - monotonic())
        if timeout <= 0:
            raise RuntimeError("Langfuse took too long to return the complete trace. Try again.")
        try:
            request = Request(endpoint + "?" + urlencode(params), headers=headers)
            with opener.open(request, timeout=timeout) as response:
                raw = response.read(remaining + 1)
            remaining -= len(raw)
            if remaining < 0:
                raise RuntimeError("This trace exceeds the 8 MiB Langfuse read limit.")
            page = json.loads(raw)
        except HTTPError as exc:
            exc.close()
            raise RuntimeError(f"Langfuse returned HTTP {exc.code}. Check the base URL and project access.") from None
        except (URLError, OSError, HTTPException, ValueError, RecursionError):
            raise RuntimeError("Could not read observations from Langfuse. Check the server configuration and retry.") from None
        if not isinstance(page, dict) or not isinstance(page.get("data"), list) or not isinstance(page.get("meta"), dict):
            raise RuntimeError("Langfuse returned an invalid observations page.")
        if len(rows) + len(page["data"]) > MAX_OBSERVATIONS:
            raise RuntimeError("This trace exceeds the 2,000 observation limit.")
        rows.extend(_observation(row, trace_id) for row in page["data"])
        cursor = page["meta"].get("cursor")
        if cursor is None:
            if not rows:
                raise RuntimeError("No observations found. Check the project and trace ID, or retry after ingestion.")
            return {"id": trace_id, "observations": rows}
        if not isinstance(cursor, str) or not cursor or len(cursor) > 8192 or cursor in cursors:
            raise RuntimeError("Langfuse returned an invalid pagination cursor.")
        cursors.add(cursor)
        params["cursor"] = cursor
    raise RuntimeError("This trace exceeds the Langfuse pagination limit.")
