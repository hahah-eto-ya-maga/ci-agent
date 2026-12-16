from workspace import Workspace


def run_read(workspace: Workspace, path: str, limit: int | None = None) -> str:
    lines = workspace.read_text(path).splitlines()
    if limit and limit < len(lines):
        lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
    return "\n".join(lines)


def run_write(workspace: Workspace, path: str, content: str) -> str:
    workspace.write_text(path, content)
    return f"Wrote {len(content.encode('utf-8'))} bytes to {path}"


def run_edit(workspace: Workspace, path: str, old_text: str, new_text: str) -> str:
    text = workspace.read_text(path)
    if old_text not in text:
        return f"Error: text not found in {path}"
    workspace.write_text(path, text.replace(old_text, new_text, 1))
    return f"Edited {path}"


def run_glob(workspace: Workspace, pattern: str) -> str:
    matches = workspace.glob(pattern)
    shown = matches[:200]
    if len(matches) > 200:
        shown.append("... (more matches omitted; narrow the pattern)")
    return "\n".join(shown) if shown else "(no matches)"
