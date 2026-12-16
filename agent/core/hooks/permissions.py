from pathlib import Path

from core.paths import is_protected
from core.tools.files import safe_path


def permission_hook(workdir: Path, rules: tuple[str, ...], name: str, args: dict) -> str | None:
    if name not in ("write_file", "edit_file"):
        return None
    path = args["path"]
    try:
        target = safe_path(workdir, path)
        relative = target.relative_to(workdir).as_posix()
        if is_protected(relative, rules):
            return f"Error: Protected path: {relative}. Choose a different source file."
        # Не разрешаем менять файл через ссылку или общее имя inode.
        if (workdir / path).absolute() != target or (target.exists() and target.stat().st_nlink > 1):
            return "Error: Writes through links or non-canonical paths are disabled."
    except (OSError, ValueError, RuntimeError) as error:
        return f"Error: {error}"
    return None
