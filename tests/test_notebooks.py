import json
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio import editing
from agent_flow_studio.server import source_location
from agent_flow_studio.source import discover


class NotebookDiscoveryTest(unittest.TestCase):
    def test_model_save_targets_only_the_selected_cell(self):
        cells = [
            {"cell_type": "code", "source": "%pip install example\nfrom agents import Agent as A"},
            {"cell_type": "code", "source": "other = A(name='Other', model='original')"},
            {"cell_type": "code", "source": ["triage = A(name='Café', model='original')\n",
                                             "await run(triage)"], "metadata": {"tag": "demo"},
             "execution_count": 3, "outputs": [{"output_type": "stream", "text": ["saved\n"]}]},
            {"cell_type": "code", "source": "dynamic = A(model=pick_model())"},
            {"cell_type": "code", "source": "implicit = A(name='Default')"},
        ]
        doc = {"nbformat": 4, "metadata": {"custom": True}, "cells": cells}
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            file = project / "case.ipynb"
            file.write_text(json.dumps(doc))
            original = file.read_bytes()
            details = editing.metadata(project, file.name, 1, cell=3)
            payload = dict(path=file.name, cell=3, line=1, revision=details["revision"],
                           fields={"model": "replacement"})
            self.assertFalse(editing.change(project, payload)["saved"])
            self.assertEqual(file.read_bytes(), original)
            self.assertTrue(editing.change(project, payload, save=True)["saved"])
            after = json.loads(file.read_bytes())
            self.assertIn("replacement", after["cells"][2]["source"][0])
            self.assertEqual(after["cells"][2]["source"][1:], cells[2]["source"][1:])
            after["cells"][2]["source"] = cells[2]["source"]
            self.assertEqual(after, doc)
            self.assertEqual(editing.metadata(project, file.name, 1, cell=3)["fields"]["model"], "replacement")
            with self.assertRaises(editing.StaleRevision):
                editing.change(project, payload, save=True)
            self.assertEqual(source_location(file, file.name, {}), (project, file.name))
            with self.assertRaises(ValueError):
                source_location(file, "other.ipynb", {})

            def set_fields(cell, fields):
                revision = editing.metadata(project, file.name, 1, cell=cell)["revision"]
                return editing.change(project, dict(payload, cell=cell, fields=fields, revision=revision), save=True)

            with self.assertRaises(ValueError):
                set_fields(4, {"model": "replacement"})
            with self.assertRaises(ValueError):
                set_fields(3, {"instructions": "unrequested"})
            set_fields(5, {"model": "replacement"})
            set_fields(5, {"model": ""})
            self.assertIn("model=None", json.loads(file.read_bytes())["cells"][4]["source"])

    def test_cross_cell_handoffs_tools_and_source_locations(self):
        cells = [
            {"cell_type": "markdown", "source": "fake = Agent(name='Markdown')"},
            {"cell_type": "code", "source": ["%pip install example\n",
                "from agents import Agent, Runner, function_tool\n",
                "raise RuntimeError('Cells must never execute')"]},
            {"cell_type": "code", "source": "@function_tool\ndef lookup(): pass"},
            {"cell_type": "code", "source": "%%bash\nfake = Agent(name='Bash')"},
            {"cell_type": "code", "source": "unfinished = ("},
            {"cell_type": "code", "source": "target = Agent(name='Target', tools=[lookup])"},
            {"cell_type": "code", "source": "root = Agent(name='Triage', handoffs=[target])\n"
                "await Runner.run(root, 'hello')",
             "outputs": [{"text": "fake = Agent(name='Output')"}]},
        ]
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            notebook = project / "case.ipynb"
            notebook.write_text(json.dumps({"nbformat": 4, "metadata": {}, "cells": cells}))
            (project / "other.py").write_text("from agents import Agent\na = Agent(name='Other')")
            direct, = discover(notebook)
            workflows = {flow["label"]: flow for flow in discover(project)}
            self.assertEqual(set(workflows), {"case.ipynb", "other.py"})
            self.assertEqual(workflows["case.ipynb"], direct)
            nodes = {node["id"]: node for node in direct["nodes"]}
            self.assertEqual(nodes[direct["root"]]["name"], "Triage")
            self.assertEqual({(n["name"], n["source"]["cell"], n["source"]["line"])
                              for n in nodes.values()},
                             {("lookup", 3, 2), ("Target", 6, 1), ("Triage", 7, 1)})
            self.assertTrue(all(n["source"]["path"] == notebook.name for n in nodes.values()))
            self.assertEqual({(nodes[e["from"]]["name"], e["kind"], nodes[e["to"]]["name"])
                              for e in direct["edges"]},
                             {("Triage", "handoff", "Target"), ("Target", "tool", "lookup")})

    def test_unsupported_and_broken_notebooks_leave_python_flows_available(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "broken.ipynb").write_text("{")
            (project / "foreign.ipynb").write_text(json.dumps({
                "nbformat": 4, "metadata": {"kernelspec": {"language": "julia"}},
                "cells": [{"cell_type": "code", "source": "from agents import Agent\na = Agent()"}],
            }))
            (project / "ok.py").write_text("from agents import Agent\na = Agent(name='Python')")
            flow, = discover(project)
            self.assertEqual(flow["label"], "ok.py")
