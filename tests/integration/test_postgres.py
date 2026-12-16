import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
from services.database import Database as WorkerDatabase
from server.database import Database as ServerDatabase


@unittest.skipUnless(os.getenv("PGDATABASE") == "ci_agent_test", "Requires disposable ci_agent_test")
class QueueTests(unittest.TestCase):
    def setUp(self):
        self.server = ServerDatabase()
        self.addCleanup(self.server.pool.close)
        self.worker = WorkerDatabase()
        self.addCleanup(self.worker.close)

    def test_delivery_to_ci_result(self):
        for run_id, conclusion, expected in [(1, "success", "succeeded"), (2, "failure", "failed")]:
            with self.subTest(conclusion=conclusion):
                args = dict(repository="test/repo", run_id=run_id, run_attempt=1,
                            commit_sha="a" * 40, branch="main")
                task_id = self.server.enqueue_task(**args)
                self.assertIsNotNone(task_id)
                self.assertIsNone(self.server.enqueue_task(**args))
                task = self.worker.claim_next_task()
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
