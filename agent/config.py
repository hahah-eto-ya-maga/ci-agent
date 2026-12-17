"""Настройки процессов агента. Каждый процесс читает только свои параметры."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from core.paths import parse_protected_paths
from service_secrets import read_secret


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
    base_url: str | None = field(default=None, repr=False)
    github_token: str | None = field(default=None, repr=False)
    publish_repository: str = ""
    protected_paths: tuple[str, ...] = field(default_factory=parse_protected_paths)
    workspace_backend: str = "local"
    executor_token: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        enabled = os.getenv("EXECUTOR_ENABLED", "0")
        if enabled not in ("0", "1"):
            raise ValueError("EXECUTOR_ENABLED должен быть 0 или 1")
        backend = "docker" if enabled == "1" else "local"
        return cls(
            workspace_backend=backend,
            executor_token=read_secret("executor_token") if backend == "docker" else "",
            model=required("MODEL_ID"),
            api_key=read_secret("openai_api_key"),
            base_url=read_secret("openai_base_url", optional=True) or "https://api.openai.com/v1",
            github_token=read_secret("github_token", optional=True),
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
            secret=read_secret("github_webhook_secret").encode(),
            github_token=read_secret("github_token"),
            draft_repository=publish_repository() if os.getenv("CREATE_DRAFT_PR", "").lower() == "true" else "",
        )
