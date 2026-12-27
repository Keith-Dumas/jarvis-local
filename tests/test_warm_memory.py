"""Resident Qwen weights must count once. A replacement still needs load headroom."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_qwen_warm

from jarvis import qwen4, warm_runner
from jarvis.routing import ModelRouter

MODEL = qwen4.ABLITERATED_MODEL


def leased(**overrides):
    defaults = dict(
        window=65536,
        model=MODEL,
        cancel=threading.Event(),
        pressure=threading.Event(),
        address="/fake/runtime.sock",
        parked=False,
        cpu=False,
        process=Mock(poll=Mock(return_value=None)),
    )
    return SimpleNamespace(**(defaults | overrides))


class WarmRouting(unittest.TestCase):
    def route(self, available, turn=None):
        return ModelRouter().choose(
            "Build a puzzle",
            [MODEL],
            MODEL,
            override=MODEL,
            memory_gib=available,
            warm_turn=turn,
        )

    def test_resident_requires_the_same_reserve_as_idle(self):
        for window, reserve in (
            (65536, warm_runner.MIN_AVAILABLE_GIB),
            (warm_runner.MAX_WARM_WINDOW + 1, warm_runner.LARGE_MIN_AVAILABLE_GIB),
        ):
            with self.subTest(window=window):
                turn = leased(window=window)
                route = self.route(reserve, turn)
                self.assertEqual(route.available_memory_gib, reserve)
                self.assertEqual(route.minimum_memory_gib, reserve)
                with self.assertRaisesRegex(ValueError, "available RAM"):
                    self.route(reserve - 0.1, turn)

    def test_unusable_or_unleased_runner_never_receives_a_discount(self):
        stop = threading.Event()
        stop.set()
        for change in (
            dict(model=qwen4.MODEL),
            dict(cpu=True),
            dict(parked=True),
            dict(window=0),
            dict(address=None),
            dict(cancel=stop),
            dict(pressure=stop),
            dict(_runner_expired=True),
            dict(process=None),
            dict(process=Mock(poll=Mock(return_value=1))),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "available RAM"):
                self.route(qwen4.MIN_RAM_GIB - 0.1, leased(**change))

    def test_new_load_keeps_its_full_budget(self):
        with self.assertRaisesRegex(ValueError, "available RAM"):
            self.route(qwen4.MIN_RAM_GIB - 0.1)
        self.assertEqual(self.route(qwen4.MIN_RAM_GIB).minimum_memory_gib, qwen4.MIN_RAM_GIB)


class WarmWebMemory(test_qwen_warm.WarmWebFixture):
    def test_preload_and_followup_reuse_one_socket_below_the_load_floor(self):
        launch = self.launch()
        available = 16
        self.assertLess(available, qwen4.MIN_RAM_GIB)
        with (
            patch("jarvis.routing.available_memory_gib", return_value=available),
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": available}),
            patch.object(warm_runner, "memory_snapshot", return_value={"available_gib": available}),
            patch("jarvis.readiness.runner_snapshot", side_effect=AssertionError("fresh route")),
        ):
            chat = self.ask()
            self.ask(chat)
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(),
            [launch["address"], launch["address"]],
        )
