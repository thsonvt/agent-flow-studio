import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.harness_config import configuration_facts
from agent_flow_studio.source import Project


class ConfigurationFactsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def scan(self, code):
        path = self.root / 'agent.py'
        path.write_text('from deepagents import create_deep_agent\n' + code)
        project = Project(self.root)
        module = project.load(path)
        return configuration_facts(project, module, next(c for c in module.calls if getattr(c.func, "id", "") == "create_deep_agent"))

    def test_removing_the_registration_leaves_only_documented_review(self):
        (self.root / 'handbook.md').write_text('# Handbook\nAn employee must review external communication.')
        (self.root / 'config.py').write_text('def guidance():\n    return {"memory": ["/handbook.md"]}')
        for guarded in [True, False]:
            settings = ', interrupt_on={"send": {"allowed_decisions": ["approve", "reject"]}}' if guarded else ''
            facts = self.scan('from config import guidance\nagent = create_deep_agent(**guidance()' + settings + ')')
            gates = [f for f in facts if f.get('action') == 'send' and f['evidence'] == 'code']
            self.assertEqual(bool(gates), guarded)
            written = [f for f in facts if f['evidence'] == 'instruction' and 'employee must review' in f['detail']]
            self.assertTrue(written)
            self.assertIn({'path': 'handbook.md', 'line': 2}, written[0]['sources'])

    def test_fenced_examples_and_quotes_do_not_become_written_policy(self):
        (self.root / 'handbook.md').write_text(
            '# Handbook\n```sh\n- approve the fenced example\n```\n'
            '> approve the quoted example\n    approve the indented example\n'
            '- Review the draft before recording it.\n')
        facts = self.scan('create_deep_agent(memory=["handbook.md"])')
        details = [f['detail'] for f in facts if f['evidence'] == 'instruction']
        self.assertTrue(any('Review the draft' in detail for detail in details))
        self.assertFalse(any('example' in detail for detail in details))

    def test_reads_only_referenced_skill_directories_and_safe_handbooks(self):
        (self.root / 'procedures' / 'plan').mkdir(parents=True)
        (self.root / 'procedures' / 'plan' / 'SKILL.md').write_text('# Prepare a plan\n')
        (self.root / 'private.md').write_text('DO-NOT-EXPOSE')
        (self.root / 'alias.md').symlink_to(self.root / 'private.md')
        (self.root / 'unused').mkdir()
        (self.root / 'unused' / 'SKILL.md').write_text('# DO-NOT-EXPOSE')
        facts = self.scan('create_deep_agent(memory=["/alias.md", "../private.md"], skills=["/procedures"])')
        self.assertNotIn('DO-NOT-EXPOSE', repr(facts))
        self.assertTrue(any(s['path'] == 'procedures/plan/SKILL.md' for f in facts for s in f['sources']))

    def test_unknown_and_disabled_guards(self):
        facts = self.scan('create_deep_agent(interrupt_on={"a": choose(), "b": False, "c": True})')
        self.assertEqual([f['action'] for f in facts if f.get('action') and f['evidence'] == 'code'], ['c'])
        self.assertTrue(any(f.get('action') == 'a' and f['evidence'] == 'runtime' for f in facts))
        facts = self.scan('create_deep_agent(interrupt_on={"send": True, "send": False, action_name: {"allowed_decisions":["approve"]}})')
        self.assertFalse(any(f.get('action') and f['evidence'] == 'code' for f in facts))

    def test_approval_choices_are_independent_of_the_description(self):
        facts = self.scan("""def describe(*args): return 'Review the proposed action'
decisions = ["approve", "reject"]
create_deep_agent(interrupt_on={
    "record": {"description": describe, "allowed_decisions": decisions},
    "dynamic": {"description": describe, "allowed_decisions": get_decisions()},
    "overridden": {"allowed_decisions": decisions, **get_options()},
})
""")
        by_action = {f['action']: f for f in facts if 'action' in f}
        self.assertEqual(by_action['record']['evidence'], 'code')
        self.assertRegex(by_action['record']['detail'], r'\bapprove\b.*\breject\b')
        self.assertEqual(by_action['dynamic']['evidence'], 'runtime')
        self.assertEqual(by_action['overridden']['evidence'], 'runtime')

    def test_file_permission_rules_keep_declaration_order(self):
        facts = self.scan("""from deepagents.middleware.filesystem import FilesystemPermission
create_deep_agent(permissions=[
    FilesystemPermission(operations=["write"], paths=["/work/**"], mode="allow"),
    FilesystemPermission(operations=["write"], paths=["/work/**"], mode="deny"),
])
""")
        rules = [f['detail'] for f in facts if '/work/**' in f['detail']]
        self.assertEqual(len(rules), 2)
        self.assertIn("allows write", rules[0])
        self.assertIn("denies write", rules[1])
        self.assertTrue(all("first matching" in rule for rule in rules))

    def test_middleware_and_write_permissions(self):
        facts = self.scan("""from langchain.agents.middleware import ModelCallLimitMiddleware
from deepagents.middleware.filesystem import FilesystemPermission
def default_limits():
    return [ModelCallLimitMiddleware(run_limit=10)]
middleware = default_limits()
middleware.extend([])
permissions = [FilesystemPermission(operations=['write'], paths=['/policy/**'], mode='deny')]
create_deep_agent(middleware=middleware, permissions=permissions)
""")
        self.assertTrue(any('10' in f['detail'] and f['evidence'] == 'code' for f in facts))
        self.assertTrue(any('/policy/**' in f['detail'] and f['evidence'] == 'code' for f in facts))
