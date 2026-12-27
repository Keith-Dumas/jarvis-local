"""Exercise long-chat leases with synthetic memory readings and a disposable sidecar."""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import warm_runner


class LargeChatReuseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.slot = warm_runner.WarmSlot(root / "test.db")
        self.memory = self.enterContext(
            patch.object(warm_runner, "memory_snapshot", return_value=self.ram())
        )
        self.addCleanup(self.slot.drop)
        self.budget = {"context_tokens": 1048576, "response_tokens": 32768}

    @staticmethod
    def ram(total=44, available=16):
        return {"state": "observed", "total_gib": total, "available_gib": available}

    def runner(self, window=262144):
        return SimpleNamespace(
            model="test-model",
            context=self.budget["context_tokens"],
            response_tokens=self.budget["response_tokens"],
            window=window,
            process=SimpleNamespace(poll=lambda: None),
            cpu=False,
            adapter=None,
            cancel=threading.Event(),
            clear_prompt=Mock(return_value=True),
            resources=Mock(),
        )

    def test_same_chat_keeps_loaded_window_and_rebinds_stop(self):
        for window in (131073, 262144, 524288, 1048576):
            with self.subTest(window=window):
                turn = self.runner(window)
                previous = turn.cancel
                self.assertTrue(self.slot.park(1, turn))
                previous.set()
                status = self.slot.snapshot()
                self.assertIs(status["same_chat_only"], True)
                self.assertEqual(status["context_tokens"], window)
                fresh = threading.Event()
                self.assertIs(self.slot.take(1, turn.model, self.budget, fresh), turn)
                self.assertIs(turn.cancel, fresh)
                self.assertFalse(turn.cancel.is_set())
                self.assertIsNone(self.slot.snapshot())
                turn.clear_prompt.assert_not_called()
                turn.resources.close.assert_not_called()

    def test_renewal_respects_shorter_idle_limit_and_expires(self):
        tick = Mock(return_value=1000)
        with patch.object(warm_runner, "time", SimpleNamespace(monotonic=tick)):
            for seconds, expected in ((1800, 180), (45, 45)):
                with self.subTest(seconds=seconds):
                    self.slot.seconds = seconds
                    turn = self.runner()
                    self.assertTrue(self.slot.park(1, turn))
                    self.assertEqual(self.slot.snapshot()["idle_seconds_left"], expected)
                    tick.return_value += 10
                    self.assertTrue(self.slot.renew(turn.model, self.budget))
                    self.assertEqual(self.slot.snapshot()["idle_seconds_left"], expected)
                    tick.return_value += expected
                    self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
                    turn.resources.close.assert_called_once_with()

    def test_rejects_low_or_unobserved_memory_at_park_and_take(self):
        for observation in (
            self.ram(total=43.99),
            self.ram(available=15.99),
            self.ram(total=None),
            self.ram(available=None),
            {"state": "unavailable"},
        ):
            with self.subTest(observation=observation), self.slot.lock:
                # Hold off the watcher so the handoff must verify memory itself.
                self.memory.return_value = observation
                self.assertFalse(self.slot.park(1, self.runner()))
                self.memory.return_value = self.ram()
                turn = self.runner()
                self.assertTrue(self.slot.park(1, turn))
                self.memory.return_value = observation
                self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
                turn.resources.close.assert_called_once_with()
                self.assertIsNone(self.slot.snapshot())

    def test_watcher_releases_on_low_or_unknown_headroom(self):
        for observation in (self.ram(available=15), {"state": "unavailable"}):
            with self.subTest(observation=observation):
                closed = threading.Event()
                turn = self.runner()
                turn.resources.close.side_effect = closed.set
                with self.slot.lock:
                    self.memory.return_value = self.ram()
                    self.assertTrue(self.slot.park(1, turn))
                    self.memory.return_value = observation
                self.assertTrue(closed.wait(4))
                self.assertIsNone(self.slot.snapshot())
                turn.resources.close.assert_called_once_with()

    def test_renewal_rechecks_memory_before_extending_a_lease(self):
        turn = self.runner()
        with self.slot.lock:
            self.assertTrue(self.slot.park(1, turn))
            self.memory.return_value = self.ram(available=15)
            self.assertFalse(self.slot.renew(turn.model, self.budget))
            self.assertIsNone(self.slot.snapshot())
            turn.resources.close.assert_called_once_with()

    def test_manual_draft_releases_expired_or_dead_turn_before_watch_tick(self):
        for condition in ("expiry", "exit", "cancel"):
            with self.subTest(condition=condition), self.slot.lock:
                turn = self.runner()
                self.assertTrue(self.slot.park(17, turn))
                if condition == "expiry":
                    self.slot.until = 0
                elif condition == "exit":
                    turn.process.poll = lambda: 1
                else:
                    turn.cancel.set()
                self.assertIsNone(
                    self.slot.take_for_draft(turn.model, self.budget, threading.Event())
                )
                self.assertIsNone(self.slot.snapshot())
                turn.resources.close.assert_called_once_with()

    def test_dead_or_expired_runner_is_never_reported_as_ready_between_watch_ticks(self):
        for reason in ("expired", "exit", "cancel", "timeout", "pressure"):
            with self.subTest(reason=reason), self.slot.lock:
                self.slot.drop()
                turn = self.runner(131072)
                self.assertTrue(self.slot.park(42, turn))
                if reason == "expired":
                    self.slot.until = 0
                elif reason == "exit":
                    turn.process.poll = lambda: -9
                elif reason == "cancel":
                    turn.cancel.set()
                elif reason == "timeout":
                    turn._runner_expired = True
                else:
                    turn.pressure = threading.Event()
                    turn.pressure.set()
                self.assertIsNone(self.slot.snapshot())
                self.assertFalse(self.slot.renew(turn.model, self.budget))
                self.assertIsNone(self.slot.take(42, turn.model, self.budget, threading.Event()))
                turn.resources.close.assert_called_once_with()

    def test_manual_draft_switches_base_model_without_reusing_a_chat(self):
        turn = self.runner(16384)
        self.assertTrue(self.slot.park(17, turn))
        self.assertIsNone(self.slot.take_for_draft("other", self.budget, threading.Event()))
        self.assertIsNone(self.slot.snapshot())
        turn.resources.close.assert_called_once_with()
        turn.clear_prompt.assert_not_called()

    def test_park_requires_a_gpu_and_a_real_chat_id(self):
        for chat in (None, True, 1.0, "1", "team-x", 0, -1):
            with self.subTest(chat=chat):
                self.assertFalse(self.slot.park(chat, self.runner()))
        turn = self.runner()
        turn.cpu = True
        self.assertFalse(self.slot.park(1, turn))
        self.assertIsNone(self.slot.snapshot())

    def test_different_scope_or_configuration_cannot_reuse_large_cache(self):
        for chat, model, override in (
            (2, "test-model", {}),
            (True, "test-model", {}),
            (1.0, "test-model", {}),
            (None, "test-model", {}),
            ("team-1", "test-model", {}),
            (1, "other", {}),
            (1, "test-model", {"context_tokens": 524288}),
            (1, "test-model", {"response_tokens": 8192}),
        ):
            with self.subTest(chat=chat, model=model, override=override):
                turn = self.runner()
                self.assertTrue(self.slot.park(1, turn))
                self.assertIsNone(
                    self.slot.take(chat, model, self.budget | override, threading.Event())
                )
                turn.resources.close.assert_called_once_with()
                self.assertIsNone(self.slot.snapshot())

    def test_repeated_unload_is_safe_but_stale_model_cannot_drop_another(self):
        turn = self.runner()
        self.assertTrue(self.slot.park(1, turn))
        with self.assertRaises(ValueError):
            self.slot.drop("different:model")
        self.assertIsNotNone(self.slot.snapshot())
        self.slot.drop(turn.model)
        self.slot.drop(turn.model)
        self.assertIsNone(self.slot.snapshot())
        turn.resources.close.assert_called_once_with()

    def test_explicit_unload_and_competing_client_release_large_runner(self):
        for external in (False, True):
            with self.subTest(external=external):
                turn = self.runner()
                self.assertTrue(self.slot.park(1, turn))
                if external:
                    warm_runner.release_idle(self.slot.database)
                else:
                    self.slot.drop(turn.model)
                self.assertIsNone(self.slot.snapshot())
                turn.resources.close.assert_called_once_with()

    def test_standard_window_still_supports_a_verified_cross_chat_reset(self):
        self.memory.return_value = self.ram(total=32, available=12)
        turn = self.runner(131072)
        self.assertTrue(self.slot.park(1, turn))
        status = self.slot.snapshot()
        self.assertFalse(status.get("same_chat_only"))
        self.assertGreater(status["idle_seconds_left"], 1700)
        self.assertIs(self.slot.take(2, turn.model, self.budget, threading.Event()), turn)
        turn.clear_prompt.assert_called_once_with()
        turn.resources.close.assert_not_called()
