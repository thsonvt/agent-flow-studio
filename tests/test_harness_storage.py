import json
import tempfile
import unittest
from pathlib import Path

from agent_flow_studio.deep_agents import FACTORIES, imported_name
from agent_flow_studio.harness_storage import storage_facts
from agent_flow_studio.source import Project


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def scan(self, code, **other):
        for filename, source in other.items():
            (self.root / filename).write_text(source)
        path = self.root / "entry.py"
        path.write_text("from deepagents import create_deep_agent\n" + code)
        project = Project(self.root)
        project.scan_root = self.root
        module = project.load(path)
        call, = [c for c in module.calls if imported_name(module, c.func) in FACTORIES]
        return storage_facts(project, module, call)

    def test_guards_follow_forwarded_arguments_across_files(self):
        facts = self.scan("""def build(store):
    return create_deep_agent(checkpointer=store)
""", **{"staging.py": """from entry import build
def choose(mode, store):
    if mode == "final":
        return build(store)
""", "app.py": """from staging import choose
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
PHASE = pick_phase()
def open_agent(saver):
    return choose(PHASE, saver)
def app():
    if PHASE != "final":
        return open_agent(InMemorySaver())
    else:
        with SqliteSaver.from_conn_string("resume.sqlite") as persistent:
            return open_agent(persistent)
"""})
        self.assertEqual([f["title"] for f in facts], ["Task progress in SQLite"])
        self.assertIn("database file", facts[0]["detail"])
        self.assertIn("final", facts[0]["detail"])
        self.assertEqual({s["path"] for s in facts[0]["sources"]}, {"entry.py", "staging.py", "app.py"})

    def test_dynamic_store_does_not_borrow_unrelated_sqlite(self):
        facts = self.scan("""from langgraph.checkpoint.sqlite import SqliteSaver
other = SqliteSaver.from_conn_string("other.db")
def build(store):
    return create_deep_agent(checkpointer=store)
""")
        self.assertEqual([f["evidence"] for f in facts], ["runtime"])
        self.assertNotIn("SQLite", json.dumps(facts))
        self.assertEqual(self.scan('other = "sqlite"\ncreate_deep_agent()'), [])

    def test_sqlite_memory_and_unknown_connection_are_distinct_from_disk(self):
        for expression, wording in [("':memory:'", "in memory"), ("unknown_path()", "runtime"),
                                    ("'sessions.db'", "database file")]:
            with self.subTest(expression=expression):
                fact, = self.scan("from langgraph.checkpoint.sqlite import SqliteSaver as Saver\n"
                                  f"with Saver.from_conn_string({expression}) as store:\n"
                                  "    app = create_deep_agent(checkpointer=store)")
                self.assertIn(wording, fact["detail"])

    def test_workspace_helper_uses_its_connected_argument(self):
        common = """from pathlib import Path
from deepagents.backends import FilesystemBackend
def make_folder(root):
    return Path(root).resolve()
def workspace(task_id):
    return Path("projects") / task_id
def build(folder):
    return create_deep_agent(backend=FilesystemBackend(root_dir=make_folder(folder)))
def unrelated(task_id):
    return make_folder(workspace(task_id))
"""
        fact, = self.scan(common + 'app = build("shared")')
        self.assertNotIn("each task", fact["detail"])
        fact, = self.scan(common + 'def launch(task_id):\n    return build(workspace(task_id))')
        self.assertIn("each task", fact["detail"])
        self.assertGreaterEqual(len(fact["sources"]), 3)

    def test_constant_arguments_cannot_establish_per_task_storage(self):
        common = """from pathlib import Path
from deepagents.backends import FilesystemBackend
def workspace(task_id):
    return Path("/tmp/tasks") / task_id
def wrap(task_id):
    return workspace(task_id)
SHARED = "same"
"""
        for root in ("workspace('shared')", "wrap(SHARED)"):
            with self.subTest(root=root):
                fact, = self.scan(common + f"app = create_deep_agent(backend=FilesystemBackend(root_dir={root}))")
                self.assertNotIn("each task", fact["detail"])
                self.assertNotIn("<task ID>", fact["detail"])

    def test_memory_only_and_disabled_checkpoint(self):
        fact, = self.scan('from langgraph.checkpoint.memory import InMemorySaver\n'
                          'agent = create_deep_agent(checkpointer=InMemorySaver())')
        self.assertIn("in memory", fact["title"])
        self.assertEqual(self.scan("app = create_deep_agent(checkpointer=False)"), [])
