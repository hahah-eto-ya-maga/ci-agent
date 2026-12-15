import re
from datetime import datetime

import httpx
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ci_agent.client import ClientError, api, follow, get_json


LABELS = {
    "task_queued": "Задача в очереди",
    "task_started": "Воркер забрал задачу",
    "workspace_preparing": "Подготовка рабочей папки…",
    "checkout_ready": "Код нужного коммита готов",
    "ci_logs_downloading": "Загрузка логов CI…",
    "workspace_ready": "Код и логи CI готовы",
    "model_requested": "Ожидание ответа модели…",
    "task_completed": "Сессия завершена",
    "task_succeeded": "Проверки пройдены",
    "task_failed": "Ошибка задания",
    "task_superseded": "Коммит устарел",
}


def clean(value: str) -> str:
    # Внешний вывод не должен управлять терминалом или разметкой Rich.
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value)


def error_summary(output: str) -> str:
    lines = [line.strip() for line in clean(output).splitlines() if line.strip()]
    for pattern in (r"\b\w+(Error|Exception):", r"\b(error|failed|fail)[: ]"):
        for line in lines:
            if re.search(pattern, line, re.I):
                return line[:240]
    return lines[-1][:240] if lines else "Инструмент завершился с ошибкой"


class Timeline:
    """Общее оформление сохранённой истории и входящих событий SSE."""

    def __init__(self, console: Console, verbose: bool):
        self.console = console
        self.verbose = verbose
        self.pending = {}
        self.has_ci = False
        self.message = None
        self.files = set()
        self.commands = 0

    def show_message(self):
        if self.message is not None:
            self.console.print()
            line = Text("● ", style="bold cyan")
            line.append(clean(self.message).replace("\n", "\n  "), style="default")
            self.console.print(line)
            self.message = None

    def flush(self):
        self.show_message()
        for key, (args, row, printed) in self.pending.items():
            if not printed:
                self.console.print(row)
                self.pending[key] = (args, row, True)

    def section(self, name, stamp, color="cyan"):
        self.console.print()
        title = Text(name, style=f"bold {color}")
        title.append(f"  {stamp}", style="dim")
        self.console.print(title)

    def ci(self, excerpt):
        self.has_ci = True
        self.console.print()
        self.console.print(Panel(
            Text(clean(excerpt) or "Фрагмент ошибки не сохранён.", style="bold"),
            title="Падение CI · ci.log", title_align="left", border_style="red",
            width=min(88, self.console.width),
        ))

    def tool(self, data, live):
        name = data["name"]
        args = data["args"]
        target = args.get("path") or args.get("pattern") or args.get("command", "")
        self.show_message()
        label = {"bash": "$", "read_file": "Чтение", "edit_file": "Правка",
                 "glob": "Поиск", "write_file": "Запись"}.get(name, name)
        style = "bold yellow" if name in ("edit_file", "write_file") else "cyan"
        row = Text("  └ ", style="dim")
        row.append(clean(label) + " ", style=style)
        row.append(clean(target).replace("\n", "\n    "), style="bold default")
        key = data.get("call_id")
        self.pending[key] = (args, row, live)
        if live:
            self.console.print(row)

    def finish(self, data):
        args, row, printed = self.pending.pop(
            data.get("call_id"), ({}, Text("  └ " + clean(data["name"])), False)
        )
        failed = data["failed"]
        color = "red" if failed else "green"
        output = clean(data["output"])
        if data["name"] == "bash":
            self.commands += 1
        if printed:
            row = Text("  ")
        if failed or data["name"] == "bash" or self.verbose:
            row.append("  ✗ Ошибка" if failed else "  ✓ Успешно", style=f"bold {color}")
        if self.verbose:
            row.append(f"  {data['duration_ms']} мс", style="dim")
        if not printed or row.plain.strip():
            self.console.print(row)
        if failed:
            self.console.print(Text("    " + error_summary(output), style="bold red"))
        elif data["name"] in ("edit_file", "write_file"):
            if args.get("path"):
                self.files.add(args["path"])
            if "old_text" in args:
                for key, prefix, style in [("old_text", "−", "red"), ("new_text", "+", "green")]:
                    lines = clean(args.get(key, "")).splitlines()
                    for text in lines if self.verbose else lines[:3]:
                        self.console.print(Text(f"    {prefix} {text}", style=style))
                    if not self.verbose and len(lines) > 3:
                        self.console.print("      …", style="dim")
        if self.verbose and output:
            self.console.print(Text("    " + output.replace("\n", "\n    "), style="dim"))

    def render(self, event, live=False):
        kind, data = event["event_type"], event["data"]
        stamp = datetime.fromisoformat(event["created_at"]).astimezone().strftime("%H:%M:%S")
        if kind not in ("tool_started", "task_completed", "task_succeeded"):
            self.show_message()
        if kind == "ci_diagnostics":
            self.ci(data["excerpt"] or "В логе не найдены явные строки ошибки.")
        elif kind == "workspace_ready":
            if not self.has_ci:
                self.ci("")
            self.section("Работа агента", stamp)
        elif kind == "agent_message":
            self.message = data["text"]
            if live:
                self.show_message()
        elif kind == "tool_started":
            self.tool(data, live)
        elif kind == "tool_finished":
            self.finish(data)
        elif kind in ("tool_rejected", "tool_blocked"):
            self.console.print(Text(clean(f"  {data['name']} · не запущен · {data['output']}"), style="yellow"))
        elif kind == "revision_requested":
            self.console.print(Text("  Доработка · " + clean(data["reason"]), style="yellow"))
        elif kind in ("task_completed", "task_succeeded", "task_failed", "task_superseded"):
            for _, row, printed in self.pending.values():
                if not printed:
                    self.console.print(row)
                self.console.print("  Результат вызова не сохранён", style="yellow")
            self.pending.clear()
            color = {"task_failed": "red", "task_superseded": "yellow"}.get(kind, "green")
            self.section("Результат", stamp, color)
            summary = Text(LABELS[kind], style=f"bold {color}")
            summary.append(f"  ·  Изменено файлов: {len(self.files)}  ·  Команд: {self.commands}",
                           style="default")
            self.console.print(summary)
            self.show_message()
            if data.get("error"):
                self.console.print(Text(clean(data["error"]), style="red"))
        elif self.verbose or (live and kind in ("task_started", "workspace_preparing")):
            self.console.print(Text(f"  {stamp}  {LABELS.get(kind, kind)}", style="dim"))


