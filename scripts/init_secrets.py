"""Подготовить Compose Secrets без вывода секретов и без замены существующих ключей."""
import os
import re
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile


EXTERNAL = {"openai_api_key", "github_token", "openai_base_url"}
NAMES = EXTERNAL | {"github_webhook_secret", "postgres_password", "ci_agent_token",
                    "ci_agent_admin_token", "executor_token"}


def initialize(root: Path) -> None:
    directory = root / ".secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or (os.name == "posix" and directory.stat().st_mode & 0o077):
        raise PermissionError("Закройте доступ других пользователей к .secrets (chmod 700).")

    env = root / ".env"
    original = env.read_bytes() if env.exists() else b""
    settings = []
    values = {}
    for line in original.decode("utf-8-sig").splitlines(keepends=True):
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Z_]+)\s*=(.*)", line.rstrip("\r\n"))
        if not match or match[1].lower() not in NAMES:
            settings.append(line)
            continue
        name, value = match[1].lower(), match[2].strip()
        if name in values or value.startswith(("'", '"')) or "$" in value or " #" in value:
            raise ValueError(f"{name}: перенесите сложное значение в .secrets вручную")
        values[name] = value

    for name in sorted(NAMES):
        path = directory / name
        if path.is_symlink():
            raise ValueError(f"{name}: файл не должен быть ссылкой")
        if path.exists():
            if name in values and path.read_text(encoding="utf-8").rstrip("\r\n") != values[name]:
                raise ValueError(f"{name}: разные значения в .env и .secrets")
            continue
        value = values.get(name)
        if value is None:
            value = "" if name in EXTERNAL else secrets.token_hex(32)
        with path.open("x", encoding="utf-8") as output:
            output.write(value)
        # UID контейнера отличается от владельца закрытого каталога на хосте.
        if os.name == "posix":
            path.chmod(0o644)

    if values:
        # Заменяем .env только после проверки всех перенесённых значений.
        for name, value in values.items():
            if (directory / name).read_text(encoding="utf-8").rstrip("\r\n") != value:
                raise ValueError(f"Ошибка записи {name}")
        if env.read_bytes() != original:
            raise RuntimeError(".env изменился во время переноса")
        with NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write("".join(settings).encode("utf-8"))
        os.replace(tmp.name, env)


if __name__ == "__main__":
    initialize(Path(__file__).resolve().parents[1])
    print("Compose Secrets подготовлены. Проверьте .secrets/openai_api_key и .secrets/github_token.")
