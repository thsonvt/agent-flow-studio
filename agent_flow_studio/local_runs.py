"""Read atomically published SDK run snapshots from one local directory."""

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock


RUN_ID = re.compile(r"trace_[0-9a-fA-F]{32}")


def _updated_at(mtime_ns):
    seconds, nanos = divmod(mtime_ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{nanos:09d}Z"


class LocalRuns:
    def __init__(self, directory):
        self.directory = Path(directory).absolute()
        self._summaries = {}
        self._lock = Lock()

    def _directory_stat(self):
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError("Choose a trace directory that is not a symlink.")
        return info

    def _read(self, path, directory_stat):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError("Run not found.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (not stat.S_ISREG(opened.st_mode)
                    or not os.path.samestat(directory_stat, self._directory_stat())):
                raise FileNotFoundError("Run not found.")
            # Platforms without O_NOFOLLOW must also verify the open file before reading.
            if not hasattr(os, "O_NOFOLLOW") and not os.path.samestat(opened, path.lstat()):
                raise FileNotFoundError("Run not found.")
            doc = json.load(stream)
        if (not isinstance(doc, dict) or doc.get("id") != path.stem
                or not isinstance(doc.get("observations"), list)
                or doc.get("status") not in ("running", "completed", "failed")
                or not isinstance(doc.get("startTime"), str)):
            raise ValueError("Invalid local run snapshot.")
        doc["updatedAt"] = _updated_at(opened.st_mtime_ns)
        return doc, opened

    def get(self, run_id):
        if not RUN_ID.fullmatch(run_id):
            raise FileNotFoundError("Run not found.")
        return self._read(self.directory / (run_id + ".json"), self._directory_stat())[0]

    def list(self):
        with self._lock:
            try:
                root = self._directory_stat()
                paths = list(self.directory.glob("trace_*.json"))
            except FileNotFoundError:
                self._summaries.clear()
                return []
            current = {}
            for path in paths:
                if not RUN_ID.fullmatch(path.stem):
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    version = (info.st_ino, info.st_mtime_ns, info.st_size)
                    cached = self._summaries.get(path.stem)
                    if cached is None or cached[0] != version:
                        try:
                            doc, info = self._read(path, root)
                        except (ValueError, RecursionError):
                            current[path.stem] = (version, None)
                            continue
                        summary = {key: doc.get(key) for key in
                                   ("id", "name", "status", "startTime", "endTime", "updatedAt", "source")}
                        cached = ((info.st_ino, info.st_mtime_ns, info.st_size), summary)
                    current[path.stem] = cached
                except OSError:
                    continue
            self._summaries = current
            return sorted((summary for _, summary in current.values() if summary is not None),
                          key=lambda item: (item["startTime"], item["id"]), reverse=True)