def list_tasks(console: Console, client: httpx.Client):
    tasks = get_json(client, "api/tasks")["tasks"]
    if not tasks:
        console.print("Задач пока нет.")
        return
    table = Table("ID", "Репозиторий", "Ветка", "Коммит", "Статус")
    for task in tasks:
        table.add_row(str(task["id"]), Text(clean(task["repository"])),
                      Text(clean(task["branch"] or "—")), Text(task["commit_sha"][:8]),
                      Text(task["status"]))
    console.print(table)


def history(console: Console, url: str, command: str, task_id: int = 0, verbose: bool = False):
    try:
        with api(url) as client:
            if command == "tasks":
                list_tasks(console, client)
                return
            path = f"api/tasks/{task_id}/events"
            timeline = Timeline(console, verbose)
            after = 0
            while True:
                page = get_json(client, f"{path}?after={after}")
                task = page["task"]
                if after == 0:
                    title = (f"#{task_id} · {task['repository']} · {task['branch'] or '—'} · "
                             f"{task['commit_sha'][:8]} · {task['status']}")
                    console.print(Text(clean(title), style="bold cyan"))
                for event in page["events"]:
                    timeline.render(event)
                    after = event["id"]
                if not page["more"]:
                    break
            if not after:
                console.print("Для этой задачи пока нет событий.")
            if command == "watch" and task["status"] in ("queued", "running"):
                timeline.flush()
                for event in follow(client, path, after):
                    timeline.render(event, live=True)
            timeline.flush()
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        raise ClientError("Не удалось подключиться к API или прочитать токен") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ClientError("Неожиданный формат ответа сервера") from exc
