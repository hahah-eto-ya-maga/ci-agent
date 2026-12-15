import httpx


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
