import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.git_review import compare


DEFINITIONS = """from agents import Agent
raise RuntimeError("never execute inspected source")
one = Agent(name="One")
two = Agent(name="Two")
root = Agent(name="Root", handoffs=[one])
"""


class GitReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "sample project"
        self.project.mkdir()
        self.file = self.project / "router.py"
        self.file.write_text(DEFINITIONS)
        self.git("init", "-q")
        self.git("config", "user.name", "Reviewer")
        self.git("config", "user.email", "review@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.base = self.commit("Initial", "First Author")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def commit(self, message, author):
        self.git("add", "-A")
        self.git("commit", "-qm", message, "--author", f"{author} <example@example.org>")
        return self.git("rev-parse", "HEAD")

    def test_net_changes_credit_each_commit_including_removed_route(self):
        self.file.write_text(DEFINITIONS.replace("[one]", "[]"))
        remove = self.commit("Remove handoff", "Alice Example")
        self.file.write_text(DEFINITIONS.replace("[one]", "[two]"))
        add = self.commit("Add replacement", "Bob Example")
        self.file.write_text("\n" + self.file.read_text())
        tip = self.commit("Shift lines", "Charlie Example")
        report = compare(self.project, self.base, tip)
        rows = {(r["status"], r["author"], r["commit"], r["attribution"]) for r in report["changes"]}
        self.assertEqual(rows, {("removed", "Alice Example", remove, "commit"),
                                ("added", "Bob Example", add, "commit")})
        self.assertEqual((report["base"], report["target"]), (self.base, tip))
        self.assertFalse(compare(self.project, add, tip)["changes"])

    def test_working_tree_combines_committed_and_uncommitted_edits(self):
        self.file.write_text(DEFINITIONS.replace("[one]", "[one, two]"))
        added = self.commit("Add second route", "Committed Author")
        self.file.write_text(DEFINITIONS.replace("[one]", "[two]"))
        report = compare(self.project, self.base)
        self.assertIsNone(report["target"])
        kinds = {(r["status"], r["attribution"], r["commit"], r["author"]) for r in report["changes"]}
        self.assertEqual(kinds, {("removed", "working-tree", None, None),
                                 ("added", "commit", added, "Committed Author")})

    def test_divergent_revisions_report_comparison_without_guessing_an_author(self):
        self.file.write_text(DEFINITIONS.replace("[one]", "[]"))
        branch = self.commit("Remove route", "Other Branch")
        self.git("checkout", "-q", "--detach", self.base)
        (self.project / "notes.txt").write_text("different history")
        tip = self.commit("Other work", "Main Branch")
        report = compare(self.project, branch, tip)
        self.assertTrue(report["warnings"])
        self.assertEqual({(r["attribution"], r["commit"], r["author"]) for r in report["changes"]},
                         {("unknown", None, None)})

    def test_merge_does_not_credit_integrator_with_feature_branch_work(self):
        self.git("checkout", "-qb", "feature")
        self.file.write_text(DEFINITIONS.replace("[one]", "[]"))
        self.commit("Remove handoff on feature branch", "Feature Author")
        self.git("checkout", "-qb", "integrate", self.base)
        self.git("merge", "--no-ff", "-qm", "Merge feature", "feature")
        report = compare(self.project, self.base, "HEAD")
        row, = report["changes"]
        self.assertEqual((row["status"], row["attribution"], row["author"]), ("removed", "unknown", None))
        self.assertTrue(any("Merge" in w for w in report["warnings"]))

    def test_unresolved_and_broken_history_do_not_get_false_authorship(self):
        self.file.write_text(DEFINITIONS.replace("[one]", "runtime_handoffs()"))
        intermediate = self.commit("Determine route at runtime", "Dynamic Author")
        self.file.write_text(DEFINITIONS.replace("[one]", "[]"))
        tip = self.commit("Remove dynamic handoffs", "Later Author")
        report = compare(self.project, self.base, tip)
        row, = report["changes"]
        self.assertEqual((row["attribution"], row["author"]), ("unknown", None))
        self.assertTrue(report["warnings"])
        self.file.write_text("Syntax Error!\n")
        self.commit("Incomplete intermediate code", "Unrelated Author")
        self.file.write_text(DEFINITIONS)
        report = compare(self.project, intermediate)
        self.assertEqual(report["changes"][0]["attribution"], "unknown")
        self.assertTrue(report["warnings"])

    def test_project_created_after_base_untracked_file_and_symlink(self):
        self.git("mv", "sample project", "committed sample")
        tip = self.commit("Relocate example", "Move Author")
        created = self.root / "committed sample"
        report = compare(created, self.base, tip)
        self.assertEqual({(r["status"], r["author"]) for r in report["changes"]}, {("added", "Move Author")})
        removed = compare(self.project, self.base, tip)
        self.assertEqual({r["status"] for r in removed["changes"]}, {"removed"})
        (created / "new.py").write_text(DEFINITIONS)
        (created / "external.py").symlink_to(created / "new.py")
        (created / "ignored.py").write_text(DEFINITIONS)
        (created / ".gitignore").write_text("ignored.py\n")
        self.assertEqual({r["workflow"] for r in compare(created)["changes"]}, {"new.py"})

    def test_notebook_with_sibling_tool(self):
        self.file.write_text("def lookup(): pass\n")
        p = self.project / "flow.ipynb"
        p.write_text(json.dumps({"cells": [{"cell_type": "code", "source":
            "from agents import Agent\nfrom router import lookup\nx = Agent(name='Root', tools=[lookup])"}]}))
        report = compare(p)
        self.assertEqual([(r["kind"], r["workflow"]) for r in report["changes"]], [("tool", "flow.ipynb")])
        self.assertEqual(report["changes"][0]["source"].get("cell"), 1)

    def test_bad_inputs_and_non_repository(self):
        for ref in ("--all", "unknown-branch", "HEAD\x00", ""):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                compare(self.project, ref)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, "git repository"):
            compare(Path(directory))
