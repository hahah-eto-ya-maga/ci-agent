import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from core.session import AgentSession
from workspace import Workspace
from workspace.backends.local import LocalBackend
from storage.events import EventEmitter
from server.app import app, db


class EventTests(unittest.TestCase):
    def test_tool_lifecycle(self):
        def call(name, args):
            return NS(id=name, function=NS(name=name, arguments=args))

        calls = [
            call("read_file", '{"path":"test"}'), call("bash", '{"command":"test"}'),
            call("glob", "{"), call("bash", "{}"),
            call("write_file", '{"path":"x","content":"private"}'),
        ]
        replies = iter([NS(content="reading", tool_calls=calls), NS(content="done", tool_calls=[])])
        client = Mock()
        client.chat.completions.create.side_effect = lambda **kw: NS(choices=[NS(message=next(replies))])
        events = []
        session = AgentSession(client, "test", Workspace(LocalBackend(Path.cwd())),
                               emit=lambda kind, **data: events.append((kind, data)))
        session.register_hook("PreToolUse", lambda name, args: "deny" if name == "write_file" else None)
        with patch.object(session, "_run_tool", side_effect=["private", "Код завершения: 1"]):
            session.submit("test")
        self.assertEqual([kind for kind, _ in events], [
            "model_requested", "agent_message", "tool_started", "tool_finished",
            "tool_started", "tool_finished", "tool_rejected", "tool_rejected", "tool_blocked",
            "model_requested", "agent_message",
        ])
        self.assertNotIn("private", str(events))
        self.assertTrue(events[5][1]["failed"])
        self.assertEqual(events[2][1]["call_id"], events[3][1]["call_id"])

    def test_redact_before_truncating(self):
        database = Mock()
        with patch("storage.task_logging.read_secret") as env:
            env.side_effect = lambda name, **_: "masked" if name == "github_token" else None
            emit = EventEmitter(database, {"id": 5})
            emit("tool_started", args={"command": "masked\x00" + "x" * 8000})
        value = database.add_event.call_args.args[2]["args"]["command"]
        self.assertTrue(value.startswith("***x"))
        self.assertLess(len(value), 4100)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.env = self.enterContext(patch("server.app.read_secret"))
        self.env.return_value = "test"
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer test"}
        self.url = "/api/tasks/42/events"

    def test_private_by_default(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.env.return_value = ""
        self.assertEqual(self.client.get("/api/tasks").status_code, 503)

    def test_missing_and_invalid(self):
        with patch.object(db, "event_page", return_value=None):
            self.assertEqual(self.client.get(self.url, headers=self.headers).status_code, 404)
            self.assertEqual(self.client.get(self.url + "?after=-1", headers=self.headers).status_code, 400)

    def test_stream_resumes_from_cursor_and_closes(self):
        self.headers.update({"Accept": "text/event-stream", "Last-Event-ID": "7"})
        with patch.object(db, "event_page", return_value={}), \
                patch.object(db, "follow", return_value=[None, {"id": 9}]) as follow:
            with self.client.get(self.url, headers=self.headers) as response:
                self.assertEqual(response.mimetype, "text/event-stream")
                self.assertIn("id: 9\n", response.text)
                self.assertIn("event: end", response.text)
            follow.assert_called_once_with(42, 7)
