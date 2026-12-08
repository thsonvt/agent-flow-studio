import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.harness_actions import action_facts
from agent_flow_studio.source import Project


class HarnessActionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "application.py"
        self.source.write_text('''from deepagents import create_deep_agent
from langchain.tools import tool
import sqlite3
@tool("file_request")
def file_item():
    with sqlite3.connect("work.sqlite") as db:
        db.execute("INSERT INTO outbox VALUES (?)", ("item",))
    return {"status": "simulated_send"}
@tool
def lookup(): pass
@tool
def disconnected(): pass
ALLOW = {"writer": {"file_request", "lookup"}, "reader": {"lookup", "disconnected"}}
class Provider:
    def __init__(self):
        self.allowed = {role: set(names) for role, names in ALLOW.items()}
    def actions(self, role):
        catalog = {"file_request": file_item, "lookup": lookup}
        return [v for k, v in catalog.items() if k in self.allowed[role]]
def assemble(provider, role):
    return create_deep_agent(tools=provider.actions(role))
def application(role):
    return assemble(Provider(), role)
''')

    def facts(self):
        project = Project(self.root)
        module = project.load(self.source)
        factory = next(call for call in module.calls
                       if getattr(call.func, "id", "") == "create_deep_agent")
        return action_facts(project, module, factory)

    def test_role_filter_reaches_only_registered_tools_and_scoped_sqlite_write(self):
        facts = {f["action"]: f for f in self.facts() if f.get("action") and f["layer"] == "actions"}
        self.assertEqual(set(facts), {"lookup", "file_request"})
        self.assertEqual(set(facts["lookup"]["roles"]), {"writer", "reader"})
        fact = facts["file_request"]
        self.assertEqual(fact["roles"], ["writer"])
        self.assertIn("outbox", fact["detail"])
        self.assertIn("simulated", fact["detail"])
        self.assertTrue(all(s["path"] == "application.py" and s["line"] > 0 for s in fact["sources"]))

    def test_ignores_disconnected_policy_or_extra_filter(self):
        for condition in ("user_may(k, role)", "k in self.allowed[role] and feature_flag(k)"):
            with self.subTest(condition=condition):
                original = self.source.read_text()
                self.source.write_text(original.replace("if k in self.allowed[role]", "if " + condition))
                self.assertFalse(any(f.get("roles") for f in self.facts()))
                self.source.write_text(original)

    def test_direct_tools_do_not_gain_roles_or_effect_from_lookalike_client(self):
        original = self.source.read_text().replace("tools=provider.actions(role)", "tools=[file_item]")
        original = original.replace('sqlite3.connect("work.sqlite")', "other.connect()")
        self.source.write_text(original)
        fact, = self.facts()
        self.assertEqual(fact["action"], "file_request")
        self.assertNotIn("roles", fact)
        self.assertNotIn("outbox", fact["detail"])

    def test_fixed_role_uses_its_own_memberships(self):
        self.source.write_text(self.source.read_text().replace('tools=provider.actions(role)',
                                                                'tools=provider.actions("reader")'))
        fact, = self.facts()
        self.assertEqual((fact["action"], fact["roles"]), ("lookup", ["reader"]))

    def test_registered_binder_must_preserve_tool_identity(self):
        (self.root / "catalog.py").write_text('''def wrap_all(definitions):
    def wrap(item):
        def invoke(*args, **kwargs):
            return item.func(*args, **kwargs)
        return item.model_copy(update={"func": invoke})
    return [wrap(item) for item in definitions]
''')
        original = self.source.read_text().replace("from deepagents import", "from catalog import wrap_all\nfrom deepagents import")
        registry = '''members = wrap_all((lookup, file_item))
        catalog = {member.name: member for member in members}'''
        self.source.write_text(original.replace('catalog = {"file_request": file_item, "lookup": lookup}', registry))
        self.assertEqual({f["action"] for f in self.facts()}, {"lookup", "file_request"})
        path = self.root / "catalog.py"
        path.write_text(path.read_text().replace('{"func": invoke}', '{"func": invoke, "name": "changed"}'))
        self.assertFalse(any(f.get("action") for f in self.facts()))

    def test_mutated_role_policy_downgrades_actions_to_runtime(self):
        baseline = self.source.read_text()
        anchor = "self.allowed = {role: set(names) for role, names in ALLOW.items()}"
        mutations = [
            "self.allowed['writer'].discard('file_request')",
            "self.allowed['writer'] = {'lookup'}",
            "if flag():\n            self.allowed = {}",
            "del self.allowed['writer']",
            "self.allowed['writer'] -= {'file_request'}",
        ]
        for statement in mutations:
            with self.subTest(statement=statement):
                self.source.write_text(baseline.replace(anchor, anchor + "\n        " + statement))
                facts = self.facts()
                self.assertEqual({f["evidence"] for f in facts}, {"runtime"})
                self.assertFalse(any(f.get("roles") for f in facts))
        self.source.write_text(baseline.replace("class Provider:", "ALLOW['writer'].clear()\nclass Provider:"))
        self.assertEqual({f["evidence"] for f in self.facts()}, {"runtime"})
