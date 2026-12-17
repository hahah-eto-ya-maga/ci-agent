from pathlib import Path

import requests

from workspace.backends.base import CommandResult
from workspace.backends.files import CheckoutFiles

URL = "http://executor:8000"


def check_executor(token: str) -> None:
    """До получения первой задачи проверяем связь, токен и доступ к Docker."""
    with requests.Session() as client:
        client.trust_env = False
        try:
            response = client.get(f"{URL}/ready", headers={"Authorization": f"Bearer {token}"},
                                  timeout=5, allow_redirects=False)
        except requests.RequestException as error:
            raise RuntimeError("Executor недоступен. Проверьте docker compose logs executor.") from error
        if response.status_code != 200:
            raise RuntimeError(f"Executor не готов (HTTP {response.status_code}). Проверьте секрет и Docker.")


class DockerBackend(CheckoutFiles):
    """Файлы доступны воркеру, команды выполняются только через Executor."""

    def __init__(self, root: Path, token: str):
        super().__init__(root)
        path = self._root.relative_to("/app/repos").as_posix()
        self.client = requests.Session()
        self.client.trust_env = False
        self.client.headers["Authorization"] = f"Bearer {token}"
        try:
            self.key = self._request("POST", "", {"path": path})["id"]
        except Exception:
            self.client.close()
            raise

    @property
    def working_dir(self) -> str:
        return "/workspace"

    def _request(self, method, suffix, data=None):
        url = URL + "/workspaces" + suffix
        try:
            with self.client.request(method, url, json=data, timeout=(5, 140),
                                     allow_redirects=False) as response:
                if response.status_code == 504:
                    raise TimeoutError("Timeout (120s)")
                if not 200 <= response.status_code < 300:
                    raise OSError(f"Executor: HTTP {response.status_code}")
                return response.json() if response.content else {}
        except requests.RequestException as error:
            raise OSError("Ошибка связи с Executor") from error

    def run(self, command: str) -> CommandResult:
        result = self._request("POST", f"/{self.key}/exec", {"command": command})
        return CommandResult(**result)

    def close(self) -> None:
        try:
            self._request("DELETE", f"/{self.key}")
        finally:
            self.client.close()
