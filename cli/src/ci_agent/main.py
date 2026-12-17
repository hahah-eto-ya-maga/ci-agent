import sys
from importlib.metadata import version

import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from ci_agent.client import ClientError, check_health
from ci_agent.history import history, replay_demo
from ci_agent.repos import USAGE, repositories


app = typer.Typer(help="Терминальный клиент CI Agent", add_completion=False)
console = Console()


def show_status(url: str) -> bool:
    error = check_health(url)
    if error:
        Console(stderr=True).print(f"{error} · {url}", style="red", markup=False)
        return False
    console.print(f"Сервер доступен · {url}", style="green", markup=False)
    return True


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    url: str = typer.Option("http://localhost:8080", "--url", envvar="CI_AGENT_URL",
                            help="Адрес сервера CI Agent"),
    show_version: bool = typer.Option(False, "--version", help="Версия клиента"),
):
    if show_version:
        console.print(f"CI Agent {version('ci-agent')}")
        raise typer.Exit()
    ctx.obj = url.rstrip("/")
    if ctx.invoked_subcommand:
        return
    if not sys.stdin.isatty():
        console.print(ctx.get_help())
        return

    console.print(Panel(Text(ctx.obj), title=f"CI Agent {version('ci-agent')}",
                        title_align="left", border_style="cyan", width=64))
    help_text = "/demo   /tasks   /logs ID   /watch ID   /status   /help   /exit\nПодробности: /logs ID --verbose"
    console.print(help_text, style="dim")
    console.print("/" + USAGE, markup=False, style="dim")
    while True:
        try:
            command = console.input("[bold cyan]› [/]").strip()
            if command == "/exit":
                break
            if command == "/status":
                show_status(ctx.obj)
            elif command == "/demo":
                replay_demo(console)
            elif command == "/tasks":
                history(console, ctx.obj, "tasks")
            elif command.split()[:1] == ["/repos"]:
                repositories(console, ctx.obj, command.split()[1:])
            elif command.startswith(("/logs", "/watch")):
                parts = command.split()
                if (parts[0] not in ("/watch", "/logs") or len(parts) < 2
                        or not parts[1].isdecimal() or len(parts[1]) > 19
                        or parts[2:] not in ([], ["--verbose"], ["-v"])):
                    console.print(help_text)
                    continue
                try:
                    history(console, ctx.obj, parts[0][1:], int(parts[1]), len(parts) == 3)
                except KeyboardInterrupt:
                    console.print("Просмотр остановлен.")
            elif command == "/help":
                console.print(help_text)
                console.print("/" + USAGE, markup=False)
            elif command:
                console.print("Неизвестная команда. Введите /help.", style="yellow")
        except ClientError as error:
            console.print(Text(str(error), style="red"))
        except (EOFError, KeyboardInterrupt):
            console.print()
            break


@app.command()
def demo(watch: bool = typer.Option(False, "--watch"),
         verbose: bool = typer.Option(False, "--verbose", "-v")):
    """Показать запись тестового запуска без подключения к серверу."""
    replay_demo(console, verbose, watch)


@app.command()
def status(ctx: typer.Context):
    """Проверить доступность HTTP-сервера через /health."""
    if not show_status(ctx.obj):
        raise typer.Exit(code=1)


def run_history(ctx: typer.Context, task_id: int = 0, verbose: bool = False):
    try:
        history(console, ctx.obj, ctx.info_name, task_id, verbose)
    except ClientError as error:
        Console(stderr=True).print(Text(str(error), style="red"))
        raise typer.Exit(1)


@app.command()
def repos(ctx: typer.Context, args: list[str] = typer.Argument(None, help=USAGE)):
    """Показать подключённые репозитории или изменить подключение."""
    try:
        repositories(console, ctx.obj, args or [])
    except ClientError as error:
        Console(stderr=True).print(Text(str(error), style="red"))
        raise typer.Exit(1)


@app.command()
def tasks(ctx: typer.Context):
    """Показать 50 последних задач."""
    run_history(ctx)


@app.command()
def logs(ctx: typer.Context, task_id: int = typer.Argument(min=1),
         verbose: bool = typer.Option(False, "--verbose", "-v")):
    """Показать историю задачи. С -v включить результаты инструментов."""
    run_history(ctx, task_id, verbose)


@app.command()
def watch(ctx: typer.Context, task_id: int = typer.Argument(min=1),
          verbose: bool = typer.Option(False, "--verbose", "-v")):
    """Показать историю и следить за задачей до завершения."""
    run_history(ctx, task_id, verbose)
