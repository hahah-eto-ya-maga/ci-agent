"""Чтение файлов, которые Compose выдаёт конкретному сервису."""
from pathlib import Path


DIRECTORY = Path("/run/secrets")


def read_secret(name: str, *, optional: bool = False) -> str | None:
    path = DIRECTORY / name
    try:
        value = path.read_text(encoding="utf-8").rstrip("\r\n")
    except FileNotFoundError:
        if optional:
            return None
        raise ValueError(f"Отсутствует секрет {path}") from None
    if not value.strip():
        if optional:
            return None
        raise ValueError(f"Пустой секрет {path}")
    return value
