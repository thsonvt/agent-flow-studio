"""Compare statically discovered routes without checking out or importing Git revisions."""

import os
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from .review_routes import collect_routes
from .source import SKIP


def _git(directory, *args, stdin=None, stdout=subprocess.PIPE):
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "--literal-pathspecs", "-c", "core.fsmonitor=false",
             "-C", str(directory), *args],
            stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, check=True,
        )
    except FileNotFoundError as exc:
        raise ValueError("Install Git to compare flow revisions.") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(exc.stderr.decode(errors="replace").strip() or "Git command failed.") from exc
    return result.stdout


def _resolve(repo, ref):
    if not isinstance(ref, str) or not ref or ref.startswith("-") or "\0" in ref:
        raise ValueError("Enter a Git commit, branch, or tag.")
    return _git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def _write_blobs(repo, root, sources):
    # Spool the batch to disk; memory usage stays proportional to a single Python source file.
    with TemporaryFile() as requests, TemporaryFile() as blobs:
        requests.writelines(oid + b"\n" for _, oid in sources)
        requests.seek(0)
        _git(repo, "cat-file", "--batch", stdin=requests, stdout=blobs)
        blobs.seek(0)
        for path, oid in sources:
            header = blobs.readline().split()
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise ValueError(f"Could not read Git blob for {path}.")
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blobs.read(int(header[2])))
            if blobs.read(1) != b"\n":
                raise ValueError(f"Incomplete Git blob for {path}.")


class _Snapshots:
    def __init__(self, project):
        project = Path(project).absolute()
        directory = project
        while not directory.is_dir():
            directory = directory.parent
        self.repo = Path(os.fsdecode(_git(directory, "rev-parse", "--show-toplevel").rstrip(b"\n")))
        project = project.resolve()
        self.filename = project.name if not project.is_dir() and project.suffix in {".py", ".ipynb"} else None
        self.scope = (project.parent if self.filename else project).relative_to(self.repo)
        self.cache_key = None
        self.cache_value = None

    def _path(self, raw):
        path = Path(os.fsdecode(raw)).relative_to(self.scope)
        if ".." in path.parts or path.is_absolute():
            raise ValueError("Unsafe source path in Git tree.")
        if any(part.startswith(".") or part in SKIP for part in path.parts[:-1]):
            return None
        if path.suffix == ".py" or (path.suffix == ".ipynb" and (not self.filename or path.name == self.filename)):
            return path
        return None

    def read(self, commit):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            if commit is None:
                files = _git(self.repo, "ls-files", "-zco", "--exclude-standard", "--", str(self.scope))
                for raw in set(files.split(b"\0")) - {b""}:
                    path = self._path(raw)
                    if path is None:
                        continue
                    src = self.repo / self.scope / path
                    if src.resolve() != src or not src.exists() or not stat.S_ISREG(src.stat().st_mode):
                        continue
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, root / path)
            else:
                tree = _git(self.repo, "ls-tree", "-rz", "--full-tree", commit, "--", str(self.scope))
                sources = []
                for entry in tree.split(b"\0"):
                    if entry:
                        header, raw = entry.split(b"\t", 1)
                        mode, _, oid = header.split()
                        path = self._path(raw)
                        if mode in {b"100644", b"100755"} and path is not None:
                            sources.append((path, oid))
                if sources == self.cache_key:
                    return self.cache_value
                _write_blobs(self.repo, root, sources)
            selected = root / self.filename if self.filename else root
            result = collect_routes(selected) if selected.exists() else ({}, [])
            if commit is not None:
                self.cache_key, self.cache_value = sources, result
            return result


def _transitions(repo, base, tip, working_tree, warnings):
    """Walk backward from the target, yielding the parent snapshot for each transition."""
    if working_tree:
        yield tip, "working-tree", None, None
    if tip == base:
        return
    history = _git(repo, "log", "--first-parent", "--no-show-signature", "--no-decorate", "--no-color",
                   "--no-notes", "--format=%H%x00%P%x00%an", "-z", f"{base}..{tip}")
    fields = history.split(b"\0")[:-1]
    commits = list(zip(fields[::3], fields[1::3], fields[2::3]))
    if not commits or commits[-1][1].split()[:1] != [base.encode()]:
        warnings.append("The base is outside the target’s first-parent history. Commit authors are unavailable.")
        return
    for sha, parents, author in commits:
        first, *other_parents = parents.split()
        kind = "merge" if other_parents else "commit"
        yield first.decode(), kind, sha.decode(), author.decode(errors="replace") or None


def compare(project, base="HEAD", target=None):
    """Report net additions/removals and the last provable transition for each route."""
    snapshots = _Snapshots(project)
    repo = snapshots.repo
    base = _resolve(repo, base)
    tip = _resolve(repo, "HEAD" if target is None else target)
    before, base_warnings = snapshots.read(base)
    after, target_warnings = snapshots.read(tip if target is not None else None)
    warnings = list(dict.fromkeys([*base_warnings, *target_warnings]))
    changes = {}
    for routes, other, status in ((before, after, "removed"), (after, before, "added")):
        for key, route in routes.items():
            if key not in other:
                changes[key] = dict(route, status=status, attribution="unknown", author=None, commit=None)

    pending = set(changes)
    current_warnings = target_warnings
    if pending:
        for parent, kind, commit, author in _transitions(repo, base, tip, target is None, warnings):
            try:
                previous, parent_warnings = (before, base_warnings) if parent == base else snapshots.read(parent)
            except ValueError:
                warnings.append(f"Could not interpret revision {parent[:12]}. Remaining authors are unknown.")
                break
            for key in list(pending):
                row = changes[key]
                added = row["status"] == "added"
                if ((key not in previous and _unresolved(row, parent_warnings))
                        or (not added and _unresolved(row, current_warnings))):
                    warnings.append(f"{row['workflow']}: unresolved declarations prevent attribution.")
                elif (key in previous) == added:
                    continue
                elif kind == "merge":
                    warnings.append(f"Merge {commit[:12]} changed a route; its individual author is unknown.")
                else:
                    row.update(attribution=kind, commit=commit, author=author)
                pending.remove(key)
            if not pending:
                break
            current_warnings = parent_warnings
    return {"base": base, "target": tip if target is not None else None,
            "changes": list(changes.values()), "warnings": list(dict.fromkeys(warnings))}


def _unresolved(route, warnings):
    context = route["workflow"]
    if route["variant"]:
        context += f" ({route['variant']})"
    return any(message.startswith(context + ":") for message in warnings)
