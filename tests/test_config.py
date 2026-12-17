import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from config import PollerConfig, WorkerConfig
from scripts.init_secrets import initialize
from storage.task_logging import SecretFormatter


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.env = {}
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.root / ".secrets"
        self.directory.mkdir(mode=0o700)
        self.enterContext(patch("service_secrets.DIRECTORY", self.directory))
        (self.directory / "openai_api_key").write_text("private-key")
        (self.directory / "github_webhook_secret").write_text("private-secret")
        self.enterContext(patch("config.os.getenv", side_effect=self.env.get))
        self.enterContext(patch("config.load_dotenv"))

    def test_worker_settings_without_poller(self):
        self.env.update(MODEL_ID="model",
                        PUBLISH_REPOSITORY=" Owner/Repo ", PROTECTED_PATHS="a.py, tests/,,a.py")
        config = WorkerConfig.from_env()
        self.assertEqual(config.publish_repository, "owner/repo")
        self.assertEqual(config.protected_paths, (".git", "ci.log", "a.py", "tests"))
        self.assertNotIn("private-key", repr(config))
        self.assertEqual(config.workspace_backend, "local")

    def test_move_existing_secrets_preserves_config_and_password(self):
        env = self.root / ".env"
        env.write_bytes(b"MODEL_ID=demo\r\nPOSTGRES_PASSWORD=old=pass\r\nGITHUB_TOKEN=abc\r\n")
        initialize(self.root)
        initialize(self.root)
        self.assertEqual(env.read_bytes(), b"MODEL_ID=demo\r\n")
        self.assertEqual((self.directory / "postgres_password").read_text(), "old=pass")
        self.assertEqual((self.directory / "github_token").read_text(), "abc")

    def test_custom_model_endpoint(self):
        self.env.update(MODEL_ID="demo")
        (self.directory / "openai_base_url").write_text("https://example.org/private/v1\n")
        config = WorkerConfig.from_env()
        self.assertEqual(config.base_url, "https://example.org/private/v1")
        self.assertNotIn("example.org", repr(config))

    def test_conflict_does_not_replace_secrets_or_env(self):
        env = self.root / ".env"
        env.write_text("OPENAI_API_KEY=different")
        with self.assertRaisesRegex(ValueError, "openai_api_key"):
            initialize(self.root)
        self.assertEqual(env.read_text(), "OPENAI_API_KEY=different")
        self.assertEqual((self.directory / "openai_api_key").read_text(), "private-key")

    def test_docker_requires_token_and_rejects_unknown_backends(self):
        self.env.update(MODEL_ID="model", EXECUTOR_ENABLED="1")
        path = self.directory / "executor_token"
        self.env.update(EXECUTOR_TOKEN="ignored")
        with self.assertRaisesRegex(ValueError, "executor_token"):
            WorkerConfig.from_env()
        initialize(self.root)
        token = path.read_text()
        initialize(self.root)
        config = WorkerConfig.from_env()
        self.assertEqual(config.executor_token, token)
        self.assertEqual(len(token), 64)
        self.assertNotIn(token, repr(config))
        self.assertEqual(SecretFormatter(token).redact("Bearer " + token), "Bearer ***")
        with patch.object(Path, "read_text", return_value=" "):
            with self.assertRaisesRegex(ValueError, "executor_token"):
                WorkerConfig.from_env()
        self.env.update(EXECUTOR_ENABLED="typo")
        with self.assertRaisesRegex(ValueError, "EXECUTOR_ENABLED"):
            WorkerConfig.from_env()

    def test_poller_does_not_need_model_settings(self):
        self.env.update(POLL_REPOSITORY="Owner/Repo", POLL_ACTOR="User",
                        CREATE_DRAFT_PR="true", PUBLISH_REPOSITORY="owner/other")
        (self.directory / "github_token").write_text("private-token")
        config = PollerConfig.from_env()
        self.assertEqual(config.draft_repository, "owner/other")
        self.assertNotIn("private-", repr(config))
        self.env["PUBLISH_REPOSITORY"] = "owner/repo"
        self.assertEqual(PollerConfig.from_env().draft_repository, "owner/repo")

    def test_poller_can_start_without_repositories(self):
        (self.directory / "github_token").write_text("token")
        self.assertEqual(PollerConfig.from_env().repository, "")

    def test_missing_poller_token(self):
        self.env.update(POLL_REPOSITORY="owner/repo", POLL_ACTOR="user")
        with self.assertRaisesRegex(ValueError, "github_token"):
            PollerConfig.from_env()
