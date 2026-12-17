import logging
import time
from functools import partial

from openai import OpenAI

from config import WorkerConfig
from core.session import AgentSession
from github.client import GitHubClient
from models.task import Task
from storage.database import Database, DatabaseError, DatabaseTimeout
from storage.events import EventEmitter
from workspace.publisher import PublicationError, PublishedFix, publish_fix
from workspace.loader import RepositoryLoader
from workspace import Workspace
from workspace.backends.local import LocalBackend
from workspace.backends.docker import DockerBackend
from storage.task_logging import task_logging


logger = logging.getLogger(__name__)


class Superseded(Exception):
    """Ветка уже указывает на другой коммит."""


def run_task(
    task: Task, db: Database, client: OpenAI, config: WorkerConfig,
    loader: RepositoryLoader, github: GitHubClient, task_logger: logging.Logger,
) -> tuple[str, PublishedFix | None]:
    branch = task.get("branch")
    last_checked = None

    def check_head():
        if branch and github.branch_head(task["repository"], branch) != task["commit_sha"]:
            raise Superseded

    def check_active():
        nonlocal last_checked
        if not branch:
            return
        competing = db.latest_competing_task(task)
        if competing is not None and competing != last_checked:
            # Новый вебхук может относиться к старому коммиту. Сверяем SHA с GitHub.
            check_head()
            last_checked = competing

    check_head()
    emit = EventEmitter(db, task, executor_token=config.executor_token)
    emit("workspace_preparing")
    checkout = loader.prepare(task, emit=emit)
    backend = (partial(DockerBackend, token=config.executor_token)
               if config.workspace_backend == "docker" else LocalBackend)
    with Workspace(backend(checkout), protected_paths=config.protected_paths) as workspace:
        emit("workspace_ready")
        task_logger.info("Код и логи CI подготовлены: %s", workspace.working_dir)
        session = AgentSession(
            client=client, model=config.model, workspace=workspace, logger=task_logger,
            check_active=check_active, emit=emit,
        )
        result = session.submit(
            f"Исправь падение CI в {task['repository']}. "
            f"Код находится в {workspace.working_dir}. Логи находятся в ci.log. "
            "Изучи ci.log, workflow и конфигурацию проекта. Определи, какие тесты "
            "воспроизводят падение, и исправь код. После последней правки обязательно "
            "вызови run_tests с командой проверок из корня проекта (несколько через &&). "
            "Если запустить тесты невозможно, объясни причину. Не делай commit или push."
        )
    check_head()
    published = None
    if task["repository"].lower() == config.publish_repository:
        try:
            published = publish_fix(github, task, checkout, config.protected_paths, check_head, emit,
                                    test_command=session.test_command, backend=backend)
        except PublicationError as exc:
            emit("publication_failed", reason=str(exc))
            raise
        task_logger.info("Исправление опубликовано %s", published)
        result += f"\n\n{published.branch} · {published.url}"
    task_logger.info("Сессия задания %s завершена", task["id"])
    return result, published


def process_task(
    task: Task, db: Database, client: OpenAI, config: WorkerConfig,
    loader: RepositoryLoader, github: GitHubClient,
):
    try:
        log_dir = loader.logs_path(task["repository"], task["id"])
        with task_logging(log_dir, attempt=task.get("attempts", 1),
                          executor_token=config.executor_token) as task_logger:
            task_logger.info(
                "Начало задания %s: repository=%s commit=%s CI run=%s attempt=%s",
                task["id"], task["repository"], task["commit_sha"],
                task.get("run_id"), task.get("run_attempt"),
            )
            try:
                result, published = run_task(task, db, client, config, loader, github, task_logger)
            except Superseded:
                task_logger.info("Задание %s устарело", task["id"])
                raise
            except Exception:
                task_logger.exception("Ошибка задания %s", task["id"])
                raise
    except Superseded:
        db.finish_task(task, "superseded")
    except KeyboardInterrupt:
        db.finish_task(task, "failed", error="Воркер остановлен")
        raise
    except Exception as exc:
        logger.error("Ошибка задания %s: %s", task["id"], type(exc).__name__)
        db.finish_task(task, "failed", error=type(exc).__name__)
    else:
        if published:
            db.wait_for_ci(task, published.branch, published.sha, result)
        else:
            db.finish_task(task, "completed", result=result)


def worker_loop(
    db: Database, client: OpenAI, config: WorkerConfig,
    loader: RepositoryLoader, github: GitHubClient,
):
    while True:
        try:
            task = db.claim_next_task()
            if task is None:
                time.sleep(2)
                continue
            process_task(task, db, client, config, loader, github)
        except (DatabaseError, DatabaseTimeout) as error:
            logger.error("Ошибка PostgreSQL: %s", error)
            time.sleep(5)
