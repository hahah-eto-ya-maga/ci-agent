import json
import os
import time
from pathlib import Path

import httpx


class ClientError(Exception):
    pass


def api(url: str, *, admin: bool = False) -> httpx.Client:
    target = httpx.URL(url)
    if target.scheme not in ("http", "https") or not target.host:
        raise ClientError("Укажите URL сервера с http:// или https://")
    local = target.host in {"localhost", "127.0.0.1", "::1"}
    if not local and target.scheme != "https":
        raise ClientError("Для удалённого сервера нужен HTTPS")
    token = os.getenv("CI_AGENT_ADMIN_TOKEN") if admin else os.getenv("CI_AGENT_TOKEN")
    path = Path.home() / ".ci-agent" / ("admin-token" if admin else "token")
    if not token and local and target.port == 8080 and path.is_file():
        token = path.read_text(encoding="utf-8").strip()
    if admin and not token:
        raise ClientError("Для изменения подключений задайте CI_AGENT_ADMIN_TOKEN")
    token = token or os.getenv("CI_AGENT_ADMIN_TOKEN")
    if not token:
        raise ClientError("Для доступа к истории задайте CI_AGENT_TOKEN")
    return httpx.Client(base_url=url + "/", headers={"Authorization": f"Bearer {token}"},
                        timeout=15, trust_env=not local)


def check_response(response: httpx.Response) -> None:
    errors = {
        401: "Проверьте CI_AGENT_TOKEN",
        404: "Задача или маршрут не найдены",
        429: "Слишком много открытых потоков",
        503: "API истории отключён или недоступен",
    }
    if not response.is_success:
        raise ClientError(errors.get(response.status_code, f"HTTP {response.status_code}"))


def get_json(client: httpx.Client, path: str) -> dict:
    response = client.get(path)
    check_response(response)
    return response.json()


def follow(client: httpx.Client, path: str, after: int):
    retries = 0
    while True:
        try:
            headers = {"Accept": "text/event-stream", "Last-Event-ID": str(after)}
            with client.stream("GET", path, headers=headers) as response:
                check_response(response)
                if not response.headers.get("content-type", "").startswith("text/event-stream"):
                    raise ClientError("Сервер не открыл поток событий")
                for line in response.iter_lines():
                    if line == "event: end":
                        return
                    if line == "event: error":
                        break
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        if event["id"] > after:
                            after = event["id"]
                            retries = 0
                            yield event
        except httpx.TransportError:
            pass
        retries += 1
        if retries > 3:
            raise ClientError("Соединение прервано. Откройте watch повторно.")
        time.sleep(retries)


def check_health(url: str) -> str:
    """Вернуть пустую строку при успехе или причину ошибки."""
    try:
        response = httpx.get(f"{url}/health", timeout=5)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        return f"HTTP {exc.response.status_code}"
    except httpx.TimeoutException:
        return "Сервер не ответил за 5 секунд"
    except (httpx.InvalidURL, httpx.UnsupportedProtocol):
        return "Укажите адрес с http:// или https://"
    except httpx.RequestError:
        return "Не удалось подключиться к серверу"
    except ValueError:
        return "Сервер вернул некорректный JSON"

    if not isinstance(data, dict) or data.get("status") != "ok":
        return "Неожиданный ответ /health"
    return ""
