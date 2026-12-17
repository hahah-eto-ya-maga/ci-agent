"""Runs inside the worker image with the same user and Linux restrictions."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, "/app/agent")
from core.tools.shell import run_bash
from workspace import Workspace
from workspace.backends.local import LocalBackend
from workspace.publisher import PublicationError, run_checks


class ShellTests(unittest.TestCase):
    def test_read_only_workspace(self):
        with tempfile.TemporaryDirectory() as tmp, Workspace(LocalBackend(Path(tmp))) as workspace:
            secret = Path("/run/secrets/postgres_password")
            self.assertTrue(secret.is_file())
            self.assertIn("Permission denied", run_bash(workspace, f"cat {secret} >/dev/null"))
            root = Path(tmp)
            protected = root / ".gitignore"
            protected.write_text("original")
            for command in ["echo changed > .gitignore", "touch new_file", "rm .gitignore",
                            """python -c "open('.gitignore', 'w').write('changed')" """]:
                with self.subTest(command=command):
                    result = run_bash(workspace, command)
                    self.assertIn("Permission denied", result)
                    self.assertEqual(protected.read_text(), "original")
                    self.assertFalse((root / "new_file").exists())
            self.assertIn("original", run_bash(workspace, "cat .gitignore"))
            self.assertIn("Код завершения: 0", run_bash(workspace, 'echo ok > "$TMPDIR/result"'))
            (root / "test_sample.py").write_text(
                "import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): pass\n"
            )
            self.assertIn("Ran 1 test", run_bash(workspace, "python -m unittest discover -v"))
            run_checks(root, "python -m unittest discover -v")
            (root / "verify.py").write_text("assert open('.gitignore').read() == 'original'")
            run_checks(root, "python verify.py")
            with self.assertRaises(PublicationError):
                run_checks(root, "echo changed > .gitignore")
            self.assertEqual(protected.read_text(), "original")


if __name__ == "__main__":
    unittest.main()
