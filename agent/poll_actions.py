"""Локальная доставка событий Actions, когда у сервера нет публичного URL."""
import hashlib
import hmac
import json
import logging
import os
import time

import requests

from services.database import Database, DatabaseError, DatabaseTimeout
from services.github_client import GitHubClient, GitHubError


def trusted_failure(run: dict, repository: str, actor: str) -> bool:
    return (
        run.get("status") == "completed" and run.get("conclusion") == "failure"
        and run.get("event") in ("push", "workflow_dispatch")
        and (run.get("head_repository") or {}).get("full_name", "").lower() == repository
        and (run.get("actor") or {}).get("login", "").lower() == actor
        and (run.get("triggering_actor") or run["actor"]).get("login", "").lower() == actor
        and bool(run.get("head_branch"))
        and not run["head_branch"].startswith("ci-agent/fix-")
    )


def deliver(repository: str, run: dict, secret: bytes):
    payload = {
        "action": "completed", "repository": {"full_name": repository},
        "workflow_run": {key: run[key] for key in
                         ("id", "run_attempt", "head_sha", "head_branch", "conclusion")},
    }
    body = json.dumps(payload).encode()
    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
    response = requests.post(
        "http://nginx/webhook", data=body, timeout=12, allow_redirects=False,
        headers={"Content-Type": "application/json", "X-GitHub-Event": "workflow_run",
                 "X-Hub-Signature-256": "sha256=" + signature},
    )
    response.raise_for_status()
    result = response.json()
    if result.get("status") not in {"queued", "duplicate"}:
        raise ValueError("Unexpected webhook response")
    logging.info("run=%s attempt=%s status=%s task=%s", run["id"], run["run_attempt"],
                 result["status"], result.get("task_id"))


def check_pending_fixes(github: GitHubClient, db: Database, repository: str):
    for task in db.pending_fixes(repository):
        try:
            run_id = task["fix_run_id"]
            if run_id is None:
                run = github.find_fix_run(repository, task["run_id"], task["fix_branch"],
                                          task["fix_commit_sha"])
            else:
                run = github.get_workflow_run(repository, run_id)
            if not run or run["head_sha"] != task["fix_commit_sha"] or run["head_branch"] != task["fix_branch"]:
                continue
            conclusion = run["conclusion"] if run["status"] == "completed" else None
            if run_id is None or conclusion:
                db.record_ci_run(task, run["id"], conclusion)
                logging.info("task=%s fix_run=%s CI=%s", task["id"], run["id"], conclusion or run["status"])
        except (GitHubError, ValueError, KeyError, DatabaseError, DatabaseTimeout) as error:
            logging.warning("CI check failed for task %s: %s", task["id"], error)


def main():
    logging.basicConfig(level=logging.INFO)
    repository = os.environ["POLL_REPOSITORY"].lower()
    actor = os.environ["POLL_ACTOR"].lower()
    secret = os.environ["GITHUB_WEBHOOK_SECRET"].encode()
    if not repository or not actor or not secret or not os.environ["GITHUB_TOKEN"]:
        raise SystemExit("Set POLL_REPOSITORY, POLL_ACTOR, GITHUB_TOKEN and GITHUB_WEBHOOK_SECRET")
    github = GitHubClient(token=os.environ["GITHUB_TOKEN"])
    db = Database()
    seen = set()
    logging.info("Tracking %s for %s", repository, actor)
    try:
        while True:
            try:
                runs = github.recent_failed_runs(repository)
                seen.intersection_update((r["id"], r["run_attempt"]) for r in runs)
                for run in reversed(runs):
                    key = (run["id"], run["run_attempt"])
                    if key not in seen and trusted_failure(run, repository, actor):
                        deliver(repository, run, secret)
                        seen.add(key)
            except (GitHubError, requests.RequestException, ValueError, KeyError) as error:
                logging.warning("Actions poll failed: %s", error)
            try:
                check_pending_fixes(github, db, repository)
            except (DatabaseError, DatabaseTimeout) as error:
                logging.warning("Cannot load pending fixes: %s", error)
            time.sleep(30)
    finally:
        db.close()
        github.close()


if __name__ == "__main__":
    main()
