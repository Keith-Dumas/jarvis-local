"""Agent turns can hand the same model to the next ordinary chat."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import test_qwen_warm

from jarvis import agents, model_controls, qwen4
from jarvis.ollama import OllamaClient


class CoordinatorWindowTests(unittest.TestCase):
    def test_cold_agent_matches_chat_without_exceeding_available_memory(self):
        for ram, vram, reply, expected in (
            (40, 5700, 32768, 65536),
            (40, 5700, 65536, 131072),
            (30, 5000, 65536, 131072),
            (29, 5700, 65536, 0),
            (40, 4999, 65536, 0),
            (40, 3000, 32768, 0),
            (24, 5700, 32768, 0),
            (40, 5700, 4096, 0),
        ):
            with self.subTest(ram=ram, vram=vram, reply=reply), tempfile.TemporaryDirectory() as d:
                app = Mock()
                app.agent.settings.database = Path(d) / "empty"
                app.agent.chat_budget.return_value = dict(
                    context_tokens=131072, response_tokens=reply
                )
                app.warm.take.return_value = None
                with (
                    patch.object(agents, "release_idle"),
                    patch.object(qwen4, "memory_snapshot", return_value={"available_gib": ram}),
                    patch.object(qwen4, "gpu_snapshot"),
                    patch.object(qwen4, "free_vram_mib", return_value=vram),
                    agents.coordinator(app, "fixture", threading.Event()),
                ):
                    pass
                turn = app.warm.park.call_args.args[1]
                self.assertEqual(turn.window, expected)
                self.assertEqual(turn.response_tokens, reply)
                self.assertEqual(turn.timeout, 1800)
                self.assertTrue(turn.adaptive_timeout)

    def test_agent_deadline_is_temporary_when_chat_reuses_new_turn(self):
        for context, timeout, expected, adaptive in (
            (65536, 300, 1800, True),
            (16384, 300, 300, False),
            (65536, 12, 12, False),
        ):
            with self.subTest(context=context, timeout=timeout), tempfile.TemporaryDirectory() as d:
                app = Mock()
                app.agent.settings.database = Path(d) / "empty"
                app.agent.ollama = OllamaClient("http://unused", timeout=timeout)
                app.agent.chat_budget.return_value = dict(
                    context_tokens=context, response_tokens=4096
                )
                app.warm.take.return_value = None
                seen = []

                def reply(turn, *args, **kwargs):
                    seen.append((turn.adaptive_timeout, turn.fit_reply, turn.timeout))
                    turn.last_reply_limit = turn.response_tokens
                    yield {"message": {"content": "ok"}, "done": True}

                with (
                    patch.object(agents, "release_idle"),
                    patch.object(qwen4.ModelTurn, "chat_stream", reply),
                    patch.object(agents.time, "monotonic", return_value=100),
                    agents.coordinator(app, "fixture", threading.Event()) as ask,
                ):
                    ask("Short test", deadline=107, limit=200)
                self.assertEqual(seen, [(False, True, 7)])
                turn = app.warm.park.call_args.args[1]
                self.assertEqual((turn.timeout, turn.adaptive_timeout), (expected, adaptive))
                self.assertFalse(turn.fit_reply)
                self.assertEqual(turn.response_tokens, 4096)


class CoordinatorHandoffTests(test_qwen_warm.WarmWebFixture):
    def test_max_reply_agent_plan_and_personal_chat_share_one_launch(self):
        model_controls.save_token_budget(self.db, 1048576, 65536, native=True)
        with (
            patch.object(qwen4.ModelTurn, "clear_prompt", return_value=True) as erase,
            patch.object(qwen4, "_wait_ready", wraps=qwen4._wait_ready) as launched,
        ):
            with agents.coordinator(self.app, "fixture", threading.Event()) as ask:
                self.assertEqual(ask("Plan this task", planning=True)["answer"], "Cedar")
                self.assertEqual(ask("Finish this task", limit=2048)["answer"], "Cedar")
            self.ask()
            erase.assert_called_once()
            self.assertEqual(launched.call_count, 1)
            self.assertEqual(self.ready()["context_tokens"], 131072)
        launches = (self.root / "request-launches.txt").read_text().splitlines()
        self.assertEqual(len(launches), 3)
        self.assertEqual(len(set(launches)), 1)
