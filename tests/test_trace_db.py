import asyncio
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from agent_flow_studio.trace_db import TraceDB


def snapshot(run_id, start="2026-12-05T00:00:00.000000+00:00"):
    return {"id": run_id, "name": "Support", "status": "running", "startTime": start,
            "endTime": None, "source": {"path": "router.py", "variant": "TRIAGE"},
            "updatedAt": "2026-12-05T00:00:00.090123456Z",
            "observations": [{"id": "b", "name": "Café", "endTime": None},
                             {"id": "a", "parentObservationId": "b", "metadata": {"nested": [False, 3]}}]}


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "requires the optional duckdb extra")
class TraceDBTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history" / "traces.duckdb"
        self.store = TraceDB(self.path)

    def test_snapshots_round_trip_and_repeat_import_preserves_updates(self):
        original = snapshot("trace_" + "1" * 32)
        other = snapshot("trace_" + "2" * 32, "2026-12-05T01:01:00.000000+01:00")
        self.assertTrue(self.store.import_run(original))
        self.assertEqual(self.store.get(original["id"]), original)
        self.store.save(other)
        final = {**original, "status": "completed", "endTime": other["startTime"], "observations": []}
        final.pop("updatedAt")
        self.store.save(final)
        self.assertFalse(self.store.import_run(original))
        reopened = TraceDB(self.path)
        newer, older = reopened.list()
        self.assertEqual((newer["id"], older["id"]), (other["id"], original["id"]))
        self.assertNotIn("observations", older)
        self.assertNotEqual(older["updatedAt"], original["updatedAt"])
        self.assertEqual(reopened.get(original["id"]), {**final, "updatedAt": older["updatedAt"]})
        with self.assertRaises(FileNotFoundError):
            reopened.get("missing")
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_concurrent_threads_and_a_separate_process_release_their_connections(self):
        from duckdb import connect

        documents = [snapshot(f"trace_{i:032x}") for i in range(12)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.store.save, documents))
            self.assertEqual(list(pool.map(self.store.get, (doc["id"] for doc in documents))), documents)
        script = """
import sys
from agent_flow_studio.trace_db import TraceDB
import duckdb
store = TraceDB(sys.argv[1])
doc = store.get(sys.argv[2])
doc['status'] = 'failed'
store.save(doc)
with duckdb.connect(sys.argv[1]) as db:
    print('locked', flush=True)
    sys.stdin.readline()
"""
        child = subprocess.Popen([sys.executable, "-c", script, str(self.path), documents[0]["id"]],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "locked")
            conflict = threading.Event()

            def open_file(*args):
                try:
                    return connect(*args)
                except self.store._duckdb.IOException:
                    conflict.set()
                    raise

            with ThreadPoolExecutor(max_workers=1) as pool, patch.object(self.store._duckdb, "connect", open_file):
                future = pool.submit(self.store.list)
                try:
                    self.assertTrue(conflict.wait(timeout=5), "parent should see the child's file lock")
                finally:
                    child.stdin.close()
                self.assertEqual(len(future.result(timeout=8)), len(documents))
            self.assertEqual(child.wait(timeout=8), 0)
            self.assertEqual(self.store.get(documents[0]["id"])["status"], "failed")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=8)
            child.stdout.close()
            child.stdin.close()

    def test_ordinary_io_failure_is_not_retried(self):
        with patch.object(self.store._duckdb, "connect", side_effect=self.store._duckdb.IOException("disk full")) as call:
            with self.assertRaisesRegex(OSError, "disk full"):
                self.store.list()
        call.assert_called_once()

    def test_session_replay_pop_clear_and_isolation_survive_reopening(self):
        # Upgrade a trace-only database in place.
        run = snapshot("trace_" + "3" * 32)
        self.store.save(run)
        with self.store._connection() as db:
            db.execute("DROP TABLE conversation_messages")
        store = TraceDB(self.path)
        self.assertEqual(store.get(run["id"]), run)
        session = store.session("channel:thread-1")
        other = store.session("channel:thread-2")
        items = [{"role": "user", "content": "Café"}, {"type": "function_call", "call_id": "test"},
                 {"type": "function_call_output", "call_id": "test", "output": "42"}]

        async def exercise():
            await session.add_items(items)
            await session.add_items([])
            await other.add_items(items[:1])
            reopened = TraceDB(self.path).session("channel:thread-1")
            self.assertEqual(await reopened.get_items(), items)
            self.assertEqual(await reopened.get_items(limit=2), items[-2:])
            self.assertEqual(await reopened.get_items(limit=0), [])
            self.assertEqual(await reopened.pop_item(), items[-1])
            self.assertEqual(await session.get_items(), items[:2])
            await reopened.clear_session()
            self.assertIsNone(await session.pop_item())
            self.assertEqual(await other.get_items(), items[:1])

        asyncio.run(exercise())

    def test_concurrent_session_appends_preserve_batches_and_reject_partial_writes(self):
        async def exercise():
            session = self.store.session("shared")
            batches = [[{"role": "user", "content": f"{i}-{j}"} for j in range(3)] for i in range(4)]
            await asyncio.gather(*(session.add_items(batch) for batch in batches))
            before = await session.get_items()
            self.assertCountEqual([before[i:i + 3] for i in range(0, len(before), 3)], batches)
            with self.assertRaises(ValueError):
                await session.add_items([{"role": "user", "content": "new"}, {"invalid": float("nan")}])
            self.assertEqual(await session.get_items(), before)

        asyncio.run(exercise())
