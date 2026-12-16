import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.session import AgentSession
from workspace.backends.base import CommandResult
from workspace import Workspace
from workspace.backends.local import LocalBackend


class LocalBackendTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.enterContext(Workspace(LocalBackend(self.root)))

    def test_round_trip_and_glob(self):
        self.workspace.write_text("src/add.py", "пример")
        self.workspace.write_text("src/sub.py", "diff")
        self.assertEqual(self.workspace.read_text(str(self.root / "src/add.py")), "пример")
        self.assertEqual(self.workspace.glob("**/*.py"), [str(Path("src/add.py")), str(Path("src/sub.py"))])

    def test_direct_writes_also_enforce_policy(self):
        with self.assertRaises(PermissionError):
            self.workspace.write_text("tests/unit.py", "bad")
        self.assertFalse((self.root / "tests").exists())
        with self.assertRaises(ValueError):
            self.workspace.write_text("../outside", "bad")
        with self.assertRaises(ValueError):
            self.workspace.read_text("../outside")
        with self.assertRaises(ValueError):
            self.workspace.glob("../*")

    def test_close_on_error_keeps_changes_for_publication(self):
        with self.assertRaisesRegex(RuntimeError, "session failed"):
            with Workspace(LocalBackend(self.root)) as workspace:
                workspace.write_text("calc.py", "fixed")
                raise RuntimeError("session failed")
        self.assertEqual((self.root / "calc.py").read_text(), "fixed")
        with self.assertRaisesRegex(RuntimeError, "closed"):
            workspace.read_text("calc.py")
        with self.assertRaisesRegex(RuntimeError, "closed"):
            workspace.run("pwd")


class SessionWorkspaceTests(unittest.TestCase):
    def test_workspace_checks_resolved_path_before_sending_bytes(self):
        backend = Mock(spec_set=LocalBackend)
        backend.resolve_write_path.return_value = "tests/locked.py"
        with Workspace(backend) as workspace:
            with self.assertRaisesRegex(PermissionError, "tests/locked.py"):
                workspace.write_text("alias", "bad")
            backend.write_bytes.assert_not_called()
            backend.resolve_write_path.return_value = "src/calc.py"
            workspace.write_text("/project/src/calc.py", "пример")
            backend.write_bytes.assert_called_once_with("src/calc.py", "пример".encode("utf-8"))
        workspace.close()
        backend.close.assert_called_once()

    def test_missing_filesystem_never_falls_back_to_shell(self):
        backend = NS(working_dir="/project", run=Mock(), close=Mock())
        with Workspace(backend) as workspace:
            with self.assertRaisesRegex(RuntimeError, "file operations"):
                workspace.write_text("calc.py", "new")
            backend.run.assert_not_called()

    def test_files_only_backend_rejects_shell(self):
        backend = NS(working_dir="/project", close=Mock(), resolve_write_path=Mock(),
                     read_bytes=Mock(return_value=b"old"), write_bytes=Mock(), glob=Mock())
        with Workspace(backend) as workspace:
            self.assertEqual(workspace.read_text("calc.py"), "old")
            with self.assertRaisesRegex(RuntimeError, "commands"):
                workspace.run("pwd")

    def test_only_successful_checks_after_edits_are_replayable(self):
        for last, args, expected in [
            ("bash", {"command": "git diff"}, "npm test"),
            ("run_tests", {"command": "npm test"}, None),
            ("write_file", {"path": "app.js", "content": "new"}, None),
        ]:
            with self.subTest(last=last):
                backend = Mock(spec_set=LocalBackend)
                backend.working_dir = "/project"
                backend.resolve_write_path.side_effect = lambda path: path
                backend.run.side_effect = [CommandResult(0, "OK", ""), CommandResult(1, "", "failed")]
                calls = [
                    NS(id="1", function=NS(name="run_tests", arguments='{"command":"npm test"}')),
                    NS(id="2", function=NS(name=last, arguments=json.dumps(args))),
                ]
                client = Mock()
                client.chat.completions.create.side_effect = [
                    NS(choices=[NS(message=NS(content=None, tool_calls=calls))]),
                    NS(choices=[NS(message=NS(content="done", tool_calls=[]))]),
                ]
                with Workspace(backend) as workspace:
                    session = AgentSession(client, "test", workspace)
                    session.submit("fix")
                    self.assertEqual(session.test_command, expected)

    def test_every_tool_uses_injected_workspace(self):
        backend = Mock(spec_set=LocalBackend)
        backend.working_dir = "/virtual/project"
        backend.resolve_write_path.side_effect = lambda path: path
        backend.read_bytes.return_value = b"old\nold\n"
        backend.glob.return_value = ["calc.py"]
        backend.run.return_value = CommandResult(1, "", "test failed")
        workspace = self.enterContext(Workspace(backend, protected_paths=("tests",)))
        tools = [
            ("glob", {"pattern": "*.py"}),
            ("read_file", {"path": "calc.py", "limit": 1}),
            ("edit_file", {"path": "calc.py", "old_text": "old", "new_text": "new"}),
            ("write_file", {"path": "extra.py", "content": "ok"}),
            ("bash", {"command": "run-tests"}),
        ]
        calls = [NS(id=name, function=NS(name=name, arguments=json.dumps(args))) for name, args in tools]
        client = Mock()
        client.chat.completions.create.side_effect = [
            NS(choices=[NS(message=NS(content=None, tool_calls=calls))]),
            NS(choices=[NS(message=NS(content="done", tool_calls=[]))]),
        ]
        session = AgentSession(client, "test", workspace)
        self.assertEqual(session.submit("fix"), "done")
        backend.glob.assert_called_once_with("*.py")
        self.assertEqual(backend.read_bytes.call_args_list, [call("calc.py"), call("calc.py")])
        self.assertEqual(backend.resolve_write_path.call_args_list, [
            call("calc.py"), call("calc.py"), call("extra.py"), call("extra.py"),
        ])
        self.assertEqual(backend.write_bytes.call_args_list, [
            call("calc.py", b"new\nold\n"), call("extra.py", b"ok"),
        ])
        backend.run.assert_called_once_with("run-tests")
        outputs = [m["content"] for m in session.messages if m["role"] == "tool"]
        self.assertIn("more lines", outputs[1])
        self.assertEqual(outputs[-1], "Код завершения: 1\ntest failed")
