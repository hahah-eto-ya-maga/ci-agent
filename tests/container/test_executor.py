"""Run from the agent image against a disposable Compose executor."""
import os
import subprocess
import sys
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import requests

sys.path.insert(0, "/app/agent")
from core.paths import parse_protected_paths
from core.tools.files import run_edit
from core.tools.shell import run_tests
from workspace import Workspace
from workspace.backends.docker import DockerBackend, check_executor
from workspace.publisher import publish_fix


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(requests.Session())
        self.client.trust_env = False
        self.assertNotIn("EXECUTOR_TOKEN", os.environ)
        self.token = Path("/run/secrets/executor_token").read_text().strip()
        self.url = "http://executor:8000/workspaces"
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def test_api_boundary(self):
        check_executor(self.token)
        with self.assertRaisesRegex(RuntimeError, "401"):
            check_executor("bad-token")
        self.assertEqual(self.client.post(self.url, json={}).status_code, 401)
        for data in [{"path": "../repo/workspaces/task-1"}, {"path": "owner/repo/cache.git"},
                     {"path": "owner/repo/workspaces/task-1", "privileged": True}]:
            self.assertEqual(self.client.post(self.url, json=data, headers=self.headers).status_code, 400)

    def test_calculator(self):
        owner = Path("/app/repos/demo")
        owner.mkdir(exist_ok=True)
        repo = Path(self.enterContext(TemporaryDirectory(dir=owner)))
        root = repo / "workspaces/task-1"
        root.mkdir(parents=True)
        (root.parent / "private").write_text("outside")
        (root / "calc.py").write_text("def add(a,b): return a-b\n")
        (root / "test_calc.py").write_text("from calc import add\nassert add(2, 3) == 5\n")

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

        git("init", "-q")
        git("add", ".")
        git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
        sha = git("rev-parse", "HEAD")
        (root / "ci.log").write_text("AssertionError")
        factory = partial(DockerBackend, token=self.token)
        backend = factory(root)
        command = "python test_calc.py"
        with Workspace(backend) as workspace:
            self.assertEqual(workspace.run("pwd").stdout.strip(), "/workspace")
            self.assertEqual(workspace.run("id -u").stdout.strip(), "10001")
            self.assertEqual(workspace.run("ls /sys/class/net").stdout.strip(), "lo")
            self.assertEqual(workspace.read_text("/workspace/ci.log"), "AssertionError")
            self.assertEqual(workspace.glob("/workspace/*.py"), ["calc.py", "test_calc.py"])
            self.assertNotEqual(workspace.run("echo bad > calc.py").exit_code, 0)
            self.assertEqual(workspace.run("test ! -e ../private && test ! -S /var/run/docker.sock "
                                           "&& test ! -e /run/secrets/executor_token "
                                           "&& test -z \"$EXECUTOR_TOKEN$OPENAI_API_KEY$PGPASSWORD\"").exit_code, 0)
            self.assertEqual(workspace.run("echo ok > /tmp/marker").exit_code, 0)
            self.assertEqual(workspace.run("cat /tmp/marker").stdout.strip(), "ok")
            self.assertIn("AssertionError", run_tests(workspace, command).stderr)
            run_edit(workspace, "/workspace/calc.py", "a-b", "a+b")
            self.assertEqual(run_tests(workspace, command).exit_code, 0)
        result = self.client.post(f"{self.url}/{backend.key}/exec", headers=self.headers, json={"command": "pwd"})
        self.assertEqual(result.status_code, 404)
        github = Mock()
        github.fetch_commit.side_effect = lambda repo, base, cache: git(
            "--git-dir", str(cache), "fetch", "-q", str(root), base)
        task = dict(repository="demo/calc", commit_sha=sha, run_id=1, run_attempt=1, branch="main")
        publish_fix(github, task, root, parse_protected_paths(), Mock(), Mock(), backend=factory,
                    test_command="test ! -e /tmp/marker && test ! -e ci.log && " + command)
        github.push_fix.assert_called_once()


if __name__ == "__main__":
    unittest.main()
