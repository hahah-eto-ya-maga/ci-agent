import os
import unittest
from unittest.mock import patch

import httpx
from typer.testing import CliRunner

from ci_agent.main import app


class RepoCommands(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        self.enterContext(patch.dict(os.environ, CI_AGENT_ADMIN_TOKEN="admin", CI_AGENT_TOKEN="read"))

    def test_list(self):
        with patch("httpx.Client.get", return_value=httpx.Response(200, json={
                "repos": [{"name": "org/repo", "actor": "dev", "status": "disabled", "auto_publish": True, "create_draft_pr": False}]})):
            result = self.runner.invoke(app, ["repos"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("org/repo", result.output)

    def test_configure(self):
        with patch("httpx.Client.post", return_value=httpx.Response(200, json={"name": "org/repo"})) as post:
            args = ["repos", "configure", "org/repo"]
            result = self.runner.invoke(app, args + ["actor=dev", "publish=on", "pr=off"])
            self.assertEqual(result.exit_code, 0, result.output)
            post.assert_called_once_with("api/repos/configure", json={
                "name": "org/repo", "actor": "dev", "auto_publish": True, "create_draft_pr": False})
            self.assertEqual(self.runner.invoke(app, args + ["publish=nope"]).exit_code, 1)
            self.assertEqual(post.call_count, 1)

    def test_actions(self):
        for action in ("add", "enable", "disable", "remove"):
            args = ["repos", action, "org/repo"]
            payload = {"name": "org/repo"}
            if action == "add":
                args.append("dev")
                payload["actor"] = "dev"
            with patch("httpx.Client.post", return_value=httpx.Response(200, json={
                    "name": "org/repo", "status": "enabled"})) as post:
                result = self.runner.invoke(app, args)
                self.assertEqual(result.exit_code, 0, result.output)
                post.assert_called_once_with("api/repos/" + action, json=payload)

    def test_missing_admin_token(self):
        with patch.dict(os.environ, CI_AGENT_ADMIN_TOKEN=""), patch("pathlib.Path.is_file", return_value=False), \
                patch("httpx.Client.post") as post:
            result = self.runner.invoke(app, ["repos", "remove", "org/repo"])
            self.assertEqual(result.exit_code, 1)
            post.assert_not_called()
