"""Read and write structural SDK run traces using the Supabase Data API."""

import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_RUN_FIELDS = "id,name,status,start_time,end_time,updated_at,source_path,variant,commit_sha"
_RECENT_RUNS = 100
_SPAN_FIELDS = {
    "id": "id", "parentObservationId": "parent_id", "type": "type", "name": "name",
    "startTime": "start_time", "endTime": "end_time", "level": "level",
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _summary(row):
    path = row["source_path"]
    return {
        "id": row["id"], "name": row["name"], "status": row["status"],
        "startTime": row["start_time"], "endTime": row["end_time"], "updatedAt": row["updated_at"],
        "source": {"path": path, "variant": row["variant"]} if path else None,
        "commit": row["commit_sha"],
    }


class SupabaseStore:
    def __init__(self, url, key):
        if not url or not key:
            raise ValueError("Set SUPABASE_URL and SUPABASE_SECRET_KEY on the server.")
        base = url.rstrip("/")
        parts = urlsplit(base)
        loopback = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parts.hostname or (parts.scheme != "https" and not loopback) or parts.username is not None
                or parts.path or parts.query or parts.fragment):
            raise ValueError("Use the HTTPS Supabase project URL, or loopback HTTP for a local stack.")
        self._base = base + "/rest/v1/"
        self._headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
        # Legacy local gateways use the service_role JWT as bearer. Modern secret keys are opaque.
        if key.count(".") == 2 and not key.startswith("sb_secret_"):
            self._headers["Authorization"] = "Bearer " + key
        self._opener = build_opener(_NoRedirect)

    @classmethod
    def from_env(cls):
        key = os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        return cls(os.getenv("SUPABASE_URL"), key)

    def _request(self, method, table, params=None, body=None, prefer=None):
        url = self._base + table
        if params:
            url += "?" + urlencode(params)
        headers = dict(self._headers)
        if prefer:
            headers["Prefer"] = prefer
        data = json.dumps(body, allow_nan=False).encode() if body is not None else None
        request = Request(url, data=data, headers=headers, method=method)
        # All writes below are replay-safe when the connection drops after a commit.
        for attempt in range(2):
            try:
                with self._opener.open(request, timeout=5) as response:
                    payload = response.read()
                return json.loads(payload) if payload else None
            except HTTPError as error:
                error.close()
                if attempt or error.code not in (408, 429, 500, 502, 503, 504):
                    raise OSError(f"Supabase {method} {table} returned HTTP {error.code}. "
                                  "Check the project key, Data API and trace migration.") from None
            except (URLError, TimeoutError, ConnectionError, HTTPException):
                if attempt:
                    raise OSError(f"Could not reach Supabase for {method} {table}.") from None
            time.sleep(0.2)

    def start_run(self, header):
        source = header.get("source") or {}
        row = {"id": header["id"], "name": header["name"], "status": "running",
               "start_time": header["startTime"], "source_path": source.get("path"),
               "variant": source.get("variant"), "commit_sha": header.get("commit")}
        self._request("POST", "afs_runs", body=row, prefer="resolution=ignore-duplicates,return=minimal")

    def append_spans(self, run_id, observations):
        rows = [{"run_id": run_id, **{column: span.get(field) for field, column in _SPAN_FIELDS.items()}}
                for span in observations]
        if rows:
            self._request("POST", "afs_spans", body=rows, prefer="resolution=ignore-duplicates,return=minimal")

    def finish_run(self, header):
        if header["status"] not in ("completed", "failed") or not header.get("endTime"):
            raise ValueError("A finished run needs a terminal status and endTime.")
        rows = self._request("PATCH", "afs_runs", {"id": "eq." + header["id"], "select": "id"},
                             {"status": header["status"], "end_time": header["endTime"],
                              "updated_at": header["endTime"]}, prefer="return=representation")
        if not rows:
            raise FileNotFoundError("Run not found.")

    def list(self):
        """Return the newest 100 run headers for the live picker."""
        rows = self._request("GET", "afs_runs", {"select": _RUN_FIELDS, "order": "start_time.desc,id.desc",
                                                 "limit": _RECENT_RUNS})
        return [_summary(row) for row in rows]

    def get(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
            raise FileNotFoundError("Run not found.")
        runs = self._request("GET", "afs_runs", {"select": _RUN_FIELDS, "id": "eq." + run_id})
        if not runs:
            raise FileNotFoundError("Run not found.")
        params = {"select": ",".join(_SPAN_FIELDS.values()), "run_id": "eq." + run_id,
                  "order": "id.asc", "limit": 500}
        observations = []
        while True:
            page = self._request("GET", "afs_spans", params)
            if not page:
                break
            observations.extend({field: row[column] for field, column in _SPAN_FIELDS.items()} for row in page)
            # A project's configured API cap can be smaller than the requested page size.
            cursor = "gt." + page[-1]["id"]
            if cursor == params.get("id"):
                raise OSError("Supabase returned a repeated span cursor.")
            params["id"] = cursor
        observations.sort(key=lambda row: (row["startTime"], row["id"]))
        return {**_summary(runs[0]), "observations": observations}
