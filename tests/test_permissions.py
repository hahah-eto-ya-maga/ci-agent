import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.hooks.permissions import permission_hook
from core.paths import is_protected, parse_protected_paths
from core.session import AgentSession
from workspace import Workspace
from workspace.backends.local import LocalBackend


class PermissionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.enterContext(Workspace(LocalBackend(self.root)))
        self.rules = self.workspace.protected_paths

    def test_defaults(self):
        for path in [".github/workflows/ci.yml", ".git/config", ".env", "src/.env.local",
                     "tests/unit/test.py", "pkg/tests/conftest.py", "test_calc.py", "lib/add_test.py",
                     ".gitignore", ".dockerignore", ".gitattributes", ".gitmodules", "ci.log"]:
            with self.subTest(path=path):
                self.assertTrue(is_protected(path, self.rules))
                for tool in ("edit_file", "write_file"):
                    self.assertIsNotNone(permission_hook(self.workspace, tool, {"path": path}))
                self.assertIsNone(permission_hook(self.workspace, "read_file", {"path": path}))
        for path in ["src/testable.py", "tests_extra/code.py", "src/main.py", "env.py"]:
            self.assertFalse(is_protected(path, self.rules))

    def test_root_relative_and_empty_rules(self):
        rules = parse_protected_paths("app/config/, secrets/*.key")
        self.assertTrue(is_protected("app/config/settings.py", rules))
        self.assertTrue(is_protected("secrets/test.key", rules))
        self.assertFalse(is_protected("other/app/config/settings.py", rules))
        self.assertEqual(parse_protected_paths(" , "), self.rules)
        for path in ["../secret", "/etc", "./"]:
            with self.assertRaises(ValueError):
                parse_protected_paths(path)

    def test_links_and_traversal(self):
        target = self.root / ".env"
        target.touch()
        alias = self.root / "source.py"
        alias.hardlink_to(target)
        for path in [alias, self.root / "src/../.env", self.root.parent / "outside"]:
            self.assertIsNotNone(permission_hook(self.workspace, "edit_file", {"path": str(path)}))

    def test_agent_sees_denial_and_can_fix_source_instead(self):
        client = Mock()
        protected = self.root / "config.py"
        protected.write_text("original")
        calls = [
            NS(id=name, function=NS(name="write_file", arguments=json.dumps({"path": name, "content": "new"})))
            for name in ("config.py", "source.py")
        ]
        client.chat.completions.create.side_effect = [
            NS(choices=[NS(message=NS(content=None, tool_calls=calls))]),
            NS(choices=[NS(message=NS(content="done", tool_calls=[]))]),
        ]
        events = []
        workspace = self.enterContext(Workspace(LocalBackend(self.root), protected_paths=parse_protected_paths("config.py")))
        session = AgentSession(client, "test", workspace,
                               emit=lambda kind, **data: events.append(kind))
        session.submit("fix")
        self.assertEqual(protected.read_text(), "original")
        self.assertEqual((self.root / "source.py").read_text(), "new")
        self.assertEqual(events.count("tool_blocked"), 1)
        self.assertEqual(events.count("tool_started"), 1)
        messages = client.chat.completions.create.call_args.kwargs["messages"]
        self.assertIn("config.py", messages[0]["content"])
        self.assertIn("Protected path: config.py", session.messages[2]["content"])
