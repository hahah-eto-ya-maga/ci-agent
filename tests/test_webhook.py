import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

from server.app import app, db
from server.database import DatabaseError, PoolTimeout, RepositoryIgnored


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.secrets = {"github_webhook_secret": "test-secret"}
        self.enterContext(patch("server.app.read_secret", side_effect=lambda name, **_: self.secrets.get(name)))
        self.enqueue = self.enterContext(patch.object(db, "enqueue_task", return_value=42))
        self.payload = {
            "action": "completed",
            "repository": {"full_name": "Owner/Repo"},
            "workflow_run": {
                "actor": {"login": "User"}, "event": "push",
                "head_repository": {"full_name": "Owner/Repo"},
                "id": 123, "run_attempt": 2, "conclusion": "failure",
                "head_sha": "a" * 40, "head_branch": "fix/CI",
            },
        }

    def send(self, event="workflow_run", secret=b"test-secret"):
        body = json.dumps(self.payload).encode()
        signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
        return self.client.post("/webhook", data=body, content_type="application/json", headers={
            "X-GitHub-Event": event, "X-Hub-Signature-256": "sha256=" + signature,
        })

    def test_failed_attempt_queued(self):
        response = self.send()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"status": "queued", "task_id": 42, "run_id": 123})
        self.enqueue.assert_called_once_with(
            repository="owner/repo", run_id=123, run_attempt=2,
            commit_sha="a" * 40, branch="fix/CI", actor="user",
        )

    def test_ignore_fix_branch(self):
        self.payload["workflow_run"]["head_branch"] = "ci-agent/fix-123-2"
        self.assertEqual(self.send().json["status"], "ignored")
        self.enqueue.assert_not_called()

    def test_duplicate(self):
        self.enqueue.return_value = None
        response = self.send()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "duplicate")

    def test_trust_and_membership(self):
        for change in ({"head_branch": None}, {"event": "pull_request"},
                       {"triggering_actor": {"login": "other"}}, {"head_repository": None}):
            with patch.dict(self.payload["workflow_run"], change):
                self.assertEqual(self.send().json["status"], "ignored")
        self.enqueue.assert_not_called()
        self.enqueue.side_effect = RepositoryIgnored
        self.assertEqual(self.send().json["status"], "ignored")

    def test_repository_configuration(self):
        self.secrets.update(ci_agent_admin_token="admin", ci_agent_token="read")
        configure = self.enterContext(patch.object(db, "configure_repository", return_value="enabled"))

        def post(token="admin", **settings):
            return self.client.post("/api/repos/configure", json={"name": "Owner/Repo", **settings},
                                    headers={"Authorization": "Bearer " + token})

        self.assertEqual(post("read", auto_publish=True).status_code, 401)
        for settings in ({}, {"auto_publish": "false"}, {"actor": None}, {"pr": True}):
            self.assertEqual(post(**settings).status_code, 400)
        configure.assert_not_called()
        self.assertEqual(post(actor="Dev", auto_publish=True).status_code, 200)
        configure.assert_called_once_with("owner/repo", actor="dev", auto_publish=True, create_draft_pr=None)
        configure.return_value = "publish_required"
        self.assertEqual(post(create_draft_pr=True).status_code, 400)

    def test_repository_management(self):
        self.secrets.update(ci_agent_admin_token="admin", ci_agent_token="read")
        change = self.enterContext(patch.object(db, "change_repository", return_value="enabled"))
        def post(name, token="admin"):
            return self.client.post("/api/repos/add", json={"name": name},
                                    headers={"Authorization": "Bearer " + token})
        self.assertEqual(post("Owner/Repo", "read").status_code, 401)
        self.assertEqual(post("../repo").status_code, 400)
        change.assert_not_called()
        self.assertEqual(post("Owner/Repo").status_code, 200)
        change.assert_called_once_with("owner/repo", "add", "owner")
        change.return_value = "exists"
        self.assertEqual(post("owner/repo").status_code, 409)

    def test_unrelated_or_unsigned_events_do_not_enqueue(self):
        self.assertEqual(self.send(secret=b"wrong").status_code, 401)
        self.assertEqual(self.send("ping").json["status"], "pong")
        self.assertEqual(self.send("push").json["status"], "ignored")
        self.payload["action"] = "requested"
        self.assertEqual(self.send().json["status"], "ignored")
        self.payload["action"] = "completed"
        self.payload["workflow_run"]["conclusion"] = "success"
        self.assertEqual(self.send().json["status"], "ignored")
        self.enqueue.assert_not_called()

    def test_invalid_task_rejected(self):
        for field, value in [
            ("id", True), ("id", 2**63), ("run_attempt", None),
            ("run_attempt", 0), ("head_sha", "abc"), ("head_branch", []),
        ]:
            with self.subTest(field=field), patch.dict(self.payload["workflow_run"], {field: value}):
                self.assertEqual(self.send().status_code, 400)
        self.payload["repository"]["full_name"] = "../repo"
        self.assertEqual(self.send().status_code, 400)
        self.enqueue.assert_not_called()

    def test_database_failure_is_not_acknowledged(self):
        for error in (DatabaseError, PoolTimeout):
            self.enqueue.side_effect = error("private details")
            with self.assertLogs(app.logger, level="ERROR"):
                response = self.send()
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private details", response.text)
