from datetime import datetime
from typing import Literal, TypedDict

TaskStatus = Literal["queued", "running", "waiting_ci", "completed", "succeeded", "failed", "superseded"]


class Task(TypedDict):
    id: int
    repository: str
    run_id: int
    run_attempt: int
    commit_sha: str
    branch: str | None
    fix_commit_sha: str | None
    fix_branch: str | None
    fix_run_id: int | None
    status: TaskStatus
    attempts: int
    result: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
