import re


def fix_branch_name(source: str, run_id: int, attempt: int) -> str:
    slug = re.sub(r"[^\w-]+", "-", source)[:48].strip("-") or "branch"
    return f"ci-agent/{slug}-fix-{run_id}-{attempt}"


def valid_fix_branch(branch: str) -> bool:
    return bool(re.fullmatch(r"ci-agent/[\w-]{1,48}-fix-[0-9]+-[0-9]+", branch))
