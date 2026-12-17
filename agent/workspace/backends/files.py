import glob
from pathlib import Path


class CheckoutFiles:
    """Операции с рабочей копией на диске воркера."""

    def __init__(self, root: Path):
        self._root = root.resolve(strict=True)
        if not self._root.is_dir():
            raise NotADirectoryError(self._root)

    @property
    def working_dir(self) -> str:
        return str(self._root)

    def _relative(self, path: str) -> str:
        if Path(path).is_absolute():
            return str(Path(path).relative_to(self.working_dir))
        return path

    def _resolve(self, path: str) -> Path:
        path = self._relative(path)
        target = (self._root / path).resolve()
        if not target.is_relative_to(self._root):
            raise ValueError(f"Path escapes workspace: {path}")
        return target

    def _write_target(self, path: str) -> Path:
        path = self._relative(path)
        target = self._resolve(path)
        if (self._root / path).absolute() != target or (target.exists() and target.stat().st_nlink > 1):
            raise PermissionError("Writes through links or non-canonical paths are disabled.")
        return target

    def resolve_write_path(self, path: str) -> str:
        return self._write_target(path).relative_to(self._root).as_posix()

    def read_bytes(self, path: str) -> bytes:
        return self._resolve(path).read_bytes()

    def write_bytes(self, path: str, data: bytes) -> None:
        target = self._write_target(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def glob(self, pattern: str) -> list[str]:
        pattern = self._relative(pattern)
        if ".." in Path(pattern).parts:
            raise ValueError("Parent paths are not allowed in glob patterns")
        return [
            match for match in glob.iglob(pattern, root_dir=self._root, recursive=True)
            if (self._root / match).resolve().is_relative_to(self._root)
        ]
