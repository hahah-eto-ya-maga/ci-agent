import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from poll_actions import check_pending_fixes, deliver, trusted_failure
from services.github_client import GitHubClient, GitHubError


class PollTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(id=14, run_attempt=2, head_sha="a" * 40, head_branch="demo/fail",
                        head_repository={"full_name": "owner/repo"}, actor={"login": "owner"},
                        event="push", status="completed", conclusion="failure")

    def test_only_trusted_failures(self):
        self.assertTrue(trusted_failure(self.run, "owner/repo", "owner"))
        for change in (dict(event="pull_request"), dict(conclusion="success"),
                       dict(head_branch="ci-agent/fix-14-2"),
                       dict(head_repository={"full_name": "someone/repo"}),
                       dict(actor={"login": "bot"}), dict(triggering_actor={"login": "bot"})):
            self.assertFalse(trusted_failure(self.run | change, "owner/repo", "owner"))

    def test_signed_delivery_preserves_attempt(self):
        with patch("poll_actions.requests.post") as post:
            post.return_value.json.return_value = {"status": "duplicate"}
            deliver("owner/repo", self.run, b"test")
        body = post.call_args.kwargs["data"]
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Hub-Signature-256"],
                         "sha256=" + hmac.new(b"test", body, hashlib.sha256).hexdigest())
        self.assertEqual(json.loads(body)["workflow_run"]["run_attempt"], 2)


class FixTests(unittest.TestCase):
    def setUp(self):
        self.github = Mock()
        self.db = Mock()
        self.task = dict(id=7, run_id=14, fix_branch="ci-agent/fix-14-2",
                         fix_commit_sha="b" * 40, fix_run_id=None)
        self.db.pending_fixes.return_value = [self.task]
        self.run = dict(id=88, workflow_id=99, head_branch=self.task["fix_branch"],
                        head_sha="b" * 40, status="completed", conclusion="success", event="push")

    def poll(self):
        check_pending_fixes(self.github, self.db, "owner/repo")

    def test_find_only_original_workflow(self):
        github = GitHubClient()
        self.addCleanup(github.close)
        runs = [self.run | change for change in (
            dict(workflow_id=87), dict(head_branch="other"), dict(head_sha="a" * 40),
            dict(event="pull_request"))]
        with patch.object(github, "_request") as request:
            request.return_value.__enter__.return_value.json.side_effect = [
                {"workflow_id": 99}, {"workflow_runs": runs + [self.run]}]
            found = github.find_fix_run("owner/repo", 14, self.task["fix_branch"], "b" * 40)
            self.assertEqual(found, self.run)

    def test_missing_or_unrelated_run_keeps_waiting(self):
        for run in (None, self.run | {"head_sha": "a" * 40}, self.run | {"head_branch": "other"}):
            self.github.find_fix_run.return_value = run
            self.poll()
        self.db.record_ci_run.assert_not_called()

    def test_remember_running_then_fetch_by_id(self):
        self.github.find_fix_run.return_value = self.run | {"status": "in_progress", "conclusion": None}
        self.poll()
        self.db.record_ci_run.assert_called_once_with(self.task, 88, None)
        self.task["fix_run_id"] = 88
        self.github.get_workflow_run.return_value = self.run
        self.poll()
        self.github.get_workflow_run.assert_called_once_with("owner/repo", 88)
        self.db.record_ci_run.assert_called_with(self.task, 88, "success")

    def test_api_error_does_not_block_next_task(self):
        self.db.pending_fixes.return_value = [self.task | {"id": 6}, self.task]
        self.github.find_fix_run.side_effect = [GitHubError("temporary"), self.run | {"conclusion": "failure"}]
        with self.assertLogs(level="WARNING"):
            self.poll()
        self.db.record_ci_run.assert_called_once_with(self.task, 88, "failure")
