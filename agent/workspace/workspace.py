from typing import Self

from core.paths import is_protected, parse_protected_paths
from workspace.backends.base import CommandResult, SupportsCommands, SupportsFilesystem, WorkspaceBackend


class Workspace:
    """Общие правила для всех сред, доступных инструментам агента."""

    def __init__(self, backend: WorkspaceBackend, *, protected_paths: tuple[str, ...] | None = None):
        self._backend = backend
        self.protected_paths = protected_paths or parse_protected_paths()
        self._closed = False

    def __enter__(self) -> Self:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._backend.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Workspace is closed")

    @property
    def working_dir(self) -> str:
        return self._backend.working_dir

    @property
    def _filesystem(self) -> SupportsFilesystem:
        self._ensure_open()
        if not isinstance(self._backend, SupportsFilesystem):
            raise RuntimeError("Workspace does not support file operations")
        return self._backend

    def check_write(self, path: str) -> str:
        relative = self._filesystem.resolve_write_path(path)
        if is_protected(relative, self.protected_paths):
            raise PermissionError(f"Protected path: {relative}. Choose a different source file.")
        return relative

    def read_text(self, path: str) -> str:
        return self._filesystem.read_bytes(path).decode("utf-8")

    def write_text(self, path: str, content: str) -> None:
        # Проверяем и при прямом вызове, даже если хук сессии не запускался.
        relative = self.check_write(path)
        self._filesystem.write_bytes(relative, content.encode("utf-8"))

    def glob(self, pattern: str) -> list[str]:
        return sorted(set(self._filesystem.glob(pattern)))

    def run(self, command: str) -> CommandResult:
        self._ensure_open()
        if not isinstance(self._backend, SupportsCommands):
            raise RuntimeError("Workspace does not support commands")
        return self._backend.run(command)
