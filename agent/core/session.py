import json
import inspect
import logging
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal

from openai import OpenAI

from core.hooks.logging import log_tool_call, log_tool_result
from core.hooks.permissions import permission_hook
from core.paths import parse_protected_paths
from core.tools.definitions import TOOLS
from core.tools.files import run_edit, run_glob, run_read, run_write
from core.tools.shell import run_bash


HookEvent = Literal["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]

TOOL_HANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
}


class AgentSession:
    def __init__(
        self, client: OpenAI, model: str, workdir: Path,
        logger: logging.Logger | None = None,
        check_active: Callable[[], None] | None = None,
        emit: Callable[..., None] | None = None,
        protected_paths: tuple[str, ...] | None = None,
    ):
        self.client = client
        self.check_active = check_active
        self.emit = emit or (lambda *args, **kwargs: None)
        self.model = model
        self.workdir = workdir.resolve()
        self.protected_paths = protected_paths or parse_protected_paths()
        self.messages: list[dict] = []
        self.logger = logger if logger is not None else logging.getLogger(__name__)
        self.hooks: dict[HookEvent, list[Callable[..., str | None]]] = {
            "UserPromptSubmit": [],
            "PreToolUse": [],
            "PostToolUse": [],
            "Stop": [],
        }
        self.register_hook("PreToolUse", partial(permission_hook, self.workdir, self.protected_paths))
        self.register_hook("PreToolUse", partial(log_tool_call, self.logger))
        self.register_hook("PostToolUse", partial(log_tool_result, self.logger))

    def register_hook(self, event: HookEvent, callback: Callable[..., str | None]):
        self.hooks[event].append(callback)

    def trigger_hooks(self, event: HookEvent, *args: Any) -> str | None:
        # None — продолжать; строка — остановить цепочку и вернуть причину.
        for callback in self.hooks[event]:
            result = callback(*args)
            if result is not None:
                return result
        return None

    def submit(self, text: str) -> str:
        self.logger.info("Задача:\n%s", text)
        self.messages.append({"role": "user", "content": text})
        # callback(text); результат этого события не меняет управление.
        self.trigger_hooks("UserPromptSubmit", text)
        return self._run_query()

    def _run_tool(self, name: str, arguments: dict) -> str:
        return TOOL_HANDLERS[name](self.workdir, **arguments)

    def _run_query(self) -> str:
        api_messages = [{
            "role": "system",
            "content": (
                f"You are a coding agent at {self.workdir}. "
                "Use bash for inspection and tests only. Use edit_file or write_file for changes. "
                "Only tracked files can be published. Protected names apply at any depth, "
                "multi-part paths are relative to the repository root. Do not modify: "
                + ", ".join(self.protected_paths)
            ),
        }] + self.messages
        while True:
            if self.check_active:
                self.check_active()
            self.emit("model_requested")
            response = self.client.chat.completions.create(
                model=self.model,
                messages=api_messages,
                tools=TOOLS,
                max_tokens=8000,
            )
            assistant_message = response.choices[0].message
            if assistant_message.content:
                self.emit("agent_message", text=assistant_message.content)
                self.logger.info("Агент:\n%s", assistant_message.content)
            
            self.messages.append({
                "role": "assistant",
                "content": assistant_message.content,
                "tool_calls": assistant_message.tool_calls
            })
            api_messages.append(assistant_message)
            
            tool_calls = assistant_message.tool_calls
            if not tool_calls:
                # callback(messages); строка возвращает задачу модели на доработку.
                reason = self.trigger_hooks("Stop", self.messages)
                if reason is not None:
                    self.emit("revision_requested", reason=reason)
                    self.logger.info("Stop вернул задачу на доработку: %s", reason)
                    message = {"role": "user", "content": reason}
                    self.messages.append(message)
                    api_messages.append(message)
                    continue
                return assistant_message.content or ""
                
            for tool_call in tool_calls:
                if self.check_active:
                    self.check_active()
                tool_name = tool_call.function.name
                call = {"name": tool_name, "call_id": tool_call.id}
                args = None
                started = None
                outcome = "tool_rejected"
                try:
                    args = json.loads(tool_call.function.arguments)
                    if not isinstance(args, dict):
                        raise TypeError("expected object")
                    if tool_name not in TOOL_HANDLERS:
                        raise ValueError(f"Unknown tool: {tool_name}")
                    inspect.signature(TOOL_HANDLERS[tool_name]).bind(self.workdir, **args)
                    # callback(name, args); строка запрещает выполнение инструмента.
                    blocked = self.trigger_hooks("PreToolUse", tool_name, args)
                    if blocked is not None:
                        outcome = "tool_blocked"
                        output = blocked
                    else:
                        details = {
                            k: v for k, v in args.items()
                            if k in {"path", "command", "pattern", "old_text", "new_text"}
                            and isinstance(v, str)
                        }
                        self.emit("tool_started", **call, args=details)
                        started = time.monotonic()
                        output = self._run_tool(tool_name, args)
                except json.JSONDecodeError:
                    output = "Error: Invalid JSON arguments from model"
                except TypeError as e:
                    output = f"Error: Invalid arguments for tool {tool_name}: {e}"
                except Exception as e:
                    output = f"Error: {e}"

                if started is not None:
                    elapsed = round((time.monotonic() - started) * 1000)
                    failed = output.startswith(("Error:", "Unknown tool:"))
                    if tool_name == "bash":
                        failed = output.split("\n", 1)[0] != "Код завершения: 0"
                    # Содержимое исходных файлов остаётся в технических логах.
                    if tool_name == "read_file" and not failed:
                        preview = f"Прочитано символов: {len(output)}"
                    else:
                        preview = output
                    self.emit("tool_finished", **call, duration_ms=elapsed,
                              failed=failed, output=preview)
                else:
                    self.emit(outcome, **call, output=output)

                # callback(name, args, output); args=None при ошибке JSON.
                # Событие наблюдает результат, включая отказы и ошибки.
                self.trigger_hooks(
                    "PostToolUse", tool_name, args, str(output)
                )
                
                tool_result = {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": str(output)
                }
                self.messages.append(tool_result)
                api_messages.append(tool_result)
