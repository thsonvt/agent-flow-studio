import ast
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from agent_flow_studio.editing import StaleRevision, change, metadata


class EditingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve()
        self.file = self.project / "workflow.py"

    def edit(self, line, **settings):
        details = metadata(self.project, "workflow.py", line)
        return dict(path="workflow.py", line=line, revision=details["revision"], **settings)

    def test_model_switch_and_default_preserve_computed_models(self):
        self.file.write_text("from agents import Agent\na = Agent(name='A', model='old')\nb = Agent(name='B', model=pick_model())\n")
        change(self.project, self.edit(2, fields={"model": "next-model"}), True)
        self.assertEqual(metadata(self.project, "workflow.py", 2)["fields"]["model"], "next-model")
        change(self.project, self.edit(2, fields={"model": ""}), True)
        self.assertIn("model=None", self.file.read_text())
        self.assertNotIn("model", metadata(self.project, "workflow.py", 3)["fields"])

    def test_forward_route_and_reverse_route_run(self):
        code = """from agents import Agent
def build():
    orders = Agent(name="Orders", instructions="Check order", handoffs=[])
    complaints = Agent(name="Complaints", handoffs=[orders])
    return orders, complaints
"""
        self.file.write_text(code)
        payload = self.edit(3, fields={"instructions": "If the customer escalates, pass to complaints."},
                            selected_routes=["complaints"])
        preview = change(self.project, payload)
        self.assertFalse(preview["saved"])
        self.assertEqual(code, self.file.read_text())
        saved = change(self.project, payload, True)
        self.assertEqual(saved["diff"], preview["diff"])
        source = self.file.read_text()
        self.assertLess(source.index("complaints = Agent"), source.index("orders.handoffs = [complaints]"))
        # A stand-in exercises Python binding order and circular references without an SDK dependency.
        tree = ast.parse(source)
        del tree.body[0]
        env = {"Agent": SimpleNamespace}
        exec(compile(tree, "workflow.py", "exec"), env)
        orders, complaints = env["build"]()
        self.assertEqual(orders.instructions, payload["fields"]["instructions"])
        self.assertIs(orders.handoffs[0], complaints)
        self.assertIs(complaints.handoffs[0], orders)
        self.assertEqual(metadata(self.project, "workflow.py", 3)["selected_routes"], ["complaints"])
        change(self.project, self.edit(3, selected_routes=[]), True)
        self.assertIn("orders.handoffs = []", self.file.read_text())

    def test_concurrent_change_rejected(self):
        self.file.write_text("from agents import Agent\na = Agent(name='Reader')\n")
        payload = self.edit(2, fields={"name": "Research"})
        self.file.write_text("# updated\n" + self.file.read_text())
        with self.assertRaises(StaleRevision):
            change(self.project, payload, True)
        self.assertTrue(self.file.read_text().startswith("# updated"))

    def test_dynamic_inputs_unchanged(self):
        dynamic = "from agents import Agent\na = Agent(name='Reader', instructions=prompt(), handoffs=routing())\n"
        self.file.write_text(dynamic)
        details = metadata(self.project, "workflow.py", 2)
        self.assertNotIn("instructions", details["fields"])
        self.assertFalse(details["routes_editable"])
        with self.assertRaises(ValueError):
            change(self.project, self.edit(2, fields={"instructions": "Replace callback"}), True)
        with self.assertRaises(ValueError):
            change(self.project, self.edit(2, selected_routes=[]), True)
        self.assertEqual(dynamic, self.file.read_text())

    def test_can_add_literal_preserving_encoding_comments_and_newlines(self):
        original = "# coding: latin-1\r\nfrom agents import Agent as Worker\r\na = Worker(name='café')  # keep\r\n"
        self.file.write_bytes(original.encode("latin1"))
        change(self.project, self.edit(3, fields={"instructions": "We'll handle 日本語.\nNext line."}), True)
        output = self.file.read_bytes()
        self.assertIn(b"# keep\r\n", output)
        self.assertEqual(output.count(b"\r\n"), output.count(b"\n"))
        self.assertIn("café".encode("latin1"), output)
        self.assertEqual(metadata(self.project, "workflow.py", 3)["fields"]["instructions"], "We'll handle 日本語.\nNext line.")

    def test_symlink_and_path_traversal(self):
        self.file.write_text("from agents import Agent\na = Agent(name='Example')\n")
        (self.project / "link.py").symlink_to(self.file)
        for path in ("../workflow.py", "link.py", str(self.file)):
            with self.assertRaises(ValueError):
                metadata(self.project, path, 2)

    def test_scope_and_intervening_statements_bound_destinations(self):
        self.file.write_text("""from agents import Agent
a = Agent(name="Same")
observe(a)
b = Agent(name="Later")
def other():
    c = Agent(name="Nested")
    return c
""")
        self.assertEqual(metadata(self.project, "workflow.py", 2)["routes"], [])
        self.assertEqual(metadata(self.project, "workflow.py", 4)["routes"], [{"id":"a", "label":"Same"}])
        self.assertEqual(metadata(self.project, "workflow.py", 6)["routes"], [])
