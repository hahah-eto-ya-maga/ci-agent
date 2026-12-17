import logging
import sys
from pathlib import Path

from openai import OpenAI

from config import WorkerConfig
from github.client import GitHubClient
from storage.database import Database
from storage.task_logging import SecretFormatter
from worker import worker_loop
from workspace.backends.docker import check_executor
from workspace.loader import RepositoryLoader


def main():
    config = WorkerConfig.from_env()
    if config.workspace_backend == "docker":
        check_executor(config.executor_token)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(SecretFormatter(config.executor_token))
    logging.basicConfig(level=logging.INFO, handlers=[console])
    with OpenAI(base_url=config.base_url, api_key=config.api_key) as client:
        db = Database()
        github = GitHubClient(token=config.github_token)
        loader = RepositoryLoader(repos_dir=Path("repos"), github=github)
        try:
            worker_loop(db=db, client=client, config=config, loader=loader, github=github)
        except KeyboardInterrupt:
            pass
        finally:
            github.close()
            db.close()


if __name__ == "__main__":
    main()
