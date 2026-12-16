import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from core.paths import is_protected
from workspace.backends.local import command_env
from models.task import Task
from github.client import GitHubClient


class PublicationError(Exception):
    pass


@dataclass(frozen=True)
class PublishedFix:
    branch: str
    sha: str
    url: str


def run_checks(directory: Path) -> int:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-v"],
            cwd=directory, env=command_env(), capture_output=True,
            text=True, errors="replace", timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise PublicationError("Тесты не завершились за 120 секунд") from exc
    counts = re.findall(r"^Ran (\d+) tests? in ", result.stderr, re.MULTILINE)
    if result.returncode or not counts or not int(counts[-1]):
        raise PublicationError("Тесты не прошли или не найдены")
    return int(counts[-1])


def publish_fix(github: GitHubClient, task: Task, workspace: Path, protected_paths: tuple[str, ...],
                check_head, emit) -> PublishedFix:
    repo, base = task["repository"], task["commit_sha"]
    branch = f"ci-agent/fix-{task['run_id']}-{task['run_attempt']}"
    if not task.get("branch") or task["branch"].startswith("ci-agent/fix-"):
        raise PublicationError("Нет подходящей исходной ветки")

    with TemporaryDirectory() as tmp:
        root = Path(tmp)

        def git(*args):
            return subprocess.run(
                ["git", *args], cwd=root, check=True, timeout=60,
                capture_output=True, text=True, encoding="utf-8",
            ).stdout

        # Отдельный индекс и конфиг Git. Не используем .git из папки модели.
        git("init", "--template=")
        github.fetch_commit(repo, base, root / ".git")
        git("read-tree", base)
        git("--work-tree", str(workspace.resolve()), "add", "-u", "--", ".")
        paths = git("diff", "--cached", "--name-only", "-z", base).split("\0")[:-1]
        if not paths:
            raise PublicationError("Нет изменений для публикации")
        for path in paths:
            if is_protected(path, protected_paths):
                raise PublicationError(f"Изменён защищённый путь: {path}")
        if git("diff", "--cached", "--summary", base):
            raise PublicationError("Разрешена только правка содержимого отслеживаемых файлов")

        tree = git("write-tree").strip()
        snapshot = root / "checks"
        git("checkout-index", "--all", "--prefix=checks/")
        emit("checks_started")
        count = run_checks(snapshot)
        emit("checks_passed", count=count)
        sha = git("-c", "user.name=CI Agent", "-c", "user.email=ci-agent@users.noreply.github.com",
                  "commit-tree", tree, "-p", base, "-m", f"Fix CI failure in run {task['run_id']}").strip()
        check_head()
        github.push_fix(repo, root, sha, branch)
        url = f"https://github.com/{repo}/commit/{sha}"
        emit("fix_published", branch=branch, sha=sha, url=url)
        return PublishedFix(branch, sha, url)
