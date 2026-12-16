from fnmatch import fnmatchcase
from pathlib import PurePosixPath


DEFAULT_PROTECTED_PATHS = ".github/,.env,.env.*,tests/,test_*.py,*_test.py,.gitignore,.dockerignore,.gitattributes,.gitmodules"


def parse_protected_paths(value: str = "") -> tuple[str, ...]:
    entries = [item.strip() for item in value.split(",") if item.strip()]
    rules = [".git", "ci.log"]
    for entry in entries or DEFAULT_PROTECTED_PATHS.split(","):
        path = PurePosixPath(entry.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError(f"Недопустимый путь в PROTECTED_PATHS: {entry}")
        rules.append(path.as_posix())
    return tuple(dict.fromkeys(rules))


def is_protected(relative_path: str, rules: tuple[str, ...]) -> bool:
    """Имена совпадают на любой глубине, составные пути — от корня репозитория."""
    parts = PurePosixPath(relative_path.replace("\\", "/")).parts
    for rule in rules:
        if "/" not in rule:
            if any(fnmatchcase(part, rule) for part in parts):
                return True
        else:
            pattern = rule.split("/")
            if len(pattern) <= len(parts) and all(fnmatchcase(p, r) for p, r in zip(parts, pattern)):
                return True
    return False
