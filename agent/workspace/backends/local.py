import os
import subprocess
from tempfile import TemporaryDirectory

from workspace.backends.base import CommandResult
from workspace.backends.files import CheckoutFiles


# setpriv применяет Landlock к оболочке и всем её дочерним процессам.
WRITE_ACCESS = (
    "write-file,remove-dir,remove-file,make-char,make-dir,make-reg,"
    "make-sock,make-fifo,make-block,make-sym,refer,truncate"
)
READ_ACCESS = "read-file,read-dir"


def command_env() -> dict[str, str]:
    # Не передаём командам ключи GitHub, модели и пароль БД.
    return {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "SystemRoot", "TEMP", "TMP", "VIRTUAL_ENV",
    ) if key in os.environ}


class LocalBackend(CheckoutFiles):
    def close(self) -> None:
        """Ресурсов для освобождения нет. Git-копия остаётся для публикации."""

    def run(self, command: str) -> CommandResult:
        with TemporaryDirectory() as scratch:
            # /run/secrets не должен быть доступен командам с тем же UID, что и воркер.
            argv = ["/usr/bin/setpriv", "--no-new-privs", "--landlock-access",
                    f"fs:{WRITE_ACCESS},{READ_ACCESS}"]
            for path in (self._root, "/usr", "/opt/venv", "/etc"):
                argv.extend(["--landlock-rule", f"path-beneath:{READ_ACCESS}:{path}"])
            argv.extend([
                "--landlock-rule", f"path-beneath:{WRITE_ACCESS},{READ_ACCESS}:{scratch}",
                "--landlock-rule", "path-beneath:read-file,write-file:/dev/null",
                "--", "/bin/sh", "-c", command,
            ])
            env = dict(command_env(), TMPDIR=scratch, PYTHONDONTWRITEBYTECODE="1")
            try:
                result = subprocess.run(argv, cwd=self._root, capture_output=True, text=True,
                                        errors="replace", env=env, timeout=120)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError("Timeout (120s)") from exc
            except FileNotFoundError as exc:
                raise OSError("Bash requires Linux setpriv with Landlock support.") from exc
        return CommandResult(result.returncode, result.stdout, result.stderr)
