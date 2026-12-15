import sys
from importlib.metadata import version

import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from ci_agent.client import check_health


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
    help_text = "/status  Проверить сервер    /help  Помощь    /exit  Выйти"
    console.print(help_text, style="dim")
    while True:
        try:
            command = console.input("[bold cyan]› [/]").strip()
            if command == "/exit":
                break
            if command == "/status":
                show_status(ctx.obj)
            elif command == "/help":
                console.print(help_text)
            elif command:
                console.print("Неизвестная команда. Введите /help.", style="yellow")
        except (EOFError, KeyboardInterrupt):
            console.print()
            break


@app.command()
def status(ctx: typer.Context):
    """Проверить доступность HTTP-сервера через /health."""
    if not show_status(ctx.obj):
        raise typer.Exit(code=1)
