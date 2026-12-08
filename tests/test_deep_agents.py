import json
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.source import discover


class DeepAgentsDiscoveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name)

    def test_parent_delegates_to_specialist_from_a_helper(self):
        (self.project / "specialists.py").write_text('''
raise RuntimeError("Scanning must not execute helpers")
def specialist(model, lookup):
    return {
        "name": "proposal-reviewer",
        "description": "Check customer facts.",
        "system_prompt": "Review the proposal.",
        "tools": [lookup],
        "model": model,
    }
''')
        (self.project / "agent.py").write_text('''
from deepagents import create_deep_agent as create
from specialists import specialist
raise RuntimeError("Scanning must not execute agent code")
def customer_brief(): ...
def build_harness(model):
    subagents = [specialist(model, customer_brief)]
    return create(model=model, tools=[customer_brief], subagents=subagents)
''')
        flow, = discover(self.project)
        self.assertEqual(flow["id"], "deepagents:agent.py")
        self.assertEqual(flow["framework"], "LangChain Deep Agents")
        nodes = {node["id"]: node for node in flow["nodes"]}
        parent = nodes[flow["root"]]
        self.assertEqual(parent["name"], "build_harness")
        delegates = [edge for edge in flow["edges"] if edge["kind"] == "subagent"]
        delegate, = delegates
        self.assertEqual(delegate["from"], parent["id"])
        reviewer = nodes[delegate["to"]]
        self.assertEqual(reviewer["name"], "proposal-reviewer")
        self.assertEqual(reviewer["kind"], "agent")
        self.assertEqual(reviewer["description"], "Check customer facts.")
        self.assertEqual(reviewer["instructions"], "Review the proposal.")
        self.assertEqual(reviewer["source"]["path"], "specialists.py")
        self.assertEqual(parent["source"]["path"], "agent.py")
        self.assertEqual({node["name"] for node in nodes.values() if node["kind"] == "agent"},
                         {parent["name"], "proposal-reviewer"})
        self.assertFalse(parent["model_editable"])
        self.assertFalse(reviewer["model_editable"])
        tools = {(edge["from"], nodes[edge["to"]]["name"]) for edge in flow["edges"] if edge["kind"] == "tool"}
        self.assertIn((parent["id"], "customer_brief"), tools)
        self.assertIn((reviewer["id"], "customer_brief"), tools)

    def test_mixed_frameworks_and_unrelated_names(self):
        (self.project / "mixed.py").write_text('''
import deepagents as da
from agents import Agent
from unrelated import create_deep_agent
wrong = create_deep_agent(name="Wrong")
legacy = Agent(name="Legacy")
primary = da.create_deep_agent(name="Research", system_prompt="Find evidence.", model="provider:model")
''')
        flows = {flow["id"]: flow for flow in discover(self.project)}
        self.assertEqual(set(flows), {"source:mixed.py", "deepagents:mixed.py"})
        self.assertEqual([node["name"] for node in flows["source:mixed.py"]["nodes"]], ["Legacy"])
        root, = flows["deepagents:mixed.py"]["nodes"]
        self.assertEqual((root["name"], root["instructions"], root["model"]),
                         ("Research", "Find evidence.", "provider:model"))

    def test_dynamic_subagent_collection_remains_a_reference(self):
        (self.project / "agent.py").write_text('''
from deepagents import create_deep_agent
def select_specialists(environment): ...
primary = create_deep_agent(subagents=select_specialists(runtime_environment))
''')
        flow, = discover(self.project)
        self.assertEqual([node["name"] for node in flow["nodes"] if node["kind"] == "agent"], ["primary"])
        refs = {node["id"] for node in flow["nodes"] if node["kind"] == "reference"}
        self.assertTrue(any(edge["from"] == flow["root"] and edge["to"] in refs for edge in flow["edges"]))

    def test_runtime_subagents_do_not_inherit_a_concrete_delegation(self):
        for builder in (
            "def build_harness(subagents):\n    return create_deep_agent(subagents=subagents)",
            "if enabled():\n    subagents = []\nparent = create_deep_agent(subagents=subagents)",
        ):
            with self.subTest(builder=builder):
                (self.project / "agent.py").write_text(
                    'from deepagents import create_deep_agent\nsubagents = [{"name": "Maybe"}]\n' + builder)
                flow, = discover(self.project)
                self.assertEqual(sum(node["kind"] == "agent" for node in flow["nodes"]), 1)
                refs = {node["id"] for node in flow["nodes"] if node["kind"] == "reference"}
                self.assertTrue(any(edge["from"] == flow["root"] and edge["to"] in refs for edge in flow["edges"]))

    def test_notebook_cross_cell_dict_source(self):
        notebook = self.project / "case.ipynb"
        cells = [
            {"cell_type": "code", "source": "from deepagents import create_deep_agent"},
            {"cell_type": "code", "source": 'reviewer = {"name": "Reviewer", "system_prompt": "Check."}'},
            {"cell_type": "code", "source": "parent = create_deep_agent(subagents=[reviewer])"},
        ]
        notebook.write_text(json.dumps({"nbformat": 4, "cells": cells}))
        flow, = discover(notebook)
        nodes = {node["id"]: node for node in flow["nodes"]}
        delegation, = [edge for edge in flow["edges"] if edge["kind"] == "subagent"]
        self.assertEqual(nodes[delegation["to"]]["source"]["cell"], 2)
        self.assertEqual(nodes[delegation["from"]]["source"]["cell"], 3)
