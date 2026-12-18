"""Readiness observes feasible RAM recovery without inference or destructive actions."""

import io
import unittest
from contextlib import ExitStack, contextmanager, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import patch

import test_release

from jarvis.cli import stream_notice
from jarvis.model_controls import save_policy
from jarvis.model_tiers import TIERS
from jarvis.ollama import OllamaClient, OllamaError
from jarvis.projects import ProjectService
from jarvis.readiness import WAIT_SECONDS, choose_route
from jarvis.streaming import Cancelled

FAST = TIERS["fast"]["model"]
BALANCED = TIERS["balanced"]["model"]
HEAVY = TIERS["heavy"]["model"]
GIB = 1024**3


def memory(available=6, total=32):
    return {"state": "observed", "total_gib": total, "available_gib": available}


def runners(cpu=3, vram=2):
    return {
        "state": "observed",
        "items": [
            {
                "name": "previous:latest",
                "size_bytes": (cpu + vram) * GIB,
                "size_vram_bytes": vram * GIB,
                "expires_at": datetime.now(timezone.utc).isoformat(),
            }
        ],
    }


class VirtualCancel:
    def __init__(self):
        self.elapsed = 0
        self.cancelled = False
        self.waits = []

    def is_set(self):
        return self.cancelled

    def wait(self, seconds):
        self.waits.append(seconds)
        self.elapsed += seconds
        return self.cancelled


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.cancel = VirtualCancel()
        self.events = []
        self.provider = object()
        self.selection = dict(
            prompt="Explain Cedar",
            installed=[FAST, BALANCED, HEAVY],
            default=FAST,
            policy="balanced",
        )

    @contextmanager
    def observations(self, samples=None, inventory=None, available=6):
        with ExitStack() as stack:
            stack.enter_context(
                patch("jarvis.routing.available_memory_gib", return_value=available)
            )
            observed = stack.enter_context(
                patch(
                    "jarvis.readiness.memory_snapshot",
                    side_effect=samples if isinstance(samples, list) else None,
                    return_value=samples or memory(),
                )
            )
            loaded = stack.enter_context(
                patch("jarvis.readiness.runner_snapshot", return_value=inventory or runners())
            )
            stack.enter_context(
                patch("jarvis.readiness.monotonic", side_effect=lambda: self.cancel.elapsed)
            )
            yield observed, loaded

    def choose(self, **selection):
        return choose_route(
            self.provider, self.cancel, self.events.append, **(self.selection | selection)
        )

    def test_ready_route_does_not_inspect_or_wait(self):
        with self.observations(available=12) as (observed, loaded):
            route, readiness = self.choose()
        self.assertEqual(route.model, BALANCED)
        self.assertIsNone(readiness)
        observed.assert_not_called()
        loaded.assert_not_called()
        self.assertEqual(self.events, [])

    def test_impossible_manual_heavy_is_rejected_without_waiting_on_32gb(self):
        with self.observations(samples=memory(12), inventory=runners(cpu=40), available=12) as (
            _,
            loaded,
        ):
            with self.assertRaisesRegex(ValueError, "36 GiB"):
                self.choose(override=HEAVY)
        loaded.assert_not_called()
        self.assertEqual(self.cancel.waits, [])
        self.assertEqual(self.events, [])

    def test_heavy_auto_keeps_immediate_feasible_fallback_on_32gb(self):
        with self.observations(samples=memory(12), available=12) as (_, loaded):
            route, readiness = self.choose(policy="heavy")
        self.assertEqual(route.model, BALANCED)
        self.assertEqual(route.requested, HEAVY)
        self.assertTrue(route.fallback)
        self.assertIsNone(readiness)
        loaded.assert_not_called()

    def test_manual_wait_observes_released_ram_and_preserves_selection(self):
        with self.observations(samples=[memory(), memory(9)]):
            route, readiness = self.choose(override=BALANCED)
        self.assertEqual(route.model, BALANCED)
        self.assertFalse(route.fallback)
        self.assertEqual(readiness["state"], "ready")
        self.assertEqual(readiness["requested_model"], BALANCED)
        self.assertEqual([e["state"] for e in self.events], ["waiting", "ready"])
        self.assertIn("only observing", self.events[0]["reason"])
        self.assertTrue(all(e["phase"] == "model_readiness" for e in self.events))
        self.assertEqual(self.cancel.elapsed, 0.25)

    def test_auto_wait_recovers_preferred_route_before_using_fallback(self):
        with self.observations(samples=[memory(), memory(6), memory(8.1)]):
            route, readiness = self.choose()
        self.assertEqual(route.model, BALANCED)
        self.assertFalse(route.fallback)
        self.assertEqual(readiness["state"], "ready")
        self.assertEqual(self.cancel.elapsed, 0.5)

    def test_auto_timeout_keeps_original_policy_and_fresh_guarded_fallback(self):
        with self.observations():
            route, readiness = self.choose()
        self.assertEqual(route.model, FAST)
        self.assertEqual(route.requested, BALANCED)
        self.assertTrue(route.fallback)
        self.assertEqual(readiness["state"], "timed_out")
        self.assertEqual(readiness["elapsed_seconds"], WAIT_SECONDS)
        self.assertEqual([e["state"] for e in self.events], ["waiting", "timed_out"])
        self.assertEqual(self.cancel.elapsed, WAIT_SECONDS)
        self.assertLessEqual(max(self.cancel.waits), 0.25)

    def test_manual_timeout_never_replaces_selected_model(self):
        with self.observations(), self.assertRaisesRegex(ValueError, "timed out.*8 GiB"):
            self.choose(override=BALANCED)
        self.assertEqual(self.events[-1]["state"], "timed_out")
        self.assertEqual(self.cancel.elapsed, WAIT_SECONDS)

    def test_cancelled_request_does_not_even_choose_a_model(self):
        self.cancel.cancelled = True
        with (
            patch("jarvis.readiness.ModelRouter.choose", side_effect=AssertionError),
            self.assertRaises(Cancelled),
        ):
            self.choose()
        self.assertEqual(self.events, [])

    def test_stop_during_wait_cancels_before_further_observation(self):
        def emit(event):
            self.events.append(event)
            self.cancel.cancelled = True

        with self.observations() as (observed, _), self.assertRaisesRegex(Cancelled, "waiting"):
            choose_route(self.provider, self.cancel, emit, **self.selection)
        self.assertEqual(observed.call_count, 1)
        self.assertEqual([e["state"] for e in self.events], ["waiting"])

    def test_unknown_ram_does_not_delay_and_is_explicit(self):
        with self.observations(samples={"state": "unavailable"}) as (_, loaded):
            route, _ = self.choose()
            with self.assertRaisesRegex(ValueError, "Available RAM is unknown"):
                self.choose(override=BALANCED)
        self.assertIn("Available RAM is unknown", route.reason)
        loaded.assert_not_called()
        self.assertEqual(self.cancel.waits, [])

    def test_unknown_runner_does_not_delay_and_is_explicit(self):
        with self.observations(inventory={"state": "unavailable", "items": []}):
            route, _ = self.choose()
            with self.assertRaisesRegex(ValueError, "runner state is unknown"):
                self.choose(override=BALANCED)
        self.assertIn("runner state is unknown", route.reason)
        self.assertEqual(self.cancel.waits, [])

    def test_unknown_allocation_and_gpu_only_allocation_cannot_justify_wait(self):
        for inventory, message in (
            ({"state": "observed", "items": [{"name": "unknown"}]}, "allocation is unknown"),
            (runners(cpu=0, vram=20), "available RAM"),
            (runners(cpu=1, vram=20), "available RAM"),
        ):
            with (
                self.subTest(inventory=inventory),
                self.observations(inventory=inventory),
                self.assertRaisesRegex(ValueError, message),
            ):
                self.choose(override=BALANCED)
        self.assertEqual(self.cancel.waits, [])

    def test_ram_observation_loss_midwait_rejects_without_inference(self):
        with (
            self.observations(samples=[memory(), {"state": "unavailable"}]),
            self.assertRaisesRegex(ValueError, "RAM became unknown"),
        ):
            self.choose()
        self.assertEqual(self.events[-1]["state"], "unavailable")

    def test_long_lived_external_runner_never_causes_a_readiness_wait(self):
        inventory = runners(cpu=20)
        inventory["items"][0]["expires_at"] = (
            datetime.now(timezone.utc) + timedelta(minutes=5)
        ).isoformat()
        with self.observations(inventory=inventory):
            route, readiness = self.choose()
            with self.assertRaisesRegex(ValueError, "8 GiB"):
                self.choose(override=BALANCED)
        self.assertEqual(route.model, FAST)
        self.assertIsNone(readiness)
        self.assertEqual(self.cancel.waits, [])

    def test_unknown_or_naive_runner_expiry_never_causes_wait(self):
        for expiry in (None, "unknown", "2026-10-23T12:00:00"):
            inventory = runners()
            inventory["items"][0]["expires_at"] = expiry
            with self.subTest(expiry=expiry), self.observations(inventory=inventory):
                route, _ = self.choose()
                with self.assertRaisesRegex(ValueError, "release time is unknown"):
                    self.choose(override=BALANCED)
            self.assertIn("release time is unknown", route.reason)
        self.assertEqual(self.cancel.waits, [])

    def test_near_expiry_with_utc_z_timestamp_can_justify_observation(self):
        inventory = runners()
        inventory["items"][0]["expires_at"] = (
            (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
        )
        with self.observations(inventory=inventory, samples=[memory(), memory(9)]):
            route, readiness = self.choose()
        self.assertEqual(route.model, BALANCED)
        self.assertEqual(readiness["state"], "ready")

    def test_missing_models_are_not_treated_as_transient_memory(self):
        with (
            self.observations() as (observed, loaded),
            self.assertRaisesRegex(ValueError, "not installed"),
        ):
            self.choose(override="missing:latest")
        observed.assert_not_called()
        loaded.assert_not_called()

    def test_missing_preferred_model_keeps_existing_available_fallback(self):
        with self.observations() as (_, loaded):
            route, readiness = self.choose(installed=[FAST])
        self.assertEqual(route.model, FAST)
        self.assertIsNone(readiness)
        loaded.assert_not_called()

    def test_recovery_between_initial_guard_and_observation_needs_no_wait(self):
        with self.observations(samples=memory(10)) as (_, loaded):
            route, readiness = self.choose()
        self.assertEqual(route.model, BALANCED)
        self.assertIsNone(readiness)
        loaded.assert_not_called()
        self.assertEqual(self.events, [])

    def test_cli_waiting_status_is_separate_from_model_answer(self):
        output = io.StringIO()
        with redirect_stdout(output):
            stream_notice(
                {"type": "waiting", "phase": "model_readiness", "reason": "Waiting for RAM"}
            )
        self.assertEqual(output.getvalue(), "[resources] Waiting for RAM\n")


class AgentReadinessTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, auto_route=True)
        save_policy(self.db, "balanced")
        self.chat = self.agent.new_conversation("Readiness")
        self.events = []
        self.provider.models = lambda: [FAST, BALANCED, HEAVY]

    @contextmanager
    def recovering(self):
        with (
            patch("jarvis.routing.available_memory_gib", return_value=6),
            patch("jarvis.readiness.memory_snapshot", side_effect=[memory(), memory(10)]),
            patch("jarvis.readiness.runner_snapshot", return_value=runners()),
        ):
            yield

    def test_wait_precedes_turn_writes_retrieval_and_single_inference(self):
        def emit(event):
            self.events.append(event)
            if event["type"] == "waiting":
                self.assertEqual(self.db.history(self.chat), [])
                self.assertEqual(self.db.transcript(self.chat)["turns"], [])
                self.assertEqual(self.provider.received, [])

        with self.recovering():
            self.agent.ask("Explain Cedar", self.chat, lambda *_: False, on_event=emit)
        self.assertEqual(len(self.provider.received), 1)
        kinds = [e["type"] for e in self.events]
        self.assertLess(kinds.index("waiting"), kinds.index("route"))
        self.assertLess(kinds.index("route"), kinds.index("turn"))
        route = self.db.transcript(self.chat)["turns"][0]["route"]
        self.assertEqual(route["model"], BALANCED)
        self.assertEqual(route["readiness"]["state"], "ready")

    def test_cancelled_wait_preserves_unsent_prompt_and_empty_history(self):
        cancel = Event()

        def emit(event):
            self.events.append(event)
            if event["type"] == "waiting":
                cancel.set()

        with (
            self.recovering(),
            patch.object(self.retriever, "search", side_effect=AssertionError),
            self.assertRaises(Cancelled),
        ):
            self.agent.ask(
                "Explain Cedar", self.chat, lambda *_: False, on_event=emit, cancel=cancel
            )
        self.assertEqual(self.db.history(self.chat), [])
        self.assertEqual(self.db.transcript(self.chat)["turns"], [])
        self.assertEqual(self.provider.received, [])

    def test_all_offline_readbacks_precede_inventory_and_readiness(self):
        self.db.upsert_memory("preferences.editor", "Neovim", "web_user")
        projects = ProjectService(self.db)
        project = projects.create("Cedar")
        project_chat = projects.new_conversation(project, "Cedar chat")
        projects.item(project, "decision", "Use SQLite")
        with (
            patch.object(self.provider, "models", side_effect=AssertionError),
            patch("jarvis.agent.choose_route", side_effect=AssertionError),
            patch.object(self.retriever, "search", side_effect=AssertionError),
        ):
            for prompt, chat, mode in (
                ("What editor do I prefer?", self.chat, "approved_memory"),
                ("Show my project decisions", project_chat, "reviewed_project"),
                ("Continue", self.agent.new_conversation(), "continuation_clarification"),
            ):
                with self.subTest(mode=mode):
                    self.agent.ask(prompt, chat, lambda *_: False)
                    self.assertEqual(
                        self.db.transcript(chat)["turns"][-1]["route"]["response_mode"], mode
                    )

    def test_real_provider_inventory_uses_status_timeout_without_changing_chat_timeout(self):
        self.agent.ollama = OllamaClient("http://unused", timeout=300)
        observed = []

        def models(client):
            observed.append(client.timeout)
            return [FAST, BALANCED]

        with (
            patch.object(OllamaClient, "models", models),
            patch.object(
                OllamaClient,
                "chat_stream",
                return_value=iter([{"message": {"content": "One answer"}, "done": True}]),
            ),
            patch("jarvis.routing.available_memory_gib", return_value=12),
        ):
            self.agent.ask("Explain Cedar", self.chat, lambda *_: False)
        self.assertEqual(observed, [3])
        self.assertEqual(self.agent.ollama.timeout, 300)

    def test_model_failure_after_tool_never_restarts_readiness_or_replays_action(self):
        calls = []

        def provider(model, messages, tools=None, cancel=None):
            calls.append(model)
            if len(calls) == 1:
                yield {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "write_file",
                                    "arguments": {"path": "once.txt", "content": "once"},
                                }
                            }
                        ]
                    },
                    "done": True,
                }
            else:
                raise OllamaError("Runner stopped after the completed tool")

        with (
            self.recovering(),
            patch.object(self.provider, "chat_stream", provider),
            patch("jarvis.agent.choose_route", wraps=choose_route) as preflight,
            self.assertRaisesRegex(OllamaError, "completed tool"),
        ):
            self.agent.ask("Write one file", self.chat, lambda *_: True)
        self.assertEqual(preflight.call_count, 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual((self.workspace / "once.txt").read_text(), "once")
        self.assertEqual(len(self.db.recent_audit()), 1)
        turns = self.db.transcript(self.chat)["turns"]
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["status"], "error")


