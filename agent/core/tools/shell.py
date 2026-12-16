import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


# setpriv применяет Landlock к оболочке и всем её дочерним процессам.
WRITE_ACCESS = (
    "write-file,remove-dir,remove-file,make-char,make-dir,make-reg,"
    "make-sock,make-fifo,make-block,make-sym,refer,truncate"
)


def run_bash(workdir: Path, command: str) -> str:
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        return "Error: Dangerous command blocked"
    try:
        with TemporaryDirectory() as scratch:
            argv = [
                "/usr/bin/setpriv", "--no-new-privs", "--landlock-access", f"fs:{WRITE_ACCESS}",
                "--landlock-rule", f"path-beneath:{WRITE_ACCESS}:{scratch}",
                "--landlock-rule", "path-beneath:write-file:/dev/null",
                "--", "/bin/sh", "-c", command,
            ]
            env = dict(command_env(), TMPDIR=scratch, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run(argv, cwd=workdir, capture_output=True, text=True,
                               errors="replace", env=env, timeout=120)
        out = f"Код завершения: {r.returncode}\n{r.stdout}{r.stderr}".strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
    except FileNotFoundError:
        return "Error: Bash requires Linux setpriv with Landlock support."
    except OSError as e:
        return f"Error: {e}"


def command_env() -> dict[str, str]:
    # Не передаём командам ключи GitHub, модели и пароль БД.
    return {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "SystemRoot", "TEMP", "TMP", "VIRTUAL_ENV",
    ) if key in os.environ}

