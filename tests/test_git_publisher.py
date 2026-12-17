import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.paths import parse_protected_paths
from github.client import GitHubClient, GitHubError
from workspace.backends.base import CommandResult
from workspace.backends.local import LocalBackend
from workspace.publisher import PublicationError, publish_fix, run_checks


class PublisherTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True,
                                       stderr=subprocess.PIPE).strip()

    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "--template=")
        self.code = self.repo / "calc.py"
        self.code.write_text("answer = 0\n")
        (self.repo / "test_calc.py").write_text(
            "import calc\nassert calc.answer == 42\n"
        )
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.code.write_text("answer = 42\n")
        (self.repo / "ci.log").write_text("private")
        self.github = GitHubClient()
        self.addCleanup(self.github.close)
        self.check_head = Mock()
        self.emit = Mock()
        original = subprocess.run

        def local(command, **kwargs):
            return original([self.repo.as_uri() if arg == "https://github.com/test/repo.git"
                             else arg for arg in command], **kwargs)

        self.enterContext(patch("subprocess.run", local))

        # На хосте нет Landlock. Выполняем только фиксированный тест из этой фикстуры.
        def run(backend, command):
            self.assertEqual(command, "python test_calc.py")
            directory = Path(backend.working_dir)
            self.assertFalse((directory / "ci.log").exists())
            result = original([sys.executable, "test_calc.py"], cwd=directory, capture_output=True, text=True)
            return CommandResult(result.returncode, result.stdout, result.stderr)

        self.enterContext(patch.object(LocalBackend, "run", run))

    def publish(self, protected="", command="python test_calc.py"):
        task = dict(repository="test/repo", branch="main", commit_sha=self.base,
                    run_id=123, run_attempt=1)
        return publish_fix(self.github, task, self.repo, parse_protected_paths(protected),
                           self.check_head, self.emit, test_command=command)

    def test_push_only_checked_snapshot(self):
        self.publish()
        branch = "ci-agent/main-fix-123-1"
        self.assertEqual(self.git("rev-parse", branch + "^"), self.base)
        self.assertEqual(self.git("diff", "--name-only", self.base, branch), "calc.py")
        self.assertEqual(self.git("show", branch + ":calc.py"), "answer = 42")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.emit.assert_any_call("checks_started", command="python test_calc.py")
        self.emit.assert_any_call("checks_passed")
        self.check_head.assert_called_once()

    def test_no_update_of_existing_branch(self):
        self.git("branch", "ci-agent/main-fix-123-1")
        with self.assertRaises(GitHubError):
            self.publish()
        self.assertEqual(self.git("rev-parse", "ci-agent/main-fix-123-1"), self.base)

    def test_failing_checks_block_push(self):
        self.code.write_text("answer = 41\n")
        with self.assertRaises(PublicationError):
            self.publish()
        self.assertFalse(self.git("branch", "--list", "ci-agent/*"))

    def test_missing_check_blocks_push(self):
        with self.assertRaisesRegex(PublicationError, "run_tests"):
            self.publish(command=None)
        self.assertFalse(self.git("branch", "--list", "ci-agent/*"))

    def test_empty_suite_is_not_success(self):
        with patch.object(LocalBackend, "run", return_value=CommandResult(0, "", "Ran 0 tests in 0s")):
            with self.assertRaisesRegex(PublicationError, "Тесты не найдены"):
                run_checks(self.repo, "python -m unittest")

    def test_timeout_blocks_push(self):
        with patch.object(LocalBackend, "run", side_effect=TimeoutError):
            with self.assertRaisesRegex(PublicationError, "120"):
                self.publish()
        self.assertFalse(self.git("branch", "--list", "ci-agent/*"))

    def test_no_tracked_changes(self):
        self.git("restore", "calc.py")
        with self.assertRaises(PublicationError):
            self.publish()
        self.emit.assert_not_called()

    def test_modified_tests_block_push(self):
        (self.repo / "test_calc.py").write_text("")
        with self.assertRaisesRegex(PublicationError, "test_calc.py"):
            self.publish()
        self.emit.assert_not_called()

    def test_custom_rule_blocks_publication_before_checks(self):
        with self.assertRaisesRegex(PublicationError, "calc.py"):
            self.publish("calc.py")
        self.emit.assert_not_called()

    def test_stale_branch_blocks_push(self):
        self.check_head.side_effect = RuntimeError("stale")
        with self.assertRaisesRegex(RuntimeError, "stale"):
            self.publish()
        self.assertFalse(self.git("branch", "--list", "ci-agent/*"))
