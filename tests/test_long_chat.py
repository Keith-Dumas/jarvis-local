"""Long native chat allocations must leave other models and tool boundaries intact."""

import json
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import qwen4
from jarvis.model_controls import save_policy, save_token_budget, token_profiles
from jarvis.streaming import MessageAccumulator, StreamError


class LongChatTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.agent.settings, auto_route=True, history_limit=20)

    def test_qwen_settings_are_scoped_and_shared_between_web_and_cli(self):
        global_budget = save_token_budget(self.db, 16384, 2048)
        save_policy(self.db, "qwen4_abliterated")
        self.assertEqual(self.agent.chat_budget(None, "qwen4_abliterated"), global_budget)
        native = save_token_budget(self.db, 131072, 8192, native=True)
        self.assertEqual(self.agent.chat_budget(qwen4.MODEL, "classic"), native)
        self.assertEqual(self.agent.chat_budget(qwen4.ABLITERATED_MODEL, "classic"), native)
        self.assertEqual(self.agent.chat_budget("jarvis-fast:latest", "qwen4"), global_budget)
        self.assertEqual(self.agent.chat_budget(None, "qwen4_abliterated"), native)
        profiles = token_profiles(self.agent, "qwen4")
        self.assertTrue(profiles["native_default"])
        self.assertEqual(profiles["prompt_limits"], {"qwen4": 131072, "shared": 8000})
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE app_settings SET value='broken' WHERE name='qwen4_context_tokens'"
            )
        self.assertEqual(self.agent.chat_budget(None, "qwen4"), global_budget)

    def test_more_complete_turns_for_qwen_without_cross_model_growth(self):
        conversation = self.agent.new_conversation("Long history")
        for index in range(36):
            self.db.add_message(conversation, "user", "Short note " + str(index))
            self.db.add_message(conversation, "assistant", "OK")
        save_token_budget(self.db, 131072, 8192, native=True)
        save_policy(self.db, "qwen4")
        old = self.agent.settings
        with (
            patch.object(self.provider, "models", return_value=[qwen4.MODEL]),
            patch("jarvis.routing.available_memory_gib", return_value=40),
            patch.object(self.agent.retriever, "search", return_value=[]) as retrieve,
        ):
            self.agent.ask(
                "Summarize this pasted text. " + "note " * 2100, conversation, lambda *_: False
            )
        self.assertEqual(retrieve.call_args.kwargs["limit"], 10)
        self.assertEqual(self.agent.settings, old)
        self.assertEqual(self.provider.received[-1][1]["content"], "Short note 0")
        with self.assertRaises(ValueError):
            self.agent.ask("x" * 10000, conversation, lambda *_: False, model="jarvis-fast:latest")

    def test_history_stream_stops_without_splitting_older_groups(self):
        conversation = self.agent.new_conversation("History")
        rows = [
            ("user", "question"),
            ("assistant", "call"),
            ("tool", "result"),
            ("assistant", "answer"),
            ("user", "new"),
            ("assistant", "new answer"),
        ]
        for role, text in rows:
            self.db.add_message(conversation, role, text)
        complete = self.db.context_history(conversation, 6, 10000)
        self.assertEqual([msg["content"] for msg in complete], [text for _, text in rows])
        self.assertEqual(self.db.context_history(conversation, 5, 10000), complete[-2:])
        exact = len(json.dumps(complete[-2:], ensure_ascii=False))
        self.assertEqual(self.db.context_history(conversation, 6, exact), complete[-2:])
        self.assertEqual(self.db.context_history(conversation, 6, exact - 1), [])

    def test_only_native_supports_64k_and_requires_space_for_input(self):
        native = save_token_budget(self.db, 1048576, 65536, native=True)
        self.assertEqual(self.agent.chat_budget(qwen4.MODEL, "classic"), native)
        for context, answer, local in (
            (131072, 65536, False),
            (131072, 65537, True),
            (65536, 65536, True),
        ):
            with self.assertRaises(ValueError):
                save_token_budget(self.db, context, answer, native=local)
        self.assertEqual(self.agent.chat_budget(qwen4.MODEL, "classic"), native)


class LongStreamTests(unittest.TestCase):
    def test_small_chunks_do_not_consume_the_text_budget_with_repeated_headers(self):
        accumulator = MessageAccumulator()
        for _ in range(8192):
            accumulator.add({"role": "assistant", "content": "live "})
        self.assertEqual(accumulator.finish()["content"], "live " * 8192)
        for chunk in [
            {"content": "é" * 131073},
            {"thinking": "x" * 262145},
            {"tool_calls": [{"function": {"arguments": "a" * 262145}}]},
        ]:
            with self.assertRaisesRegex(StreamError, "256 KiB"):
                MessageAccumulator().add(chunk)

    def test_full_multibyte_64k_response_and_end_frames_preserve_metadata_bounds(self):
        acc = MessageAccumulator(long_reply=True)
        for _ in range(65536):
            acc.add({"content": "a☀️"})
        acc.add({})
        self.assertEqual(acc.finish()["content"], "a☀️" * 65536)
        with self.assertRaisesRegex(StreamError, "256 KiB"):
            acc.add({"tool_calls": [{"function": {"arguments": "x" * 262144}}]})
        with self.assertRaisesRegex(StreamError, "1024 KiB"):
            MessageAccumulator(long_reply=True).add({"content": "x" * 1048577})

    def test_actual_prompt_size_controls_growth(self):
        for tokens, expected in [(3000, 16384), (10000, 32768), (None, 32768)]:
            with (
                self.subTest(tokens=tokens),
                qwen4.ModelTurn(
                    threading.Event(), context=131072, response_tokens=8192, timeout=4
                ) as turn,
            ):
                with (
                    patch.object(turn, "_prompt_tokens", return_value=tokens),
                    patch.object(turn, "_grow") as grow,
                ):
                    turn._prepare_window({"messages": [{}]}, 12000, 1)
                    self.assertEqual(grow.call_args.args[0], expected)
        with (
            patch.object(turn, "_prompt_tokens", return_value=130000),
            patch.object(turn, "_grow"),
            self.assertRaisesRegex(StreamError, "Shorten the input"),
        ):
            turn._prepare_window({"messages": [{}]}, 250000, 1)
