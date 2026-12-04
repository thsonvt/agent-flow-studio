import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.source import discover


class SourceGraphTest(unittest.TestCase):
    def test_cycle_wrapped_handoff_guardrail_and_delegated_tool(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "support.py").write_text('''
from agents import Agent as Worker, Runner, handoff, input_guardrail
raise RuntimeError("The scanner executed the project")
helper = Worker(name="FAQ")
@input_guardrail(run_in_parallel=False)
async def safety(ctx, agent, payload):
    return await Runner.run(helper, payload)
def on_transfer(ctx):
    pass
orders = Worker(name="Orders", tools=[helper.as_tool(tool_name="faq", tool_description="Search FAQs")])
complaints = Worker(name="Complaints", handoffs=[orders], input_guardrails=[safety])
orders.handoffs = [handoff(complaints, on_handoff=on_transfer)]
Runner.run_sync(orders, "help")
''')
            flow, = discover(project)
            nodes = {n["id"]: n for n in flow["nodes"]}
            edges = {(nodes[e["from"]]["name"], e["kind"], nodes[e["to"]]["name"]): e for e in flow["edges"]}
            self.assertEqual(nodes[flow["root"]]["name"], "Orders")
            self.assertEqual(edges["Orders", "handoff", "Complaints"]["on_handoff"], "on_transfer")
            self.assertEqual(edges["Orders", "agent_as_tool", "FAQ"]["description"], "Search FAQs")
            self.assertIn(("Complaints", "handoff", "Orders"), edges)
            self.assertIn(("safety", "evaluates", "FAQ"), edges)
            guard = nodes[edges["Complaints", "input_guardrail", "safety"]["to"]]
            self.assertTrue(guard["blocking"])
            self.assertIn("run_in_parallel=False", guard["registration_source"]["code"])

    def test_cross_module_factory_and_dynamic_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "special.py").write_text('''
from agents import Agent
def specialist():
    return Agent(name="Complaints", handoffs=build_dynamic_routes())
''')
            (project / "team.py").write_text('''
from agents import Agent
from special import specialist as make_specialist
root = Agent(name="Support", handoffs=[make_specialist()])
''')
            flows = {f["label"]: f for f in discover(project)}
            team = flows["team.py"]
            nodes = {n["name"]: n for n in team["nodes"]}
            self.assertEqual(nodes["Complaints"]["source"]["path"], "special.py")
            self.assertEqual(nodes["build_dynamic_routes()"]["kind"], "reference")
            self.assertIn({"from": nodes["Support"]["id"], "to": nodes["Complaints"]["id"],
                           "kind":"handoff", "label":"Hands off to"}, team["edges"])

    def test_reassignment_replaces_constructor_routes(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "team.py").write_text('''
import agents as sdk
one = sdk.Agent(name="One")
two = sdk.Agent(name="Two")
root = sdk.Agent[int](name="Root", handoffs=[one])
root.handoffs = [two]
''')
            flow, = discover(project)
            self.assertEqual(len(flow["edges"]), 1)
            nodes = {n["id"]: n["name"] for n in flow["nodes"]}
            self.assertEqual(nodes[flow["edges"][0]["to"]], "Two")

    def test_input_and_output_guardrail_wrappers(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "team.py").write_text('''
from agents import Agent, InputGuardrail, output_guardrail
def check(ctx, agent, input): ...
@output_guardrail
def redact(ctx, agent, output): ...
root = Agent(name="Root", input_guardrails=[InputGuardrail(guardrail_function=check, run_in_parallel=False)], output_guardrails=[redact])
''')
            flow, = discover(project)
            guards = {n["name"]: n for n in flow["nodes"] if n["kind"] == "guardrail"}
            self.assertTrue(guards["check"]["blocking"])
            self.assertIn("redact", guards)

    def test_rescan_discovers_escalation_and_new_route(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            source = project / "team.py"
            initial = 'from agents import Agent\ncomplaints = Agent(name="Complaint resolution")\n'
            source.write_text(initial)
            self.assertEqual(len(discover(project)[0]["nodes"]), 1)
            source.write_text(initial + 'human = Agent(name="Escalate to Human")\ncomplaints.handoffs.append(human)\n')
            flow, = discover(project)
            names = {n["id"]: n["name"] for n in flow["nodes"]}
            route, = flow["edges"]
            self.assertEqual((names[route["from"]], route["kind"], names[route["to"]]),
                             ("Complaint resolution", "handoff", "Escalate to Human"))
