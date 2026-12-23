import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from core.paths import is_protected
from core.tools.shell import run_tests
from workspace import Workspace
from workspace.backends.local import LocalBackend
from models.task import Task
from github.branches import fix_branch_name
from github.client import GitHubClient


class PublicationError(Exception):
    pass


@dataclass(frozen=True)
class PublishedFix:
    branch: str
    sha: str
    url: str


def run_checks(directory: Path, command: str, backend=LocalBackend) -> None:
    try:
        with Workspace(backend(directory)) as workspace:
            result = run_tests(workspace, command)
    except TimeoutError as exc:
        raise PublicationError("Тесты не завершились за 120 секунд") from exc
    except (OSError, ValueError) as exc:
        raise PublicationError(str(exc)) from exc
    if result.exit_code:
        raise PublicationError(f"Проверка снимка завершилась с кодом {result.exit_code}")


def publish_fix(github: GitHubClient, task: Task, workspace: Path, protected_paths: tuple[str, ...],
                check_head, emit, *, test_command: str | None, backend=LocalBackend) -> PublishedFix:
    if not test_command:
        raise PublicationError("После последней правки нет успешного запуска run_tests")
    repo, base = task["repository"], task["commit_sha"]
    if not task.get("branch") or task["branch"].startswith("ci-agent/"):
        raise PublicationError("Нет подходящей исходной ветки")

    branch = fix_branch_name(task["branch"], task["run_id"], task["run_attempt"])

    # Снимок должен находиться в том же томе, что и checkout.
    with TemporaryDirectory(prefix="verify-", dir=workspace.parent) as tmp:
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
        emit("checks_started", command=test_command)
        run_checks(snapshot, test_command, backend)
        emit("checks_passed")
        sha = git("-c", "user.name=CI Agent", "-c", "user.email=ci-agent@users.noreply.github.com",
                  "commit-tree", tree, "-p", base, "-m", f"Fix CI failure in run {task['run_id']}").strip()
        check_head()
        github.push_fix(repo, root, sha, branch)
        url = f"https://github.com/{repo}/commit/{sha}"
        emit("fix_published", branch=branch, sha=sha, url=url)
        return PublishedFix(branch, sha, url)
