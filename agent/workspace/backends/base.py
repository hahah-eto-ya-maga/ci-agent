from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


class WorkspaceBackend(Protocol):
    """Среда одного запуска. Файлы и команды могут поддерживаться независимо."""

    @property
    def working_dir(self) -> str: ...

    def close(self) -> None: ...


@runtime_checkable
class SupportsFilesystem(Protocol):
    def resolve_write_path(self, path: str) -> str:
        """Проверить границы среды и ссылки, вернуть путь от корня с разделителем /."""
        ...

    def read_bytes(self, path: str) -> bytes: ...

    def write_bytes(self, path: str, data: bytes) -> None: ...

    def glob(self, pattern: str) -> list[str]: ...


@runtime_checkable
class SupportsCommands(Protocol):
    def run(self, command: str) -> CommandResult: ...
