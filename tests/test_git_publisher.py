import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from core.paths import parse_protected_paths
from github.client import GitHubClient, GitHubError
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
            "import unittest, calc\nclass Test(unittest.TestCase):\n"
            "    def test_answer(self): self.assertEqual(calc.answer, 42)\n"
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

    def publish(self, protected=""):
        task = dict(repository="test/repo", branch="main", commit_sha=self.base,
                    run_id=123, run_attempt=1)
        return publish_fix(self.github, task, self.repo, parse_protected_paths(protected),
                           self.check_head, self.emit)

    def test_push_only_checked_snapshot(self):
        self.publish()
        branch = "ci-agent/fix-123-1"
        self.assertEqual(self.git("rev-parse", branch + "^"), self.base)
        self.assertEqual(self.git("diff", "--name-only", self.base, branch), "calc.py")
        self.assertEqual(self.git("show", branch + ":calc.py"), "answer = 42")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.emit.assert_any_call("checks_passed", count=1)
        self.check_head.assert_called_once()

    def test_no_update_of_existing_branch(self):
        self.git("branch", "ci-agent/fix-123-1")
        with self.assertRaises(GitHubError):
            self.publish()
        self.assertEqual(self.git("rev-parse", "ci-agent/fix-123-1"), self.base)

    def test_failing_checks_block_push(self):
        self.code.write_text("answer = 41\n")
        with self.assertRaises(PublicationError):
            self.publish()
        self.assertFalse(self.git("branch", "--list", "ci-agent/*"))

    def test_empty_suite_is_not_success(self):
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(PublicationError):
                run_checks(Path(empty))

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
