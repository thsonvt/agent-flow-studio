import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.source import discover


ROUTER = '''
from agents import Agent, InputGuardrail, Runner

def lookup(): ...

def faq_tool():
    faq = Agent(name="FAQ", tools=[lookup])
    return faq.as_tool(tool_name="ask_faq", tool_description="Search FAQs")

def tool_only():
    return Agent(name="Support", tools=[faq_tool()])

def triage(input_guardrails=None):
    orders = Agent(name="Orders")
    complaints = Agent(name="Complaints")
    options = {}
    if input_guardrails is not None:
        if not isinstance(input_guardrails, list):
            input_guardrails = [input_guardrails]
        options["input_guardrails"] = input_guardrails
    return Agent(name="Support", tools=[faq_tool()], handoffs=[orders, complaints], **options)

def evaluator():
    return Agent(name="Safety")

async def screen(ctx, agent, data):
    return await Runner.run(evaluator(), data)

def guarded():
    checks = [InputGuardrail(guardrail_function=screen, run_in_parallel=False)]
    return triage(input_guardrails=checks)
'''

RUNNER = '''
import argparse
import importlib

def load_router(use_solution):
    module_name = ".router_solution" if use_solution else ".router"
    return importlib.import_module(module_name, package=__package__)

def build_agent_for_variant(variant, routers_module):
    if variant.upper() == "TRIAGE":
        return routers_module.triage()
    if variant.upper() == "AGENT_AS_TOOL":
        return routers_module.tool_only()
    if variant.upper() in ("GUARDRAIL"):
        return routers_module.guarded()
    raise ValueError(variant)

def run_suite(variant, routers_module):
    agent = build_agent_for_variant(variant, routers_module)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["TRIAGE", "GUARDRAIL", "AGENT_AS_TOOL"])
    parser.add_argument("--solution", action="store_true")
    args = parser.parse_args()
    routers_module = load_router(use_solution=args.solution)
    run_suite(args.variant, routers_module=routers_module)
'''


class RunVariantTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name)
        self.router = self.project / "router.py"
        self.router.write_text(ROUTER)
        (self.project / "run.py").write_text(RUNNER)

    def test_variant_reachability_and_wrapper_configuration(self):
        flow, = discover(self.project, directory=self.router)
        nodes = {node["id"]: node for node in flow["nodes"]}
        variants = {v["name"]: v for v in flow["variants"]}
        self.assertEqual(set(variants), {"TRIAGE", "AGENT_AS_TOOL", "GUARDRAIL"})

        def connections(variant):
            self.assertTrue(all(edge["label"] for edge in variant["edges"]))
            reachable = {variant["root"]}
            for edge in variant["edges"]:
                reachable.update((edge["from"], edge["to"]))
            self.assertEqual(set(variant["nodes"]), reachable)
            return {(nodes[e["from"]]["name"], e["kind"], nodes[e["to"]]["name"])
                    for e in variant["edges"]}

        tool, triage, guarded = (variants[name] for name in ("AGENT_AS_TOOL", "TRIAGE", "GUARDRAIL"))
        self.assertNotEqual(tool["root"], triage["root"])
        self.assertEqual(triage["root"], guarded["root"])
        for variant in variants.values():
            self.assertEqual(nodes[variant["root"]]["name"], "Support")
            self.assertEqual(sum(nodes[i]["name"] == "Support" for i in variant["nodes"]), 1)

        self.assertEqual(nodes[tool["root"]]["builder"], "tool_only")
        self.assertEqual(nodes[triage["root"]]["builder"], "triage")
        faq = {("Support", "agent_as_tool", "FAQ"), ("FAQ", "tool", "lookup")}
        handoffs = {("Support", "handoff", "Orders"), ("Support", "handoff", "Complaints")}
        safety = {("Support", "input_guardrail", "screen"), ("screen", "evaluates", "Safety")}
        self.assertEqual(connections(tool), faq)
        self.assertEqual(connections(triage), faq | handoffs)
        self.assertEqual(connections(guarded), faq | handoffs | safety)
        guard, = (nodes[i] for i in guarded["nodes"] if nodes[i]["kind"] == "guardrail")
        self.assertTrue(guard["blocking"])
        self.assertTrue(any(n["name"] == "**options" for n in flow["nodes"]))

    def test_unrelated_agent_file_does_not_inherit_variants_from_sibling_runner(self):
        (self.project / "unrelated.py").write_text(ROUTER)
        workflows = {flow["label"]: flow for flow in discover(self.project)}
        self.assertTrue(workflows["router.py"]["variants"])
        self.assertFalse(workflows["unrelated.py"].get("variants"))
        self.assertEqual(sum(n["name"] == "Support" for n in workflows["unrelated.py"]["nodes"]), 2)

    def test_conditional_guardrail_is_not_presented_as_an_unconditional_registration(self):
        source = ROUTER.replace('if input_guardrails is not None:',
                                'if input_guardrails is not None and feature_enabled():')
        self.router.write_text(source)
        flow, = discover(self.project, directory=self.router)
        guarded = next((v for v in flow.get("variants", []) if v["name"] == "GUARDRAIL"), None)
        if guarded is not None:
            nodes = {n["id"]: n for n in flow["nodes"]}
            self.assertFalse(any(e["kind"] == "input_guardrail" and nodes[e["to"]]["name"] == "screen"
                                 for e in guarded["edges"]))
            self.assertIn("reference", {nodes[i]["kind"] for i in guarded["nodes"]})
