import io
import base64
import logging
import os
import re
import subprocess
import time
import zipfile
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

from github.branches import valid_fix_branch

logger = logging.getLogger(__name__)
RETRY_DELAYS = (1, 2, 4)
RETRY_STATUSES = {408, 500, 502, 503, 504}


class GitHubError(Exception):
    """Ошибка обращения к GitHub через API или Git."""


class GitHubClient:
    def __init__(self, token: str | None = None, timeout: int = 30, git_timeout: int = 120):
        self.timeout = timeout
        self.git_timeout = git_timeout
        self._token = token
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "ci-agent",
        })
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def _repository_path(self, repository: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise GitHubError("Ожидается репозиторий в формате owner/name")
        if any(part in {".", ".."} for part in repository.split("/")):
            raise GitHubError("Некорректное имя репозитория")
        return f"/repos/{repository}"

    def _request(self, method: str, path: str, status: int = 200, **kwargs):
        # При обрыве связи POST мог уже создать PR на GitHub.
        delays = iter(RETRY_DELAYS if method == "GET" else ())
        while True:
            delay = next(delays, None)
            try:
                response = self.session.request(
                    method, f"https://api.github.com{path}", timeout=self.timeout,
                    allow_redirects=False, **kwargs,
                )
            except requests.RequestException as error:
                transient = isinstance(error, (requests.ConnectionError, requests.Timeout,
                                               requests.exceptions.ChunkedEncodingError))
                if delay is None or not transient or isinstance(error, requests.exceptions.SSLError):
                    raise GitHubError("Не удалось обратиться к GitHub API") from error
                reason = type(error).__name__
            else:
                code = response.status_code
                if code == status:
                    return response
                response.close()
                if delay is None or code not in RETRY_STATUSES:
                    raise GitHubError(f"GitHub API: {method} {path} вернул HTTP {code}")
                reason = f"HTTP {code}"
            logger.warning("GitHub API: %s %s — %s, повтор через %d с", method, path, reason, delay)
            time.sleep(delay)

    def recent_failed_runs(self, repository: str) -> list[dict]:
        path = f"{self._repository_path(repository)}/actions/runs"
        with self._request("GET", path, params={"status": "failure", "per_page": 30}) as response:
            return response.json()["workflow_runs"]

    def get_workflow_run(self, repository: str, run_id: int) -> dict:
        path = f"{self._repository_path(repository)}/actions/runs/{run_id}"
        with self._request("GET", path) as response:
            return response.json()

    def find_fix_run(self, repository: str, original_id: int, branch: str, sha: str) -> dict | None:
        workflow = self.get_workflow_run(repository, original_id)["workflow_id"]
        path = f"{self._repository_path(repository)}/actions/workflows/{int(workflow)}/runs"
        params = {"event": "push", "branch": branch, "head_sha": sha}
        with self._request("GET", path, params=params) as response:
            runs = response.json()["workflow_runs"]
        return next((run for run in runs if run["workflow_id"] == workflow
                     and run["head_sha"] == sha and run["head_branch"] == branch
                     and run["event"] == "push"), None)

    def branch_head(self, repository: str, branch: str) -> str:
        path = f"{self._repository_path(repository)}/branches/{quote(branch, safe='')}"
        with self._request("GET", path) as response:
            sha = response.json()["commit"]["sha"]
        if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", sha):
            raise GitHubError("GitHub вернул некорректный SHA ветки")
        return sha.lower()

    def fetch_commit(self, repository: str, commit_sha: str, cache: Path) -> None:
        """Скачать коммит в уже созданный bare-кеш. Папки и worktree готовит loader."""
        self._repository_path(repository)
        if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
            raise GitHubError("Ожидается полный SHA коммита GitHub (40 символов)")
        commit_sha = commit_sha.lower()
        self._git(["--git-dir", str(cache), "fetch", "--no-tags", "--depth=1",
                   f"https://github.com/{repository}.git", f"{commit_sha}:refs/commits/{commit_sha}"])

    def push_fix(self, repository: str, checkout: Path, sha: str, branch: str) -> None:
        self._repository_path(repository)
        if not valid_fix_branch(branch) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise GitHubError("Некорректная ветка или SHA исправления")
        ref = f"refs/heads/{branch}"
        # Пустое ожидаемое значение запрещает обновлять уже существующую ветку.
        self._git(["-C", str(checkout), "push", f"--force-with-lease={ref}:",
                   f"https://github.com/{repository}.git", f"{sha}:{ref}"])

    def _git(self, args: list[str]) -> None:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        credentials = None
        if self._token:
            credentials = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            # Секрет передаётся только процессу Git, без записи в URL и конфиг кеша.
            index = int(env.get("GIT_CONFIG_COUNT", "0"))
            env["GIT_CONFIG_COUNT"] = str(index + 1)
            env[f"GIT_CONFIG_KEY_{index}"] = "http.https://github.com/.extraheader"
            env[f"GIT_CONFIG_VALUE_{index}"] = f"Authorization: Basic {credentials}"
        try:
            result = subprocess.run(
                ["git", *args],
                capture_output=True, text=True, errors="replace",
                timeout=self.git_timeout, env=env,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GitHubError("Не удалось выполнить Git") from error
        if result.returncode != 0:
            message = result.stderr.strip() or "Git завершился ошибкой"
            if self._token:
                message = message.replace(self._token, "***")
            if credentials:
                message = message.replace(credentials, "***")
            raise GitHubError(message)

    def get_workflow_logs(self, repository: str, run_id: int, run_attempt: int) -> str:
        path = (
            f"{self._repository_path(repository)}/actions/runs/{run_id}"
            f"/attempts/{run_attempt}/logs"
        )
        # GitHub возвращает временную ссылку на ZIP, а не сами логи.
        with self._request("GET", path, status=302) as response:
            location = response.headers.get("Location", "")
        if urlparse(location).scheme != "https":
            raise GitHubError("GitHub не вернул HTTPS-ссылку на архив логов")

        limit = 50 * 1024 * 1024
        try:
            # Отдельный запрос: токен API не отправляется на хост архива.
            with requests.get(location, timeout=self.timeout, stream=True) as response:
                response.raise_for_status()
                archive = io.BytesIO()
                for chunk in response.iter_content(chunk_size=65536):
                    if archive.tell() + len(chunk) > limit:
                        raise GitHubError("Архив логов превышает 50 МиБ")
                    archive.write(chunk)

            archive.seek(0)
            with zipfile.ZipFile(archive) as logs:
                entries = [entry for entry in logs.infolist() if not entry.is_dir()]
                if sum(entry.file_size for entry in entries) > limit:
                    raise GitHubError("Распакованные логи превышают 50 МиБ")
                # Читаем в память, не извлекаем произвольные пути из ZIP на диск.
                return "\n\n".join(
                    f"=== {entry.filename} ===\n"
                    + logs.read(entry).decode("utf-8", errors="replace")
                    for entry in sorted(entries, key=lambda entry: entry.filename)
                )
        except (requests.RequestException, zipfile.BadZipFile, RuntimeError) as error:
            raise GitHubError("Не удалось скачать или прочитать архив логов CI") from error

    def find_pull_request(self, repository: str, head: str, base: str) -> dict | None:
        path = f"{self._repository_path(repository)}/pulls"
        owner = repository.split("/")[0]
        # Закрытый вручную PR для этой ветки повторно не открываем.
        params = {"state": "all", "head": f"{owner}:{head}", "base": base}
        with self._request("GET", path, params=params) as response:
            for pr in response.json():
                source = pr["head"]
                if (source["ref"] == head and pr["base"]["ref"] == base
                        and (source.get("repo") or {}).get("full_name", "").lower() == repository.lower()):
                    return pr
        return None

    def create_pull_request(
        self, repository: str, title: str, head: str, base: str,
        body: str = "", draft: bool = True,
    ) -> dict:
        path = f"{self._repository_path(repository)}/pulls"
        with self._request("POST", path, status=201, json={
            "title": title, "head": head, "base": base, "body": body, "draft": draft,
        }) as response:
            return response.json()

    def close(self):
        self.session.close()
