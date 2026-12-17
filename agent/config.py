"""Настройки процессов агента. Каждый процесс читает только свои параметры."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from core.paths import parse_protected_paths


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Не задана переменная {name}")
    return value


def publish_repository() -> str:
    return os.getenv("PUBLISH_REPOSITORY", "").strip().lower()


@dataclass(frozen=True)
class WorkerConfig:
    model: str
    api_key: str = field(repr=False)
    base_url: str | None = None
    github_token: str | None = field(default=None, repr=False)
    publish_repository: str = ""
    protected_paths: tuple[str, ...] = field(default_factory=parse_protected_paths)

    @classmethod
    def from_env(cls):
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        return cls(
            model=required("MODEL_ID"),
            api_key=required("OPENAI_API_KEY"),
            base_url=os.getenv("OPENAI_BASE_URL"),
            github_token=os.getenv("GITHUB_TOKEN"),
            publish_repository=publish_repository(),
            protected_paths=parse_protected_paths(os.getenv("PROTECTED_PATHS", "")),
        )


@dataclass(frozen=True)
class PollerConfig:
    repository: str
    actor: str
    secret: bytes = field(repr=False)
    github_token: str = field(repr=False)
    draft_repository: str

    @classmethod
    def from_env(cls):
        repository = os.getenv("POLL_REPOSITORY", "").strip().lower()
        return cls(
            repository=repository,
            actor=required("POLL_ACTOR").lower() if repository else "",
            secret=required("GITHUB_WEBHOOK_SECRET").encode(),
            github_token=required("GITHUB_TOKEN"),
            draft_repository=publish_repository() if os.getenv("CREATE_DRAFT_PR", "").lower() == "true" else "",
        )
