"""Local DuckDB storage for run traces and SDK conversation history."""

import asyncio
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock


_LOCK = Lock()
_COLUMNS = "id, name, status, start_time, end_time, updated_at, source_path, variant"
_SCHEMA = """
    CREATE TABLE IF NOT EXISTS traces (
        id VARCHAR PRIMARY KEY,
        name VARCHAR,
        status VARCHAR NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
        start_time VARCHAR NOT NULL,
        end_time VARCHAR,
        updated_at VARCHAR NOT NULL,
        source_path VARCHAR,
        variant VARCHAR,
        observations JSON NOT NULL
    );
    CREATE TABLE IF NOT EXISTS conversation_messages (
        session_id VARCHAR NOT NULL,
        position BIGINT NOT NULL,
        message JSON NOT NULL,
        PRIMARY KEY (session_id, position)
    )
"""


def _summary(row):
    run_id, name, status, start, end, updated, path, variant = row
    return {"id": run_id, "name": name, "status": status, "startTime": start, "endTime": end,
            "updatedAt": updated, "source": {"path": path, "variant": variant} if path is not None else None}


class TraceDB:
    def __init__(self, path):
        try:
            import duckdb
        except ImportError as exc:
            raise OSError("Install the DuckDB extra with pip install '.[duckdb]' to use database history.") from exc
        self._duckdb = duckdb
        self.path = Path(path).expanduser().absolute()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute(_SCHEMA)

    @contextmanager
    def _connection(self):
        # Use one short connection per operation so a second process can take its turn.
        with _LOCK:
            if self.path.is_symlink():
                raise OSError("Choose a database file that is not a symlink.")
            creating = not self.path.exists()
            deadline = time.monotonic() + 3
            try:
                while True:
                    try:
                        db = self._duckdb.connect(str(self.path))
                        break
                    except self._duckdb.IOException as exc:
                        message = str(exc).lower()
                        conflict = "conflicting lock is held" in message or "being used by another process" in message
                        if not conflict or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.025)
                try:
                    if creating:
                        os.chmod(self.path, 0o600)
                    yield db
                finally:
                    db.close()
            except self._duckdb.Error as exc:
                raise OSError(f"Could not access the DuckDB trace history: {exc}") from exc

    def list(self):
        with self._connection() as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM traces ORDER BY "
                              "TRY_CAST(start_time AS TIMESTAMPTZ) DESC NULLS LAST, id DESC").fetchall()
        return [_summary(row) for row in rows]

    def get(self, run_id):
        with self._connection() as db:
            row = db.execute(f"SELECT {_COLUMNS}, observations FROM traces WHERE id = ?", [run_id]).fetchone()
        if row is None:
            raise FileNotFoundError("Run not found.")
        return {**_summary(row[:-1]), "observations": json.loads(row[-1])}

    def _store(self, document, *, replace):
        if (not isinstance(document, dict) or not isinstance(document.get("id"), str)
                or not document["id"] or document.get("status") not in ("running", "completed", "failed")
                or not isinstance(document.get("startTime"), str) or not isinstance(document.get("observations"), list)):
            raise ValueError("Invalid local run snapshot.")
        source = document.get("source") or {}
        if not isinstance(source, dict):
            raise ValueError("Invalid local run source.")
        updated = document.get("updatedAt") or datetime.now(timezone.utc).isoformat(timespec="microseconds")
        values = (document["id"], document.get("name"), document["status"], document["startTime"],
                  document.get("endTime"), updated, source.get("path"), source.get("variant"),
                  json.dumps(document["observations"], ensure_ascii=False, allow_nan=False))
        with self._connection() as db:
            insert = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
            row = db.execute(f"{insert} INTO traces ({_COLUMNS}, observations) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id", values).fetchone()
        return row is not None

    def save(self, document):
        self._store(document, replace=True)

    def import_run(self, document):
        return self._store(document, replace=False)

    def session(self, session_id):
        return DuckDBSession(self, session_id)


class DuckDBSession:
    """OpenAI Agents SDK session protocol on the same database as run history."""

    session_settings = None

    def __init__(self, store, session_id):
        self.store = store
        self.session_id = session_id

    def _query(self, sql, *params):
        with self.store._connection() as db:
            return db.execute(sql, [self.session_id, *params]).fetchall()

    async def get_items(self, limit=None):
        if limit is not None and limit <= 0:
            return []
        rows = await asyncio.to_thread(self._query,
            "SELECT message FROM conversation_messages WHERE session_id = ? ORDER BY position DESC LIMIT ?", limit)
        return [json.loads(message) for message, in reversed(rows)]

    def _add_items(self, items):
        messages = [json.dumps(item, ensure_ascii=False, allow_nan=False) for item in items]
        with self.store._connection() as db:
            db.execute("BEGIN TRANSACTION")
            last, = db.execute("SELECT coalesce(max(position), 0) FROM conversation_messages WHERE session_id = ?",
                               [self.session_id]).fetchone()
            db.executemany("INSERT INTO conversation_messages (session_id, position, message) VALUES (?, ?, ?)",
                           [(self.session_id, pos, msg) for pos, msg in enumerate(messages, last + 1)])
            db.execute("COMMIT")

    async def add_items(self, items):
        if items:
            await asyncio.to_thread(self._add_items, items)

    async def pop_item(self):
        rows = await asyncio.to_thread(self._query,
            "DELETE FROM conversation_messages WHERE session_id = ? AND position = "
            "(SELECT max(position) FROM conversation_messages WHERE session_id = ?) RETURNING message", self.session_id)
        return json.loads(rows[0][0]) if rows else None

    async def clear_session(self):
        await asyncio.to_thread(self._query, "DELETE FROM conversation_messages WHERE session_id = ?")
