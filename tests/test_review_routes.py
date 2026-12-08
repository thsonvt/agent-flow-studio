import json
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.review_routes import collect_routes


class RouteReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.flow = self.root / "flow.py"

    def test_registration_location_can_move_without_changing_route_identity(self):
        code = """from agents import Agent
orders = Agent(name='Orders')
claims = Agent(name='Complaints')
orders.handoffs = [claims]
"""
        self.flow.write_text(code)
        before, warnings = collect_routes(self.root)
        self.assertEqual(warnings, [])
        self.flow.write_text("# moved\n" + code)
        after, _ = collect_routes(self.root)
        self.assertEqual(before.keys(), after.keys())
        route, = after.values()
        self.assertEqual(route["source"], {"path": "flow.py", "line": 5})
        self.assertEqual(route["from"], "Orders")
        self.assertEqual(route["to"], "Complaints")
        self.assertTrue(route["traceMatchable"])

    def test_ambiguous_and_runtime_registrations_are_reported(self):
        self.flow.write_text("""from agents import Agent
first = Agent(name='Duplicate')
second = Agent(name='Duplicate')
root = Agent(name='Root', tools=pick_tools(), handoffs=[first])
""")
        routes, warnings = collect_routes(self.root)
        self.assertEqual(routes, {})
        self.assertIn("ambiguous", " ".join(warnings))
        self.assertIn("pick_tools()", " ".join(warnings))

    def test_alias_collision_disallows_runtime_attribution(self):
        self.flow.write_text("""from agents import Agent
def lookup(): pass
helper = Agent(name='Helper')
root = Agent(name='Root', tools=[lookup, helper.as_tool(tool_name='lookup')])
""")
        routes, _ = collect_routes(self.root)
        direct, = (r for r in routes.values() if r["kind"] == "tool")
        self.assertFalse(direct["traceMatchable"])
        delegated, = (r for r in routes.values() if r["kind"] == "agent_as_tool")
        self.assertEqual(delegated["toolName"], "lookup")

    def test_invalid_sources_abort_review_instead_of_faking_removals(self):
        self.flow.write_text("class\n")
        with self.assertRaisesRegex(ValueError, "Could not analyze flow.py"):
            collect_routes(self.root)
        notebook = self.root / "demo.ipynb"
        notebook.write_text(json.dumps({"cells": [{"cell_type": "code", "source": "class"}]}))
        with self.assertRaisesRegex(ValueError, "demo.ipynb: Cell 1"):
            collect_routes(notebook)

    def test_function_tool_override_cannot_borrow_another_tools_run(self):
        self.flow.write_text("""from agents import Agent, function_tool
@function_tool(name_override='lookup')
def other(): pass
@function_tool
def lookup(): pass
root = Agent(name='Root', tools=[lookup, other])
""")
        routes, warnings = collect_routes(self.root)
        self.assertFalse(warnings)
        self.assertEqual(len(routes), 2)
        self.assertTrue(all(not route["traceMatchable"] for route in routes.values()))

    def test_deep_agent_and_openai_tool_routes_keep_separate_identities(self):
        self.flow.write_text("""from agents import Agent
from deepagents import create_deep_agent
def lookup(): pass
primary = Agent(name="Research", tools=[lookup])
harness = create_deep_agent(name="Research", tools=[lookup])
""")
        routes, warnings = collect_routes(self.root)
        self.assertFalse(warnings)
        self.assertEqual({row["workflowId"]: row["traceMatchable"] for row in routes.values()},
                         {"source:flow.py": True, "deepagents:flow.py": False})

    def test_support_variants_and_notebook_sources(self):
        sample = Path(__file__).resolve().parents[1] / "examples" / "support"
        routes, _ = collect_routes(sample)
        triage = [r for r in routes.values() if r["variant"] == "TRIAGE"]
        self.assertTrue(any(r["from"] == "CentralSupport" and r["to"] == "OrdersAgent" for r in triage))
        self.assertFalse(any(r["kind"] == "input_guardrail" for r in triage))
        self.assertTrue(any(r["variant"] == "GUARDRAIL" and r["kind"] == "input_guardrail" for r in routes.values()))
        notebook = self.root / "demo.ipynb"
        notebook.write_text(json.dumps({"cells": [{"cell_type": "code", "source":
            "from agents import Agent\ndef lookup(): pass\na = Agent(name='Orders', tools=[lookup])"}]}))
        routes, _ = collect_routes(notebook)
        route, = routes.values()
        self.assertEqual(route["source"], {"path": "demo.ipynb", "cell": 1, "line": 3})
