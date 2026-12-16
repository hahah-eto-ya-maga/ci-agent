"""Runs inside the worker image with the same user and Linux restrictions."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, "/app/agent")
from core.tools.shell import run_bash


class ShellTests(unittest.TestCase):
    def test_read_only_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            protected = root / ".gitignore"
            protected.write_text("original")
            for command in ["echo changed > .gitignore", "touch new_file", "rm .gitignore",
                            """python -c "open('.gitignore', 'w').write('changed')" """]:
                with self.subTest(command=command):
                    result = run_bash(root, command)
                    self.assertIn("Permission denied", result)
                    self.assertEqual(protected.read_text(), "original")
                    self.assertFalse((root / "new_file").exists())
            self.assertIn("original", run_bash(root, "cat .gitignore"))
            self.assertIn("Код завершения: 0", run_bash(root, 'echo ok > "$TMPDIR/result"'))
            (root / "test_sample.py").write_text(
                "import unittest\nclass Test(unittest.TestCase):\n    def test_ok(self): pass\n"
            )
            self.assertIn("Ran 1 test", run_bash(root, "python -m unittest discover -v"))


if __name__ == "__main__":
    unittest.main()
