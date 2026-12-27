"""Route multi-rule code generation without granting tools or loading a model."""

from unittest.mock import Mock, patch

import test_release

from jarvis import model_controls, qwen4
from jarvis.ollama import OllamaClient
from jarvis.task_tools import constrained_code_request

SPEC = (
    "Write a Python function that groups subscriptions by owner. For each owner, "
    "return only the most recent active plan. Ignore a charge if it was refunded. "
    "Preserve input order for ties. Return a list of pairs."
)


class CodingThinkTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        # These are synthetic prompt/permission tests. Make their simulated
        # cold start independent of the host's concurrent model or VM load.
        self.enterContext(patch("jarvis.routing.available_memory_gib", return_value=48))

    def test_limit_to_explicit_programming_specs(self):
        for prompt in (SPEC, "Could you please " + SPEC, "/build " + SPEC):
            self.assertTrue(constrained_code_request(prompt))
        for prompt in (
            "Write a Python script to print hello.",
            SPEC + " Answer directly.",
            SPEC + " No extra reasoning.",
            SPEC + " Without thinking.",
            SPEC + " Search my Inbox first.",
            "Summarize this. " + SPEC,
            "Write an essay about subscriptions. " + SPEC[25:],
            "Write a Python program to print " + "x" * 500,
        ):
            with self.subTest(prompt=prompt):
                self.assertFalse(constrained_code_request(prompt))

    def ask_native(self, prompt, *, tokens=4096):
        self.agent.ollama = OllamaClient("http://127.0.0.1:1")
        model_controls.save_token_budget(self.db, 65536, tokens, native=True)
        events = []
        with (
            patch.object(qwen4, "assets", return_value=("fake", "fake")),
            patch.object(
                qwen4.ModelTurn,
                "chat_stream",
                return_value=iter([{"message": {"content": "Example."}, "done": True}]),
            ) as stream,
        ):
            self.agent.ask(
                prompt,
                self.agent.new_conversation(),
                lambda *_: False,
                on_event=events.append,
                model=qwen4.ABLITERATED_MODEL,
            )
        route = next(e for e in events if e["type"] == "route")
        self.assertEqual(route["reasoning"], "low")
        focused = route.get("focused_sampling", False)
        self.assertEqual(focused, bool(stream.call_args.kwargs.get("greedy")))
        return focused

    def test_writable_request_spends_one_pass_and_keeps_approval(self):
        self.agent.ollama = OllamaClient("http://127.0.0.1:1")
        model_controls.save_token_budget(self.db, 65536, 4096, native=True)
        drafts = [
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": {"path": "subscriptions.py", "content": "pass"},
                },
            }
        ]
        answers = [
            iter([{"message": {"content": "", "tool_calls": drafts}, "done": True}]),
            iter([{"message": {"content": "Skipped."}, "done": True}]),
        ]
        deny = Mock(return_value=False)
        with (
            patch.object(qwen4, "assets", return_value=("fake", "fake")),
            patch.object(qwen4.ModelTurn, "chat_stream", side_effect=answers) as stream,
        ):
            self.agent.ask(SPEC, self.agent.new_conversation(), deny, model=qwen4.ABLITERATED_MODEL)
        deny.assert_called_once()
        self.assertFalse((self.workspace / "subscriptions.py").exists())
        self.assertTrue(stream.call_args_list[0].kwargs.get("reason"))
        for call in stream.call_args_list[1:]:
            self.assertFalse(call.kwargs.get("reason"))

    def test_in_chat_with_and_without_budget(self):
        self.assertTrue(self.ask_native(SPEC + " In chat only. No files."))
        self.assertFalse(self.ask_native(SPEC + " In chat only. No files. Quick answer."))
        self.assertFalse(self.ask_native(SPEC + " In chat only. No files.", tokens=512))
