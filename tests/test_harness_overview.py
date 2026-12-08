import json
import re
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.server import render_page
from agent_flow_studio.source import discover


class HarnessOverviewTests(unittest.TestCase):
    def test_removed_gate_changes_export_but_preserves_written_guidance_and_dynamic_delegation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "guide.md").write_text("# Company handbook\n- An employee must review the proposal.")
            main = root / "app.py"
            template = """from deepagents import create_deep_agent
raise RuntimeError("Inspection must never execute the project")
def file_proposal(): pass
parent = create_deep_agent(memory=['/guide.md'], tools=[file_proposal],
                           subagents=load_specialists() GATE)
"""
            for gate in (', interrupt_on={"file_proposal": True}', ""):
                with self.subTest(gate=gate):
                    main.write_text(template.replace("GATE", gate))
                    html = render_page(root)
                    self.assertNotIn("/*__HARNESS_OVERVIEW_SCRIPT__*/", html)
                    data = json.loads(re.search(r'<script type="application/json" id="agent-data">(.*?)</script>', html, re.S)[1])
                    flow, = data["workflows"]
                    facts = flow["harness"][flow["root"]]
                    self.assertEqual(bool(gate), any(f["layer"] == "boundaries" and f.get("action") == "file_proposal"
                                                    and f["evidence"] == "code" for f in facts))
                    self.assertTrue(any(f["layer"] == "boundaries" and f["evidence"] == "instruction"
                                        and {"path": "guide.md", "line": 2} in f["sources"] for f in facts))
                    self.assertTrue(any(f["evidence"] == "runtime" and "load_specialists" in f["detail"] for f in facts))

    def test_openai_overview_follows_variant_and_keeps_dynamic_instructions_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agent.py").write_text("from agents import Agent\na = Agent(name='A', instructions=choose())\n")
            flow, = discover(root)
            fact, = flow["harness"][flow["root"]]
            self.assertEqual(fact["evidence"], "runtime")
            review_flow, = discover(root, review=True)
            self.assertNotIn("harness", review_flow)

        support = Path(__file__).resolve().parents[1] / "examples" / "support"
        router = next(f for f in discover(support) if f["label"] == "router.py")
        for variant in router["variants"]:
            agents = {n["id"] for n in router["nodes"] if n["kind"] == "agent" and n["id"] in variant["nodes"]}
            self.assertEqual(agents, set(variant["harness"]))
