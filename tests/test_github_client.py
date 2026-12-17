import io
import json
import base64
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import call, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from github.client import GitHubClient, GitHubError


def response(status, content=b"", headers=None):
    result = requests.Response()
    result.status_code = status
    result._content = content
    result._content_consumed = True
    result.headers.update(headers or {})
    return result


class GitHubClientTests(unittest.TestCase):
    @patch("github.client.time.sleep")
    def test_branch_head_recovers_from_transient_errors(self, sleep):
        body = json.dumps({"commit": {"sha": "a" * 40}}).encode()
        replies = [requests.ConnectionError("RemoteDisconnected"), requests.Timeout(),
                   response(503), response(200, body)]
        with patch.object(self.client.session, "request", side_effect=replies) as api:
            self.assertEqual(self.client.branch_head("owner/repo", "main"), "a" * 40)
        self.assertEqual(api.call_args_list, [api.call_args] * 4)
        self.assertEqual(sleep.call_args_list, [call(1), call(2), call(4)])

    @patch("github.client.time.sleep")
    def test_retry_budget_exhausted(self, sleep):
        with patch.object(self.client.session, "request", side_effect=requests.Timeout()) as api:
            with self.assertRaises(GitHubError) as error:
                self.client.get_workflow_run("owner/repo", 42)
        self.assertIsInstance(error.exception.__cause__, requests.Timeout)
        self.assertEqual(api.call_count, 4)
        self.assertEqual(sleep.call_count, 3)

    @patch("github.client.time.sleep")
    def test_no_retry_for_access_errors_tls_or_post(self, sleep):
        for reply in [response(401), response(403), response(404), requests.exceptions.SSLError()]:
            with patch.object(self.client.session, "request", side_effect=[reply]) as api:
                with self.assertRaises(GitHubError):
                    self.client.branch_head("owner/repo", "main")
                api.assert_called_once()
        for reply in [response(503), requests.ConnectionError()]:
            with patch.object(self.client.session, "request", side_effect=[reply]) as api:
                with self.assertRaises(GitHubError):
                    self.client.create_pull_request("owner/repo", "Fix", "fix", "main")
                api.assert_called_once()
        sleep.assert_not_called()

    def test_branch_head_escapes_slash(self):
        body = json.dumps({"commit": {"sha": "a" * 40}}).encode()
        with patch.object(self.client.session, "request", return_value=response(200, body)) as api:
            self.assertEqual(self.client.branch_head("owner/repo", "fix/CI"), "a" * 40)
        self.assertTrue(api.call_args.args[1].endswith("/branches/fix%2FCI"))

    def setUp(self):
        self.client = GitHubClient(token="test-secret")
        self.addCleanup(self.client.close)

    def test_downloads_exact_attempt_and_does_not_forward_token(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as logs:
            logs.writestr("job/step.txt", "AssertionError: test failed")
        redirect = response(302, headers={"Location": "https://logs.example/archive.zip"})
        with patch.object(self.client.session, "request", return_value=redirect) as api:
            with patch("github.client.requests.get", return_value=response(200, archive.getvalue())) as download:
                text = self.client.get_workflow_logs("owner/repo", 42, 2)
        self.assertIn("AssertionError: test failed", text)
        self.assertIn("=== job/step.txt ===", text)
        self.assertEqual(api.call_args.args[1], "https://api.github.com/repos/owner/repo/actions/runs/42/attempts/2/logs")
        self.assertFalse(api.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.client.session.headers["Authorization"], "Bearer test-secret")
        self.assertNotIn("headers", download.call_args.kwargs)
        self.assertNotIn("auth", download.call_args.kwargs)

    def test_api_failure_does_not_expose_token(self):
        with patch.object(self.client.session, "request", return_value=response(403)):
            with self.assertRaises(GitHubError) as error:
                self.client.get_workflow_run("owner/repo", 42)
        self.assertIn("403", str(error.exception))
        self.assertNotIn("test-secret", str(error.exception))

    def test_invalid_archive_is_reported(self):
        redirect = response(302, headers={"Location": "https://logs.example/archive.zip"})
        with patch.object(self.client.session, "request", return_value=redirect):
            with patch("github.client.requests.get", return_value=response(200, b"not zip")):
                with self.assertRaises(GitHubError):
                    self.client.get_workflow_logs("owner/repo", 42, 1)

    def test_find_closed_pr_and_ignore_same_named_fork(self):
        def pull(repo):
            return {"head": {"ref": "fix", "repo": {"full_name": repo}},
                    "base": {"ref": "main"}, "state": "closed"}
        results = [pull("fork/repo"), pull("owner/repo")]
        with patch.object(self.client.session, "request", return_value=response(200, json.dumps(results).encode())) as api:
            self.assertEqual(self.client.find_pull_request("owner/repo", "fix", "main"), results[1])
        self.assertEqual(api.call_args.kwargs["params"], {"head": "owner:fix", "base": "main", "state": "all"})

    def test_creates_draft_pr_with_explicit_branches(self):
        result = {"number": 1, "html_url": "https://github.com/owner/repo/pull/1"}
        with patch.object(self.client.session, "request", return_value=response(201, json.dumps(result).encode())) as api:
            self.assertEqual(
                self.client.create_pull_request("owner/repo", "Fix CI", "fix/ci", "main"),
                result,
            )
        self.assertEqual(api.call_args.kwargs["json"]["head"], "fix/ci")
        self.assertEqual(api.call_args.kwargs["json"]["base"], "main")
        self.assertTrue(api.call_args.kwargs["json"]["draft"])

    def test_repository_validation(self):
        with patch.object(self.client.session, "request") as api:
            with self.assertRaises(GitHubError):
                self.client.get_workflow_run("../repo", 42)
        api.assert_not_called()

    def test_fetch_timeout_is_reported(self):
        with patch("github.client.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 120)):
            with self.assertRaises(GitHubError):
                self.client.fetch_commit("owner/repo", "a" * 40, Path("cache.git"))

    def test_fetch_error_redacts_token_and_encoded_credentials(self):
        from types import SimpleNamespace

        credentials = base64.b64encode(b"x-access-token:test-secret").decode()
        result = SimpleNamespace(returncode=1, stderr=f"failure test-secret {credentials}")
        with patch("github.client.subprocess.run", return_value=result):
            with self.assertRaises(GitHubError) as error:
                self.client.fetch_commit("owner/repo", "a" * 40, Path("cache.git"))
        self.assertNotIn("test-secret", str(error.exception))
        self.assertNotIn(credentials, str(error.exception))


if __name__ == "__main__":
    unittest.main()
