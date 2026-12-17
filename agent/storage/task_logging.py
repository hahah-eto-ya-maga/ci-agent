import logging
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from service_secrets import read_secret


class SecretFormatter(logging.Formatter):
    converter = time.gmtime

    def __init__(self, executor_token: str = ""):
        super().__init__(
            "%(asctime)s.%(msecs)03dZ %(levelname)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        self.secrets = tuple(filter(None, [
            executor_token,
            *(read_secret(name, optional=True) for name in (
                "github_token", "openai_base_url", "openai_api_key", "github_webhook_secret", "postgres_password",
            )),
        ]))

    def format(self, record: logging.LogRecord) -> str:
        return self.redact(super().format(record))

    def redact(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text


@contextmanager
def task_logging(directory: Path, attempt: int = 1, *, executor_token: str = ""):
    """Отдельный файл на запуск задания, с копией вывода в stdout контейнера."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_id = f"attempt-{attempt}_{stamp}_{uuid4().hex[:8]}"
    path = directory / f"{run_id}.log"

    # Локальный logger не меняет обработчики других сессий и не остаётся
    # в глобальном реестре logging после завершения задания.
    logger = logging.Logger(f"task.{run_id}", level=logging.INFO)
    logger.propagate = False
    file_handler = logging.FileHandler(path, mode="x", encoding="utf-8")
    console_handler = logging.StreamHandler(sys.stdout)
    formatter = SecretFormatter(executor_token)
    for handler in (file_handler, console_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        yield logger
    finally:
        for handler in (file_handler, console_handler):
            logger.removeHandler(handler)
            handler.close()
