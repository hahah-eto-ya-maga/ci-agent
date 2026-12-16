import json
import re
import time
from datetime import datetime
from importlib.resources import files

import httpx
from rich.console import Console
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.segment import Segment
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
    "task_succeeded": "Повторный CI прошёл",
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


class PanelPart:
    """Выводим части панели сразу, не накапливая весь поток watch в памяти."""

    def __init__(self, content, rows, title=None):
        self.panel = Panel(content, title=title, title_align="left", border_style="cyan")
        self.rows = rows

    def __rich_console__(self, console, options):
        options = options.update(width=min(88, options.max_width))
        for line in console.render_lines(self.panel, options)[self.rows]:
            yield from line
            yield Segment.line()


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
        self.calls = 0
        self.in_panel = False
        self.first_line = False

    def write(self, content=None, style=None):
        if not self.in_panel:
            if content is None:
                self.console.print()
            else:
                self.console.print(content, style=style)
            return
        if self.first_line and content is None:
            return
        self.first_line = False
        if content is None or isinstance(content, str):
            content = Text(content or " ", style=style or "")
        self.console.print(PanelPart(content, slice(1, -1)))

    def open_panel(self, stamp):
        self.console.print()
        title = Text("Работа агента", style="bold cyan")
        title.append(f"  {stamp}", style="dim")
        self.console.print(PanelPart(Text(" "), slice(1), title))
        self.in_panel = self.first_line = True

    def close_panel(self):
        if self.in_panel:
            self.console.print(PanelPart(Text(" "), slice(-1, None)))
            self.in_panel = False

    def show_message(self, final=False):
        if self.message is not None:
            self.write()
            label = "● Ответ модели" if final else "● Комментарий модели"
            self.write(Text(label, style="bold bright_magenta"))
            body = Markdown(clean(self.message), hyperlinks=False, code_theme="ansi_dark")
            self.write(Padding(body, (0, 0, 0, 2), expand=False))
            self.message = None

    def section(self, name, stamp, color="cyan"):
        self.write()
        title = Text(name, style=f"bold {color}")
        title.append(f"  {stamp}", style="dim")
        self.write(title)

    def ci(self, excerpt):
        self.has_ci = True
        self.write()
        self.write(Panel(
            Text(clean(excerpt) or "Фрагмент ошибки не сохранён.", style="bold"),
            title="Падение CI · ci.log", title_align="left", border_style="red",
            width=min(88, self.console.width),
        ))

    def tool(self, data):
        name = data["name"]
        args = data["args"]
        target = args.get("path") or args.get("pattern") or args.get("command", "")
        self.calls += 1
        self.pending[data.get("call_id")] = (args, self.calls)
        self.write()
        row = Text(f"◆ Вызов #{self.calls}  ", style="bold cyan")
        row.append(clean(name), style="bold bright_yellow")
        self.write(row)
        prefix = {"bash": "$ ", "run_tests": "$ ", "glob": "Шаблон  "}.get(name, "Файл  ")
        argument = Text(prefix, style="bold yellow")
        argument.append(clean(target), style="bright_yellow" if "command" in args else "bold default")
        self.write(Padding(argument, (0, 0, 0, 2), expand=False))

    def finish(self, data):
        args, number = self.pending.pop(data.get("call_id"), ({}, None))
        failed = data["failed"]
        color = "red" if failed else "green"
        output = clean(data["output"]).rstrip("\n")
        if data["name"] in ("bash", "run_tests"):
            self.commands += 1
        row = Text("  ✗ Ошибка" if failed else "  ✓ Успешно", style=f"bold {color}")
        if number is None:
            row.append("  " + clean(data["name"]))
        if self.verbose:
            row.append(f"  ·  {data['duration_ms']} мс", style="default")
        self.write(row)
        if failed:
            self.write(Text("    " + error_summary(output), style="bold red"))
        elif data["name"] in ("edit_file", "write_file"):
            if args.get("path"):
                self.files.add(args["path"])
            if "old_text" in args:
                for key, prefix, style in [("old_text", "−", "red"), ("new_text", "+", "green")]:
                    lines = clean(args.get(key, "")).splitlines()
                    for text in lines if self.verbose else lines[:3]:
                        self.write(Text(f"    {prefix} {text}", style=style))
                    if not self.verbose and len(lines) > 3:
                        self.write("      …", style="dim")
        if self.verbose and output:
            self.write(Text("  Вывод " + clean(data["name"]), style="bold cyan"))
            self.write(Padding(Text(output), (0, 0, 0, 4), expand=False))

    def render(self, event, live=False):
        kind, data = event["event_type"], event["data"]
        stamp = datetime.fromisoformat(event["created_at"]).astimezone().strftime("%H:%M:%S")
        if kind in ("checks_started", "publication_failed") and self.in_panel:
            self.show_message(final=True)
            self.close_panel()
            self.section("Публикация исправления · воркер", stamp)
        elif kind not in ("task_completed", "task_succeeded"):
            self.show_message()
        if kind == "task_waiting_ci":
            self.write(Text("  ◷ Ожидание повторного CI в GitHub Actions", style="bright_blue"))
        elif kind == "ci_run_found":
            self.write(Text(f"  https://github.com/{data['repository']}/actions/runs/{data['run_id']}",
                            style="cyan"))
        elif kind == "pull_request":
            if data["status"] == "error":
                self.write(Text("  ✗ Не удалось оформить PR · подробности в логах actions-poller", style="yellow"))
            elif data["status"] == "skipped":
                self.write(Text("  PR пропущен · " + data["reason"], style="yellow"))
            else:
                label = "Создан черновик PR" if data["status"] == "created" else "PR уже существует"
                self.write(Text(f"  {label} · {data['url']}", style="cyan"))
        elif kind == "checks_started":
            self.write(Text("  ◷ Проверка перед публикацией", style="bright_blue"))
            if command := data.get("command"):
                self.write(Text("    $ " + clean(command), style="bright_yellow"))
        elif kind == "checks_passed":
            detail = f" · тестов {data['count']}" if "count" in data else ""
            self.write(Text("  ✓ Проверка пройдена" + detail, style="green"))
        elif kind == "fix_published":
            self.write(Text(f"  ✓ Push · {data['branch']}", style="bold green"))
            self.write(Text(f"    {data['url']}", style="cyan"))
        elif kind == "publication_failed":
            self.write(Text("  ✗ Публикация отменена · " + clean(data["reason"]), style="red"))
        elif kind == "ci_diagnostics":
            self.ci(data["excerpt"] or "В логе не найдены явные строки ошибки.")
        elif kind == "workspace_ready":
            if not self.has_ci:
                self.ci("")
            self.open_panel(stamp)
        elif kind == "agent_message":
            self.message = data["text"]
        elif kind == "model_requested":
            if self.verbose or live:
                self.write()
                self.write(Text(f"◷ {stamp}  Ожидание ответа модели…", style="bright_blue"))
        elif kind == "tool_started":
            self.tool(data)
        elif kind == "tool_finished":
            self.finish(data)
        elif kind in ("tool_rejected", "tool_blocked"):
            self.write(Text(clean(f"  {data['name']} · не запущен · {data['output']}"), style="yellow"))
        elif kind == "revision_requested":
            self.write(Text("  Доработка · " + clean(data["reason"]), style="yellow"))
        elif kind in ("task_completed", "task_succeeded", "task_failed", "task_superseded"):
            for _, number in self.pending.values():
                self.write(f"  Результат вызова #{number} не сохранён", style="yellow")
            self.pending.clear()
            color = {"task_failed": "red", "task_superseded": "yellow"}.get(kind, "green")
            self.close_panel()
            self.section("Результат", stamp, color)
            summary = Text(LABELS[kind], style=f"bold {color}")
            summary.append(f"  ·  Вызовов: {self.calls}  ·  Изменено файлов: {len(self.files)}"
                           f"  ·  Команд: {self.commands}",
                           style="default")
            self.write(summary)
            self.show_message(final=True)
            if data.get("error"):
                self.write(Text(clean(data["error"]), style="red"))
        elif self.verbose or (live and kind in ("task_started", "workspace_preparing")):
            self.write(Text(f"  {stamp}  {LABELS.get(kind, kind)}", style="dim"))


