import re

from workspace import Workspace
from workspace.backends.base import CommandResult


def execute(workspace: Workspace, command: str) -> CommandResult:
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Expected a non-empty command")
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        raise ValueError("Dangerous command blocked")
    return workspace.run(command)


def run_tests(workspace: Workspace, command: str) -> CommandResult:
    result = execute(workspace, command)
    # Некоторые раннеры возвращают 0 даже при пустом наборе тестов.
    empty = r"^\s*(?:Ran 0 tests?\b|no tests (?:ran|found)\b)"
    if not result.exit_code and re.search(empty, result.stdout + "\n" + result.stderr, re.I | re.M):
        raise ValueError("Тесты не найдены")
    return result


def format_result(result: CommandResult) -> str:
    out = f"Код завершения: {result.exit_code}\n{result.stdout}{result.stderr}".strip()
    return out[:50000]


def run_bash(workspace: Workspace, command: str) -> str:
    return format_result(execute(workspace, command))
