import glob
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from workspace.backends.base import CommandResult


# setpriv применяет Landlock к оболочке и всем её дочерним процессам.
WRITE_ACCESS = (
    "write-file,remove-dir,remove-file,make-char,make-dir,make-reg,"
    "make-sock,make-fifo,make-block,make-sym,refer,truncate"
)


def command_env() -> dict[str, str]:
    # Не передаём командам ключи GitHub, модели и пароль БД.
    return {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "SystemRoot", "TEMP", "TMP", "VIRTUAL_ENV",
    ) if key in os.environ}


class LocalBackend:
    """Операции с рабочей копией на диске воркера."""

    def __init__(self, root: Path):
        self._root = root.resolve(strict=True)
        if not self._root.is_dir():
            raise NotADirectoryError(self._root)

    def close(self) -> None:
        """Ресурсов для освобождения нет. Git-копия остаётся для публикации."""

    @property
    def working_dir(self) -> str:
        return str(self._root)

    def _resolve(self, path: str) -> Path:
        target = (self._root / path).resolve()
        if not target.is_relative_to(self._root):
            raise ValueError(f"Path escapes workspace: {path}")
        return target

    def _write_target(self, path: str) -> Path:
        target = self._resolve(path)
        if (self._root / path).absolute() != target or (target.exists() and target.stat().st_nlink > 1):
            raise PermissionError("Writes through links or non-canonical paths are disabled.")
        return target

    def resolve_write_path(self, path: str) -> str:
        return self._write_target(path).relative_to(self._root).as_posix()

    def read_bytes(self, path: str) -> bytes:
        return self._resolve(path).read_bytes()

    def write_bytes(self, path: str, data: bytes) -> None:
        target = self._write_target(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def glob(self, pattern: str) -> list[str]:
        if ".." in Path(pattern).parts:
            raise ValueError("Parent paths are not allowed in glob patterns")
        if Path(pattern).is_absolute():
            pattern = str(Path(pattern).relative_to(self._root))
        return [
            match for match in glob.iglob(pattern, root_dir=self._root, recursive=True)
            if (self._root / match).resolve().is_relative_to(self._root)
        ]

    def run(self, command: str) -> CommandResult:
        with TemporaryDirectory() as scratch:
            argv = [
                "/usr/bin/setpriv", "--no-new-privs", "--landlock-access", f"fs:{WRITE_ACCESS}",
                "--landlock-rule", f"path-beneath:{WRITE_ACCESS}:{scratch}",
                "--landlock-rule", "path-beneath:write-file:/dev/null",
                "--", "/bin/sh", "-c", command,
            ]
            env = dict(command_env(), TMPDIR=scratch, PYTHONDONTWRITEBYTECODE="1")
            try:
                result = subprocess.run(argv, cwd=self._root, capture_output=True, text=True,
                                        errors="replace", env=env, timeout=120)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError("Timeout (120s)") from exc
            except FileNotFoundError as exc:
                raise OSError("Bash requires Linux setpriv with Landlock support.") from exc
        return CommandResult(result.returncode, result.stdout, result.stderr)
