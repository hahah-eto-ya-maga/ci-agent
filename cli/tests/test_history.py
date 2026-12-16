import unittest

from rich.console import Console

from ci_agent.history import Timeline


class TimelineTests(unittest.TestCase):
    def test_selected_checks(self):
        console = Console(width=80, color_system=None)
        timeline = Timeline(console, False)
        with console.capture() as capture:
            for kind, data in [("checks_started", {"command": "npm test"}), ("checks_passed", {})]:
                timeline.render({"event_type": kind, "data": data,
                                 "created_at": "2026-12-16T12:00:00+00:00"}, live=False)
        self.assertIn("$ npm test", capture.get())
        self.assertIn("Проверка пройдена", capture.get())
        self.assertNotIn("unittest", capture.get())

    def test_tool_and_model_messages(self):
        events = [
            ("workspace_ready", {}),
            ("model_requested", {}),
            ("agent_message", {"text": "Проверю `add`."}),
            ("tool_started", {"name": "bash", "call_id": "a", "args": {"command": "python -m unittest"}}),
            ("tool_finished", {"name": "bash", "call_id": "a", "failed": False,
                               "duration_ms": 8, "output": "[bold]OK[/bold]"}),
            ("agent_message", {"text": "**Готово**\n\n```\n1 passed\n```"}),
            ("checks_started", {}),
            ("checks_passed", {"count": 3}),
            ("fix_published", {"branch": "ci-agent/fix-123-1", "url": "https://example.org/commit"}),
            ("task_waiting_ci", {}),
            ("ci_run_found", {"repository": "owner/repo", "run_id": 88}),
            ("pull_request", {"status": "created", "url": "https://github.com/owner/repo/pull/3"}),
            ("task_succeeded", {}),
        ]
        for live in (False, True):
            for verbose in (False, True):
                with self.subTest(live=live, verbose=verbose):
                    console = Console(width=80, color_system=None)
                    timeline = Timeline(console, verbose)
                    with console.capture() as capture:
                        for kind, data in events:
                            timeline.render({"event_type": kind, "data": data,
                                             "created_at": "2026-12-16T12:00:00+00:00"}, live=live)
                    text = capture.get()
                    self.assertIn("Вызов #1  bash", text)
                    self.assertIn("$ python -m unittest", text)
                    self.assertIn("Проверю add.", text)
                    self.assertIn("1 passed", text)
                    self.assertNotIn("**", text)
                    self.assertNotIn("`", text)
                    self.assertLess(text.index("Комментарий модели"), text.index("Вызов #1"))
                    self.assertLess(text.index("Ответ модели"), text.index("Публикация исправления"))
                    self.assertLess(text.index("Push ·"), text.index("Результат"))
                    self.assertIn("Проверка пройдена · тестов 3", text)
                    self.assertIn("Push · ci-agent/fix-123-1", text)
                    self.assertIn("Ожидание повторного CI", text)
                    self.assertIn("https://github.com/owner/repo/actions/runs/88", text)
                    self.assertIn("Повторный CI прошёл", text)
                    self.assertIn("Создан черновик PR · https://github.com/owner/repo/pull/3", text)
                    self.assertEqual("Ожидание ответа модели" in text, live or verbose)
                    self.assertEqual("[bold]OK[/bold]" in text, verbose)
