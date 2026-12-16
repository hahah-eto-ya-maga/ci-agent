from workspace import Workspace


def run_bash(workspace: Workspace, command: str) -> str:
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        return "Error: Dangerous command blocked"
    result = workspace.run(command)
    out = f"Код завершения: {result.exit_code}\n{result.stdout}{result.stderr}".strip()
    return out[:50000]
