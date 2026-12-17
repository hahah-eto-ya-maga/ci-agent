import hashlib
import hmac
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from poll_actions import check_pending_fixes, deliver, poll_once, trusted_failure
from github.client import GitHubClient, GitHubError


class PollTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(id=14, run_attempt=2, head_sha="a" * 40, head_branch="demo/fail",
                        head_repository={"full_name": "owner/repo"}, actor={"login": "owner"},
                        event="push", status="completed", conclusion="failure")

    def test_only_trusted_failures(self):
        self.assertTrue(trusted_failure(self.run, "owner/repo", "owner"))
        for change in (dict(event="pull_request"), dict(conclusion="success"),
                       dict(head_branch="ci-agent/fix-14-2"), dict(head_branch="ci-agent/main-fix-14-2"),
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
        self.assertEqual(json.loads(body)["workflow_run"]["actor"], self.run["actor"])

    @patch("poll_actions.deliver")
    def test_multiple_repositories_and_pause(self, deliver_run):
        db, github = Mock(), Mock()
        db.pending_fixes.return_value = []
        row = dict(name="owner/repo", actor="owner", status="enabled",
                   create_draft_pr=False, enabled_since=datetime(2026, 1, 1, tzinfo=timezone.utc))
        db.repositories.return_value = [row | {"name": "other/repo", "status": "disabled"}, row]
        old = self.run | {"updated_at": "2025-01-02T00:00:00Z"}
        new = self.run | {"id": 15, "updated_at": "2026-01-02T00:00:00Z"}
        github.recent_failed_runs.return_value = [new, old]
        config = Mock(secret=b"secret")
        seen = poll_once(github, db, config, {})
        github.recent_failed_runs.assert_called_once_with("owner/repo")
        db.pending_fixes.assert_any_call("other/repo")
        poll_once(github, db, config, seen)
        deliver_run.assert_called_once_with("owner/repo", new, b"secret")


class FixTests(unittest.TestCase):
    def setUp(self):
        self.github = Mock()
        self.db = Mock()
        self.task = dict(id=7, run_id=14, run_attempt=2, repository="owner/repo",
                         branch="feature", commit_sha="a" * 40, fix_branch="ci-agent/fix-14-2",
                         fix_commit_sha="b" * 40, fix_run_id=None, pr_failures=0)
        self.db.pending_fixes.return_value = [self.task]
        self.run = dict(id=88, workflow_id=99, head_branch=self.task["fix_branch"],
                        head_sha="b" * 40, status="completed", conclusion="success", event="push")

    def poll(self):
        check_pending_fixes(self.github, self.db, "owner/repo")

    def poll_pr(self):
        self.github.find_fix_run.return_value = self.run
        check_pending_fixes(self.github, self.db, "owner/repo", draft_pr=True)

    def test_draft_targets_original_branch_after_success(self):
        self.run["head_branch"] = self.task["fix_branch"] = "ci-agent/feature-fix-14-2"
        self.github.find_pull_request.return_value = None
        self.github.branch_head.side_effect = ["a" * 40, "b" * 40]
        self.github.create_pull_request.return_value = {"html_url": "https://github.com/owner/repo/pull/1"}
        self.poll_pr()
        args = self.github.create_pull_request.call_args.kwargs
        self.assertTrue(args["draft"])
        self.assertEqual((args["head"], args["base"]), ("ci-agent/feature-fix-14-2", "feature"))
        self.assertIn("/runs/14/attempts/2", args["body"])
        self.assertIn("/runs/88", args["body"])
        self.assertEqual(self.db.record_ci_run.call_args.kwargs["pr"]["status"], "created")

    def test_no_pr_until_success(self):
        for status, conclusion in [("in_progress", None), ("completed", "failure"),
                                   ("completed", "cancelled"), ("completed", "skipped")]:
            self.run.update(status=status, conclusion=conclusion)
            self.poll_pr()
        self.github.find_pull_request.assert_not_called()
        self.github.create_pull_request.assert_not_called()

    def test_stale_branches_skip_pr(self):
        self.github.find_pull_request.return_value = None
        for heads in [["c" * 40], ["a" * 40, "d" * 40]]:
            self.github.branch_head.side_effect = heads
            self.poll_pr()
            self.assertEqual(self.db.record_ci_run.call_args.kwargs["pr"]["status"], "skipped")
        self.github.create_pull_request.assert_not_called()

    def test_recover_after_lost_create_response(self):
        self.github.find_pull_request.side_effect = [None, {"html_url": "https://github.com/owner/repo/pull/1"}]
        self.github.branch_head.side_effect = ["a" * 40, "b" * 40]
        self.github.create_pull_request.side_effect = GitHubError("timeout")
        with self.assertLogs(level="WARNING"):
            self.poll_pr()
        self.assertEqual(self.db.record_ci_run.call_args.kwargs["pr"]["status"], "error")
        self.poll_pr()
        self.github.create_pull_request.assert_called_once()
        self.assertEqual(self.db.record_ci_run.call_args.kwargs["pr"]["status"], "existing")

    def test_pr_errors_retry_twice_then_keep_successful_ci(self):
        self.github.find_pull_request.side_effect = GitHubError("timeout")
        for failures, expected in enumerate([None, None, "success"]):
            self.task["pr_failures"] = failures
            with self.assertLogs(level="WARNING"):
                self.poll_pr()
            self.db.record_ci_run.assert_called_with(self.task, 88, expected, pr={"status": "error"})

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
