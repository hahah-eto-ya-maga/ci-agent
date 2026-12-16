from workspace import Workspace


def permission_hook(workspace: Workspace, name: str, args: dict) -> str | None:
    if name not in ("write_file", "edit_file"):
        return None
    try:
        workspace.check_write(args["path"])
    except (OSError, ValueError, RuntimeError) as error:
        return f"Error: {error}"
    return None
