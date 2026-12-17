"""Опрос GitHub Actions для новых падений и опубликованных исправлений."""
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime

import requests

from config import PollerConfig
from github.client import GitHubClient, GitHubError
from github.pull_request import ensure_fix_pr, should_retry_pr
from storage.database import Database, DatabaseError, DatabaseTimeout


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
        "workflow_run": {key: run.get(key) for key in
                         ("id", "run_attempt", "head_sha", "head_branch", "conclusion",
                          "actor", "triggering_actor", "head_repository", "event")},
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
    if result.get("status") not in {"queued", "duplicate", "ignored"}:
        raise ValueError("Unexpected webhook response")
    logging.info("run=%s attempt=%s status=%s task=%s", run["id"], run["run_attempt"],
                 result["status"], result.get("task_id"))


def check_pending_fixes(github: GitHubClient, db: Database, repository: str, *, draft_pr: bool = False):
    for task in db.pending_fixes(repository):
        try:
            run_id = task["fix_run_id"]
            if run_id is None:
                run = github.find_fix_run(repository, task["run_id"], task["fix_branch"],
                                          task["fix_commit_sha"])
            else:
                run = github.get_workflow_run(repository, run_id)
            if (not run or run["head_sha"] != task["fix_commit_sha"]
                    or run["head_branch"] != task["fix_branch"]):
                continue
            conclusion = run["conclusion"] if run["status"] == "completed" else None
            if draft_pr and conclusion == "success":
                try:
                    pr = ensure_fix_pr(github, task, run["id"])
                except (GitHubError, KeyError, ValueError) as error:
                    logging.warning("PR failed for task %s: %s", task["id"], error)
                    pr = {"status": "error"}
                retry = should_retry_pr(pr, task["pr_failures"])
                db.record_ci_run(task, run["id"], None if retry else conclusion, pr=pr)
                logging.info("task=%s PR=%s", task["id"], pr)
            elif run_id is None or conclusion:
                db.record_ci_run(task, run["id"], conclusion)
                logging.info("task=%s fix_run=%s CI=%s", task["id"], run["id"], conclusion or run["status"])
        except (GitHubError, ValueError, KeyError, DatabaseError, DatabaseTimeout) as error:
            logging.warning("CI check failed for task %s: %s", task["id"], error)


def poll_once(github, db, config, seen):
    current = {}
    for row in db.repositories():
        repo, since = row["name"], row["enabled_since"]
        if row["status"] == "enabled":
            key = (repo, since)
            known = current[key] = seen.get(key, set())
            try:
                runs = github.recent_failed_runs(repo)
                known.intersection_update((r["id"], r["run_attempt"]) for r in runs)
                for run in reversed(runs):
                    attempt = (run["id"], run["run_attempt"])
                    if attempt in known or not trusted_failure(run, repo, row["actor"]):
                        continue
                    if since and datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00")) < since:
                        continue
                    deliver(repo, run, config.secret)
                    known.add(attempt)
            except (GitHubError, requests.RequestException, ValueError, KeyError) as error:
                logging.warning("Actions poll failed for %s: %s", repo, error)
        # Уже опубликованные исправления доводим до результата даже при паузе.
        check_pending_fixes(github, db, repo, draft_pr=repo == config.draft_repository)
    return current


def main():
    logging.basicConfig(level=logging.INFO)
    config = PollerConfig.from_env()
    github = GitHubClient(token=config.github_token)
    db = Database()
    seen = {}
    try:
        if config.repository:
            db.seed_repository(config.repository, config.actor)
        while True:
            try:
                seen = poll_once(github, db, config, seen)
            except (DatabaseError, DatabaseTimeout) as error:
                logging.warning("Cannot poll repositories: %s", error)
            time.sleep(30)
    finally:
        db.close()
        github.close()


if __name__ == "__main__":
    main()
