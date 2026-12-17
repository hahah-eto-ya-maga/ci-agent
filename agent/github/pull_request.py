from github.branches import fix_branch_name
from github.client import GitHubClient
from models.task import PendingFix, PullRequestResult


MAX_PR_ATTEMPTS = 3


def should_retry_pr(result: PullRequestResult, previous_failures: int) -> bool:
    return result["status"] == "error" and previous_failures + 1 < MAX_PR_ATTEMPTS


def ensure_fix_pr(github: GitHubClient, task: PendingFix, run_id: int) -> PullRequestResult:
    repo, base, head = task["repository"], task["branch"], task["fix_branch"]
    # При обновлении в waiting_ci могут оставаться ветки со старым именем.
    legacy = f"ci-agent/fix-{task['run_id']}-{task['run_attempt']}"
    if not base or head not in (legacy, fix_branch_name(base, task["run_id"], task["run_attempt"])):
        return {"status": "skipped", "reason": "Некорректная пара веток"}
    existing = github.find_pull_request(repo, head, base)
    if existing:
        return {"status": "existing", "url": existing["html_url"]}
    if github.branch_head(repo, base) != task["commit_sha"]:
        return {"status": "skipped", "reason": "Исходная ветка изменилась"}
    if github.branch_head(repo, head) != task["fix_commit_sha"]:
        return {"status": "skipped", "reason": "Ветка исправления изменилась после проверки"}

    url = f"https://github.com/{repo}"
    original = f"{url}/actions/runs/{task['run_id']}/attempts/{task['run_attempt']}"
    body = (
        f"CI Agent prepared a fix for [failed workflow run #{task['run_id']}]({original}).\n\n"
        f"- Original commit: {task['commit_sha']}\n"
        f"- Tested commit: {task['fix_commit_sha']}\n"
        "- Local checks passed on the prepared snapshot.\n"
        f"- [Repeat workflow run #{run_id}]({url}/actions/runs/{run_id}) passed.\n\n"
        "Please review the changes before merging."
    )
    pr = github.create_pull_request(
        repo, title=f"Fix CI failure in workflow run #{task['run_id']}",
        head=head, base=base, body=body, draft=True,
    )
    return {"status": "created", "url": pr["html_url"]}
