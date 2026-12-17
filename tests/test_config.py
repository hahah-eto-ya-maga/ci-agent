import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from config import PollerConfig, WorkerConfig


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.env = {}
        self.enterContext(patch("config.os.getenv", side_effect=self.env.get))
        self.enterContext(patch("config.load_dotenv"))

    def test_worker_settings_without_poller(self):
        self.env.update(MODEL_ID="model", OPENAI_API_KEY="private-key",
                        PUBLISH_REPOSITORY=" Owner/Repo ", PROTECTED_PATHS="a.py, tests/,,a.py")
        config = WorkerConfig.from_env()
        self.assertEqual(config.publish_repository, "owner/repo")
        self.assertEqual(config.protected_paths, (".git", "ci.log", "a.py", "tests"))
        self.assertNotIn("private-key", repr(config))

    def test_poller_does_not_need_model_settings(self):
        self.env.update(POLL_REPOSITORY="Owner/Repo", POLL_ACTOR="User",
                        GITHUB_TOKEN="private-token", GITHUB_WEBHOOK_SECRET="private-secret",
                        CREATE_DRAFT_PR="true", PUBLISH_REPOSITORY="owner/other")
        config = PollerConfig.from_env()
        self.assertEqual(config.draft_repository, "owner/other")
        self.assertNotIn("private-", repr(config))
        self.env["PUBLISH_REPOSITORY"] = "owner/repo"
        self.assertEqual(PollerConfig.from_env().draft_repository, "owner/repo")

    def test_poller_can_start_without_repositories(self):
        self.env.update(GITHUB_TOKEN="token", GITHUB_WEBHOOK_SECRET="secret")
        self.assertEqual(PollerConfig.from_env().repository, "")

    def test_missing_poller_token(self):
        self.env.update(POLL_REPOSITORY="owner/repo", POLL_ACTOR="user", GITHUB_WEBHOOK_SECRET="secret")
        with self.assertRaisesRegex(ValueError, "GITHUB_TOKEN"):
            PollerConfig.from_env()
