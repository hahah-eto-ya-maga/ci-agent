import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from dataclasses import replace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from config import WorkerConfig
from worker import process_task
from workspace.backends.base import CommandResult


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.task = dict(id=42, repository="owner/repo", branch="main",
                         attempts=1, commit_sha="a" * 40)
        self.db = Mock()
        self.loader = Mock()
        self.loader.logs_path.return_value = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.loader.prepare.return_value = self.loader.logs_path.return_value / "checkout"
        self.loader.prepare.return_value.mkdir()
        self.github = Mock()
        self.head = self.github.branch_head
        self.config = WorkerConfig('model', 'test-key')
        self.head.return_value = self.task["commit_sha"]
        self.client = Mock()
        self.ask = self.client.chat.completions.create
        self.message = Mock(content="done", tool_calls=[])
        self.ask.return_value.choices = [Mock(message=self.message)]
        self.enterContext(patch("worker.task_logging"))

    def execute(self):
        process_task(self.task, self.db, self.client, self.config, self.loader, self.github)

    def test_push_releases_worker_without_finishing_task(self):
        fix = Mock(branch="ci-agent/fix-14-2", sha="b" * 40, url="https://example.org")
        self.config = WorkerConfig("model", "test-key", publish_repository="owner/repo")
        tool = Mock(id="check")
        tool.function.name = "run_tests"
        tool.function.arguments = '{"command":"pytest -q"}'
        self.ask.side_effect = [
            Mock(choices=[Mock(message=Mock(content=None, tool_calls=[tool]))]),
            Mock(choices=[Mock(message=self.message)]),
        ]
        with patch("worker.publish_fix", return_value=fix) as publish, \
                patch("worker.LocalBackend.run", return_value=CommandResult(0, "2 passed", "")):
            self.execute()
        self.assertEqual(publish.call_args.kwargs["test_command"], "pytest -q")
        self.assertIs(publish.call_args.args[0], self.github)
        self.assertEqual(publish.call_args.args[2], self.loader.prepare.return_value)
        self.assertEqual(publish.call_args.args[3], self.config.protected_paths)
        self.db.finish_task.assert_not_called()
        self.db.wait_for_ci.assert_called_once_with(
            self.task, fix.branch, fix.sha, f"done\n\n{fix.branch} · {fix.url}")

    def test_stale_commit_skips_workspace(self):
        self.head.return_value = "b" * 40
        self.execute()
        self.loader.prepare.assert_not_called()
        self.db.finish_task.assert_called_once_with(self.task, "superseded")

    def test_executor_failure_never_falls_back_to_local(self):
        self.config = replace(self.config, workspace_backend="docker", executor_token="test")
        with patch("worker.DockerBackend", side_effect=OSError("unavailable")), \
                patch("worker.LocalBackend") as local:
            self.execute()
        local.assert_not_called()
        self.ask.assert_not_called()
        self.db.finish_task.assert_called_once_with(self.task, "failed", error="OSError")

    def test_docker_factory_passed_to_publisher(self):
        self.config = replace(self.config, publish_repository="owner/repo",
                              workspace_backend="docker", executor_token="test")
        with patch("worker.DockerBackend") as docker, patch("worker.publish_fix") as publish:
            docker.return_value.working_dir = "/workspace"
            self.execute()
            docker.return_value.close.assert_called_once()
            publish.call_args.kwargs["backend"](Path("snapshot"))
            docker.assert_called_with(Path("snapshot"), token="test")

    def test_late_webhook_for_old_commit_does_not_cancel_current_head(self):
        self.db.latest_competing_task.return_value = 43
        self.execute()
        self.db.finish_task.assert_called_once_with(self.task, "completed", result="done")

    def test_new_commit_stops_session_before_tool(self):
        self.head.side_effect = ["a" * 40, "b" * 40]
        self.db.latest_competing_task.side_effect = [None, 43]
        self.message.tool_calls = [Mock()]
        with patch("core.session.AgentSession._run_tool") as tool:
            self.execute()
        self.ask.assert_called_once()
        tool.assert_not_called()
        self.db.finish_task.assert_called_once_with(self.task, "superseded")

    def test_final_head_check_discards_obsolete_result(self):
        self.db.latest_competing_task.return_value = None
        self.head.side_effect = ["a" * 40, "b" * 40]
        self.execute()
        self.db.finish_task.assert_called_once_with(self.task, "superseded")

    def test_no_branch_skips_head_checks(self):
        self.task["branch"] = None
        self.execute()
        self.head.assert_not_called()
        self.db.finish_task.assert_called_once_with(self.task, "completed", result="done")
