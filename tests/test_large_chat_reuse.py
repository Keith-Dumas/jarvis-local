"""Exercise long-chat leases with synthetic memory readings and a disposable sidecar."""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import compute_spare_guard, warm_runner


class PowerSupplyTests(unittest.TestCase):
    def test_missing_malformed_disconnected_and_discharging_power_are_not_ac(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(compute_spare_guard, "_SYS", root))
        self.assertIs(warm_runner.on_ac(), False)
        mains = root / "class/power_supply/AC"
        mains.mkdir(parents=True)
        (mains / "type").write_text("Mains\n")
        for online in ("unknown", "0", "1"):
            (mains / "online").write_text(online + "\n")
            self.assertIs(warm_runner.on_ac(), online == "1")
        battery = mains.with_name("BAT0")
        battery.mkdir()
        (battery / "type").write_text("Battery\n")
        (battery / "status").write_text("Discharging\n")
        self.assertIs(warm_runner.on_ac(), False)


class LargeChatReuseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.slot = warm_runner.WarmSlot(root / "test.db")
        self.memory = self.enterContext(
            patch.object(warm_runner, "memory_snapshot", return_value=self.ram())
        )
        self.power = self.enterContext(patch.object(warm_runner, "on_ac", return_value=False))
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

    def fake_clock(self):
        self.tick = Mock(return_value=1000)
        self.enterContext(patch.object(warm_runner, "time", SimpleNamespace(monotonic=self.tick)))

    def guard_tick(self, elapsed):
        """Observe one memory check, then wait on the slot lock for the whole guard tick."""
        checked = threading.Event()

        def sample():
            checked.set()
            return self.memory.return_value

        with self.slot.lock:
            self.memory.side_effect = sample
            self.tick.return_value += elapsed
        self.assertTrue(checked.wait(4))
        return self.slot.snapshot()

    def test_ac_power_alone_does_not_change_default_half_hour_expiry(self):
        self.fake_clock()
        self.power.return_value = True
        turn = self.runner(131072)
        self.assertTrue(self.slot.park(1, turn))
        status = self.guard_tick(901)
        self.assertFalse(status.get("on_ac"))
        self.assertEqual(status["idle_seconds_left"], 899)
        self.power.assert_not_called()
        self.tick.return_value += 899
        self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
        turn.resources.close.assert_called_once_with()

    def test_enabling_keep_ready_cannot_resurrect_expired_weights(self):
        self.fake_clock()
        self.power.return_value = True
        turn = self.runner(65536)
        with self.slot.lock:
            self.assertTrue(self.slot.park(1, turn))
            self.tick.return_value += 1800
            self.slot.set_keep_ready(True)
            self.assertIsNone(self.slot.snapshot())
            self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
            turn.resources.close.assert_called_once_with()

    def test_opt_in_extends_only_in_second_half_and_opt_out_stops_renewal(self):
        self.fake_clock()
        self.power.return_value = True
        turn = self.runner(131072)
        self.assertTrue(self.slot.park(1, turn))
        self.slot.set_keep_ready(True)
        early = self.guard_tick(899)
        self.assertIs(early["on_ac"], True)
        self.assertEqual(early["idle_seconds_left"], 901)
        renewed = self.guard_tick(3)
        self.assertEqual(renewed["idle_seconds_left"], 1800)
        self.assertIs(renewed["on_ac"], True)
        self.assertEqual(self.guard_tick(901)["idle_seconds_left"], 1800)
        turn.resources.close.assert_not_called()
        self.slot.set_keep_ready(False)
        normal = self.guard_tick(901)
        self.assertFalse(normal.get("on_ac"))
        self.assertEqual(normal["idle_seconds_left"], 899)
        self.tick.return_value += 899
        self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
        turn.resources.close.assert_called_once_with()

    def test_absent_or_unknown_power_does_not_extend_a_lease(self):
        self.fake_clock()
        self.slot.set_keep_ready(True)
        for supply in (False, None):
            with self.subTest(supply=supply):
                self.power.return_value = True
                turn = self.runner(32768)
                self.assertTrue(self.slot.park(1, turn))
                self.assertIs(self.guard_tick(3)["on_ac"], True)
                self.power.return_value = supply
                status = self.guard_tick(900)
                self.assertFalse(status.get("on_ac"))
                self.assertEqual(status["idle_seconds_left"], 897)
                self.tick.return_value += 897
                self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
                turn.resources.close.assert_called_once_with()

    def test_ac_opt_in_never_extends_large_windows(self):
        self.fake_clock()
        self.slot.set_keep_ready(True)
        self.power.return_value = True
        for window in (131073, 1048576):
            with self.subTest(window=window):
                turn = self.runner(window)
                self.assertTrue(self.slot.park(1, turn))
                status = self.guard_tick(91)
                self.assertIs(status["same_chat_only"], True)
                self.assertFalse(status.get("on_ac"))
                self.assertEqual(status["idle_seconds_left"], 89)
                self.tick.return_value += 89
                self.assertIsNone(self.slot.take(1, turn.model, self.budget, threading.Event()))
                turn.resources.close.assert_called_once_with()

    def test_ac_opt_in_respects_manual_unload_and_competing_client(self):
        self.slot.set_keep_ready(True)
        for external in (False, True):
            with self.subTest(external=external):
                checked = threading.Event()

                def plugged_in():
                    checked.set()
                    return True

                self.power.side_effect = plugged_in
                turn = self.runner(65536)
                self.assertTrue(self.slot.park(None, turn))
                self.assertTrue(checked.wait(4))
                self.assertIs(self.slot.snapshot()["on_ac"], True)
                if external:
                    warm_runner.release_idle(self.slot.database)
                else:
                    self.slot.drop(turn.model)
                self.assertIsNone(self.slot.snapshot())
                turn.resources.close.assert_called_once_with()

    def test_ac_power_cannot_override_low_or_unknown_memory(self):
        self.fake_clock()
        self.slot.set_keep_ready(True)
        self.power.return_value = True
        for memory in (self.ram(available=9.99), {"state": "unavailable"}):
            with self.subTest(memory=memory):
                closed = threading.Event()
                turn = self.runner(131072)
                turn.resources.close.side_effect = closed.set
                self.memory.return_value = self.ram()
                self.assertTrue(self.slot.park(1, turn))
                self.assertIs(self.guard_tick(3)["on_ac"], True)
                self.memory.return_value = memory
                self.tick.return_value += 900
                self.assertTrue(closed.wait(4))
                self.assertIsNone(self.slot.snapshot())
                turn.resources.close.assert_called_once_with()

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
