"""Report changes to configured agent routes between Git revisions."""

import argparse
import json
import re
import sys
from pathlib import Path

from .git_review import compare
from .local_runs import LocalRuns
from .review_evidence import attach_evidence


def _code(value):
    """Keep repository-supplied text inside one Markdown code span."""
    text = "".join(char if char.isprintable() else " " for char in str(value))
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    return f"{fence} {text} {fence}"


def format_markdown(report):
    target = report["target"] or "working tree"
    lines = ["## Agent flow review", "", f"{_code(report['base'])} → {_code(target)}"]
    changes = report["changes"]
    if not changes:
        lines.extend(["", "No changes detected in the resolved routes."])
    for change in changes:
        source = change["source"]
        location = source["path"]
        if source.get("cell") is not None:
            location += f" (cell {source['cell']})"
        location += f":{source['line']}"
        scope = change["workflow"]
        if change["variant"]:
            scope += " / " + change["variant"]
        if change["attribution"] == "commit":
            attribution = f"{_code(change['author'])} in {_code(change['commit'][:12])}"
        elif change["attribution"] == "working-tree":
            attribution = "Uncommitted change"
        else:
            attribution = "Commit attribution unavailable"
        side = "Base" if change["status"] == "removed" else "Target"
        route = f"{_code(change['from'])} → {_code(change['to'])}"
        if change.get("toolName"):
            route += f" (tool name {_code(change['toolName'])})"
        bullet = (f"- **{change['status'].capitalize()}** {_code(change['kind'])} "
                  f"{route} in {_code(scope)}. "
                  f"{side} source {_code(location)}. {attribution}.")
        if change.get("toolName"):
            bullet += f" Registered tool name {_code(change['toolName'])}."
        if observed := change.get("lastObserved"):
            bullet += f" Last observed in {_code(observed['id'])} at {_code(observed['startTime'])}."
        lines.extend(["", bullet])
    if report.get("evidenceNote"):
        lines.extend(["", report["evidenceNote"]])
    if report["warnings"]:
        lines.extend(["", "### Review notes", ""])
        lines.extend(f"- {_code(note)}" for note in report["warnings"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", type=Path, default=Path.cwd(),
                        help="Project directory or Python notebook (default: current directory)")
    parser.add_argument("--base", default="HEAD", help="Base Git revision (default: HEAD)")
    parser.add_argument("--target", help="Target Git revision (default: working tree)")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--trace-dir", type=Path,
                        help="Include matching local SDK run snapshots from this directory")
    parser.add_argument("--fail-on-removal", action="store_true",
                        help="Return exit status 1 if a resolved route was removed")
    args = parser.parse_args(argv)
    try:
        report = compare(args.project, args.base, args.target)
        if args.trace_dir is not None:
            if not args.trace_dir.is_dir() or args.trace_dir.is_symlink():
                raise ValueError("Choose an existing local trace directory.")
            attach_evidence(report, LocalRuns(args.trace_dir))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(2, f"Agent flow review failed: {exc}\n")
    print(json.dumps(report, indent=2) if args.format == "json" else format_markdown(report))
    return int(args.fail_on_removal and any(row["status"] == "removed" for row in report["changes"]))


if __name__ == "__main__":
    sys.exit(main())
