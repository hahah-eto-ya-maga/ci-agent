import logging

from models.task import Task
from storage.database import Database, DatabaseError, DatabaseTimeout
from storage.task_logging import SecretFormatter


class EventEmitter:
    """Записывает ограниченные по размеру события одного запуска."""

    def __init__(self, db: Database, task: Task, *, executor_token: str = ""):
        self.db = db
        self.task = task
        self.formatter = SecretFormatter(executor_token)

    def _clean(self, value):
        if isinstance(value, dict):
            return {key: self._clean(item) for key, item in value.items()}
        if isinstance(value, str):
            text = self.formatter.redact(value).replace("\x00", "")
            text = text.encode("utf-8", "replace").decode()
            return text if len(text) <= 4000 else text[:4000] + "… [сокращено]"
        return value

    def __call__(self, event_type: str, **data) -> None:
        try:
            self.db.add_event(self.task, event_type, self._clean(data))
        except (DatabaseError, DatabaseTimeout):
            logging.getLogger(__name__).warning(
                "Не удалось записать событие %s задания %s", event_type, self.task["id"],
            )
