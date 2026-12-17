import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
from storage.database import Database as WorkerDatabase
from server.database import Database as ServerDatabase, RepositoryIgnored


@unittest.skipUnless(os.getenv("PGDATABASE") == "ci_agent_test", "Requires disposable ci_agent_test")
class QueueTests(unittest.TestCase):
    def setUp(self):
        self.server = ServerDatabase()
        self.addCleanup(self.server.pool.close)
        self.worker = WorkerDatabase()
        self.addCleanup(self.worker.close)
        self.server.change_repository("test/repo", "add", "test")

    def test_repository_lifecycle(self):
        repo = "other/project"
        args = dict(repository=repo, run_id=12, run_attempt=1, commit_sha="c" * 40,
                    branch="main", actor="user")
        change = self.server.change_repository
        self.assertEqual(change(repo, "add", "user"), "enabled")
        self.assertEqual(change(repo, "add", "other"), "exists")
        with self.assertRaises(RepositoryIgnored):
            self.server.enqueue_task(**(args | {"actor": "other"}))
        configure = self.server.configure_repository
        self.assertEqual(configure(repo, create_draft_pr=True), "publish_required")
        self.assertEqual(configure(repo, auto_publish=True, create_draft_pr=True), "enabled")
        task_id = self.server.enqueue_task(**args)
        self.assertEqual(configure(repo, actor="another"), "busy")
        self.assertEqual(change(repo, "disable"), "disabled")
        with self.assertRaises(RepositoryIgnored):
            self.server.enqueue_task(**args)
        self.assertIsNone(self.worker.claim_next_task())
        self.assertEqual(change(repo, "enable"), "enabled")
        task = self.worker.claim_next_task()
        self.assertTrue(task["auto_publish"])
        self.assertEqual(task["id"], task_id)
        self.assertEqual(change(repo, "remove"), "busy")
        self.worker.finish_task(task, "completed")
        queued = self.server.enqueue_task(**(args | {"run_id": 13}))
        self.assertEqual(change(repo, "remove"), "removed")
        self.assertNotIn(repo, [r["name"] for r in self.server.repositories()])
        self.assertEqual(self.server.event_page(queued, 0)["task"]["status"], "superseded")
        self.assertEqual(change(repo, "add", "new"), "enabled")
        settings = next(r for r in self.server.repositories() if r["name"] == repo)
        self.assertFalse(settings["auto_publish"] or settings["create_draft_pr"])
        configure(repo, actor="another", auto_publish=True, create_draft_pr=True)
        configure(repo, auto_publish=False)
        settings = next(r for r in self.worker.repositories() if r["name"] == repo)
        self.assertEqual(settings["actor"], "another")
        self.assertFalse(settings["create_draft_pr"])
        self.assertIsNone(self.worker.claim_next_task())

    def test_pr_events_and_completion_are_persisted_atomically(self):
        task_id = self.server.enqueue_task(repository="test/repo", run_id=3, run_attempt=1, actor="test",
                                           commit_sha="a" * 40, branch="main")
        task = self.worker.claim_next_task()
        self.worker.wait_for_ci(task, "ci-agent/fix-3-1", "b" * 40, "fixed")
        for failures in range(3):
            pending, = self.worker.pending_fixes("test/repo")
            self.assertEqual(pending["pr_failures"], failures)
            self.worker.record_ci_run(pending, 103, None, pr={"status": "error"})
        pending, = self.worker.pending_fixes("test/repo")
        self.assertEqual(pending["pr_failures"], 3)
        self.worker.record_ci_run(pending, 103, "success", pr={"status": "existing", "url": "test"})
        self.worker.record_ci_run(pending, 103, "success", pr={"status": "error"})
        page = self.server.event_page(task_id, 0)
        self.assertEqual(page["task"]["status"], "succeeded")
        kinds = [event["event_type"] for event in page["events"]]
        self.assertEqual(kinds.count("pull_request"), 4)
        self.assertEqual(kinds[-1], "task_succeeded")

    def test_delivery_to_ci_result(self):
        for run_id, conclusion, expected in [(1, "success", "succeeded"), (2, "failure", "failed")]:
            with self.subTest(conclusion=conclusion):
                args = dict(repository="test/repo", run_id=run_id, run_attempt=1, actor="test",
                            commit_sha="a" * 40, branch="main")
                task_id = self.server.enqueue_task(**args)
                self.assertIsNotNone(task_id)
                self.assertIsNone(self.server.enqueue_task(**args))
                task = self.worker.claim_next_task()
                self.assertFalse(task["auto_publish"])
                self.assertEqual(task["id"], task_id)
                self.worker.wait_for_ci(task, f"ci-agent/fix-{run_id}-1", "b" * 40, "fixed")
                self.assertIsNone(self.worker.claim_next_task())
                pending, = self.worker.pending_fixes("test/repo")
                self.worker.record_ci_run(pending, 100 + run_id, None)
                self.worker.record_ci_run(pending, 100 + run_id, conclusion)
                self.worker.record_ci_run(pending, 100 + run_id, "cancelled")
                page = self.server.event_page(task_id, 0)
                self.assertEqual(page["task"]["status"], expected)
                self.assertEqual([event["event_type"] for event in page["events"]], [
                    "task_queued", "task_started", "task_waiting_ci",
                    "ci_run_found", f"task_{expected}",
                ])
