"""Integration at the chat/model boundary, with no live model or sensors."""

import json
from unittest.mock import Mock, patch

import test_release

from jarvis.projects import ProjectService
from jarvis.streaming import MessageAccumulator, StreamError
from jarvis.tools import REPORT_NAMES


def call(name, args):
    return {"function": {"name": name, "arguments": args}}


class ReportTurns(test_release.Fixture):
    def test_explicit_report_skips_archive_search_and_repeated_calls_are_bounded(self):
        reader = Mock(return_value={"failed_units": 0})
        self.agent.tools.bind_security(reader)
        rounds = []

        def stream(model, messages, tools, cancel):
            rounds.append({s["function"]["name"] for s in tools})
            if len(rounds) == 1:
                reply = {"tool_calls": [call("security_host", {}), call("security_host", {})]}
            else:
                self.assertTrue(json.loads(messages[-2]["content"])["ok"])
                self.assertFalse(json.loads(messages[-1]["content"])["ok"])
                reply = {"content": "Complete"}
            yield {"message": reply, "done": True}

        with (
            patch.object(self.provider, "chat_stream", side_effect=stream),
            patch.object(self.agent.retriever, "search", side_effect=AssertionError),
        ):
            result = self.agent.ask(
                "Use security_host to check this PC",
                self.agent.new_conversation(),
                lambda *_: False,
            )
        self.assertEqual(result, "Complete")
        self.assertIn("security_host", rounds[0])
        self.assertNotIn("security_host", rounds[1])
        reader.assert_called_once_with("security_host")

    def test_project_never_advertises_private_reports(self):
        self.agent.tools.bind_security(Mock(side_effect=AssertionError))
        projects = ProjectService(self.db)
        project = projects.create("Synthetic study")
        chat = projects.new_conversation(project, "Synthetic chat")

        def stream(model, messages, tools, cancel):
            names = {s["function"]["name"] for s in tools}
            self.assertFalse(REPORT_NAMES & names)
            self.assertIn("workspace_compare", names)
            yield {"message": {"content": "Complete"}, "done": True}

        with patch.object(self.provider, "chat_stream", side_effect=stream):
            self.assertEqual(
                self.agent.ask("Use workspace_compare in this project", chat, lambda *_: False),
                "Complete",
            )

    def test_bad_stream_does_not_reach_storage_or_approval(self):
        for args in ({"path": "\ud800"}, '{"path":"\\udfff"}', {"x": float("nan")}):
            with self.subTest(args=repr(args)):
                acc = MessageAccumulator()
                acc.add({"tool_calls": [call("write_file", args)]})
                with self.assertRaises(StreamError):
                    acc.finish()

    def test_approval_cannot_change_boolean_into_one(self):
        def approve(name, args):
            args["overwrite"] = 1
            return True

        result = json.loads(
            self.agent.tools.execute(
                "write_file", {"path": "new.txt", "content": "example", "overwrite": True}, approve
            )
        )
        self.assertFalse(result["ok"])
        self.assertFalse((self.workspace / "new.txt").exists())

    def test_schema_view_is_detached(self):
        report = next(
            item["function"]
            for item in self.agent.tools.schemas
            if item["function"]["name"] == "workspace_checksum"
        )
        report["parameters"]["required"].clear()
        self.assertEqual(
            self.agent.tools._definitions["workspace_checksum"].parameters["required"], ["path"]
        )