def show_task(console: Console, task: dict):
    title = (f"#{task['id']} · {task['repository']} · {task['branch'] or '—'} · "
             f"{task['commit_sha'][:8]} · {task['status']}")
    console.print(Text(clean(title), style="bold cyan"))


def replay_demo(console: Console, verbose: bool = False, watch: bool = False):
    page = json.loads(files("ci_agent").joinpath("demo.json").read_text(encoding="utf-8"))
    console.print("Демо · запись тестового запуска с имитацией ответов модели", style="yellow")
    show_task(console, page["task"])
    timeline = Timeline(console, verbose)
    try:
        for event in page["events"]:
            if watch and event["event_type"] in ("agent_message", "tool_finished"):
                time.sleep(0.7)
            timeline.render(event, live=watch)
        timeline.show_message()
    finally:
        timeline.close_panel()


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
            try:
                while True:
                    page = get_json(client, f"{path}?after={after}")
                    task = page["task"]
                    if after == 0:
                        show_task(console, task)
                    for event in page["events"]:
                        timeline.render(event)
                        after = event["id"]
                    if not page["more"]:
                        break
                if not after:
                    console.print("Для этой задачи пока нет событий.")
                if command == "watch" and task["status"] in ("queued", "running", "waiting_ci"):
                    for event in follow(client, path, after):
                        timeline.render(event, live=True)
                timeline.show_message()
            finally:
                timeline.close_panel()
    except (httpx.HTTPError, httpx.InvalidURL, OSError) as exc:
        raise ClientError("Не удалось подключиться к API или прочитать токен") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ClientError("Неожиданный формат ответа сервера") from exc