class RunnerInventoryTests(unittest.TestCase):
    def test_inventory_uses_only_short_timeout_get_and_validated_fields(self):
        client = OllamaClient("http://unused", timeout=300)
        raw = {
            "models": [
                {
                    "name": "loaded:latest",
                    "size": 8 * GIB,
                    "size_vram": 5 * GIB,
                    "expires_at": "later",
                    "context_length": 8192,
                    "private_unknown": "omit",
                }
            ]
        }
        seen = []

        def request(observer, method, path):
            seen.append((observer.timeout, method, path))
            return raw

        with patch.object(OllamaClient, "_request", request):
            data = client.running_models()
        self.assertEqual(seen, [(1, "GET", "/api/ps")])
        self.assertNotIn("private_unknown", data[0])
        self.assertEqual(data[0]["size_vram"], 5 * GIB)
        self.assertEqual(client.timeout, 300)

    def test_missing_allocation_fields_remain_unknown_not_zero(self):
        with patch.object(OllamaClient, "_request", return_value={"models": [{"name": "older"}]}):
            self.assertEqual(OllamaClient("http://unused").running_models(), [{"name": "older"}])

    def test_malformed_runner_inventory_is_not_silently_treated_as_idle(self):
        for raw in (
            {},
            {"models": {}},
            {"models": [None]},
            {"models": [{"name": 3}]},
            {"models": [{"name": "m", "size": True}]},
            {"models": [{"name": "m", "size_vram": -1}]},
            {"models": [{"name": "m", "expires_at": False}]},
            {"models": [{"name": "m"}] * 129},
        ):
            with (
                self.subTest(raw=raw),
                patch.object(OllamaClient, "_request", return_value=raw),
                self.assertRaises(OllamaError),
            ):
                OllamaClient("http://unused").running_models()

    def test_observation_timeout_cannot_use_long_chat_timeout(self):
        for timeout in (0, -1, 3.1, 300):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                OllamaClient("http://unused").running_models(timeout=timeout)
