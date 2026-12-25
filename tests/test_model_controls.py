"""Model policy persistence, resource fallback and authenticated preferences."""

import dataclasses
import json
import threading
import unittest
from unittest.mock import patch

import test_release

from jarvis import qwen4
from jarvis.database import Database
from jarvis.model_controls import (
    apply_token_budget,
    read_policy,
    read_token_budget,
    save_policy,
    save_token_budget,
    snapshot,
)
from jarvis.model_tiers import TIERS
from jarvis.ollama import OllamaClient
from jarvis.routing import MODELS, ModelRouter
from jarvis.web import LocalServer, WebApp

FAST = TIERS["fast"]["model"]
BALANCED = TIERS["balanced"]["model"]
HEAVY = TIERS["heavy"]["model"]
INSTALLED = [FAST, BALANCED, HEAVY, *MODELS]


class ProfileRoutingTests(unittest.TestCase):
    def choose(self, prompt, memory=40, policy="adaptive", installed=None, **kwargs):
        return ModelRouter().choose(
            prompt,
            INSTALLED if installed is None else installed,
            MODELS[1],
            memory_gib=memory,
            policy=policy,
            **kwargs,
        )

    def test_adaptive_tasks_and_followup_preserve_coder_route(self):
        for prompt, expected in [
            ("Hello", FAST),
            ("Tell me about Cedar", BALANCED),
            ("Analyze Cedar tradeoffs", HEAVY),
            ("Debug this Python function", MODELS[2]),
        ]:
            with self.subTest(prompt=prompt):
                route = self.choose(prompt)
                self.assertEqual(route.model, expected)
                self.assertEqual(route.policy, "adaptive")
        self.assertEqual(self.choose("continue", previous="Debug Python").model, MODELS[2])
        self.assertEqual(self.choose("Tell me about Cedar", previous="Hello").model, BALANCED)
        self.assertEqual(self.choose("Hello", previous="Debug Python").model, FAST)

    def test_heavy_auto_falls_back_by_ram_and_records_choice(self):
        for memory, expected in [(40, HEAVY), (12, BALANCED), (6, FAST)]:
            route = self.choose("Analyze Cedar", memory=memory)
            self.assertEqual(route.model, expected)
            self.assertEqual(route.requested, HEAVY)
            self.assertEqual(route.available_memory_gib, memory)
            self.assertEqual(route.fallback, expected != HEAVY)
        self.assertIn("RAM headroom", self.choose("Analyze Cedar", memory=12).reason)

    def test_smaller_preferences_never_escalate_and_missing_profiles_fall_back(self):
        self.assertEqual(self.choose("Analyze code", policy="fast").model, FAST)
        self.assertEqual(self.choose("Analyze code", policy="balanced").model, BALANCED)
        route = self.choose("Analyze", policy="heavy", installed=[FAST, MODELS[0]])
        self.assertEqual(route.model, FAST)
        self.assertTrue(route.fallback)
        with self.assertRaises(ValueError):
            self.choose("Analyze", policy="fast", installed=[HEAVY])
        self.assertEqual(self.choose("Hello", installed=list(MODELS)).model, MODELS[0])
        self.assertEqual(
            self.choose("Tell me about Cedar", installed=list(MODELS)).model, MODELS[1]
        )
        self.assertEqual(
            self.choose("Debug Python", installed=[FAST, BALANCED, HEAVY]).model, BALANCED
        )

    def test_manual_heavy_is_rejected_below_floor_without_silent_replacement(self):
        with self.assertRaisesRegex(ValueError, "36 GiB"):
            self.choose("Hello", memory=35.9, override=HEAVY)
        self.assertEqual(self.choose("Hello", memory=36, override=HEAVY).model, HEAVY)
        # Original manual routes retain the existing escape hatch.
        self.assertEqual(self.choose("Hello", memory=1, override=MODELS[3]).model, MODELS[3])
        with self.assertRaises(ValueError):
            self.choose("Hello", policy="invalid")


class PreferenceTests(test_release.Fixture):
    def test_read_does_not_write_and_preferences_survive_reopening(self):
        self.assertEqual(read_policy(self.db), "classic")
        with self.db.connect() as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM app_settings").fetchone()[0], 0
            )
            connection.execute("INSERT INTO app_settings VALUES ('imports_paused','true')")
        save_policy(self.db, "balanced")
        self.assertEqual(read_policy(Database(self.db.path)), "balanced")
        with self.db.connect() as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT value FROM app_settings WHERE name='imports_paused'"
                ).fetchone()[0],
                "true",
            )
        for invalid in (None, False, [], "unknown", {"policy": "fast"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                save_policy(self.db, invalid)
        self.assertEqual(read_policy(self.db), "balanced")

    def test_token_budgets_persist_validate_and_apply_to_the_agent(self):
        self.assertEqual(
            read_token_budget(self.db, 8192, 2048),
            {"context_tokens": 8192, "response_tokens": 2048},
        )
        budget = save_token_budget(self.db, 16384, 4096)
        self.assertEqual(budget, {"context_tokens": 16384, "response_tokens": 4096})
        self.assertEqual(
            read_token_budget(Database(self.db.path), 8192, 2048),
            {"context_tokens": 16384, "response_tokens": 4096},
        )
        for context_tokens, response_tokens in (
            (True, 128),
            (1024, False),
            (1000, 128),
            (16384, 32769),
            (2048, 2048),
        ):
            with self.subTest(context_tokens=context_tokens, response_tokens=response_tokens):
                with self.assertRaises(ValueError):
                    save_token_budget(self.db, context_tokens, response_tokens)
        before_chars = self.agent.settings.context_chars
        defaults = (self.agent.settings.context_tokens, before_chars)
        provider = OllamaClient("http://127.0.0.1:11434")
        self.agent.ollama = provider
        apply_token_budget(self.agent, budget, defaults)
        self.assertEqual(self.agent.settings.context_tokens, 16384)
        self.assertEqual(self.agent.settings.response_tokens, 4096)
        self.assertEqual(self.agent.settings.context_chars, before_chars * 2)
        self.assertEqual(provider.context_tokens, 16384)
        self.assertEqual(provider.response_tokens, 4096)

    def test_invalid_saved_allocation_can_be_repaired_from_settings(self):
        with self.db.connect() as connection:
            connection.execute("INSERT INTO app_settings VALUES ('context_tokens','invalid')")
        app = WebApp(self.agent, "test-token-" * 5)
        self.assertEqual(app.agent.settings.context_tokens, 8192)
        save_token_budget(self.db, 16384, 4096)
        self.assertEqual(read_token_budget(self.db, 8192, 2048)["context_tokens"], 16384)

    def test_snapshot_is_read_only_and_handles_provider_outage(self):
        with (
            patch(
                "jarvis.model_controls.memory_snapshot",
                return_value={"total_gib": 24, "available_gib": 12},
            ),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
        ):
            data = snapshot(self.agent)
        self.assertEqual(data["policy"], "classic")
        self.assertEqual(data["token_budget"], {"context_tokens": 8192, "response_tokens": 2048})
        self.assertEqual(data["recommended_tokens"], "roomy")
        self.assertFalse(next(p for p in data["profiles"] if p["id"] == "heavy")["ram_ready"])
        self.assertEqual(self.provider.embedding_calls, 0)
        self.assertEqual(self.provider.received, [])
        with (
            patch.object(self.provider, "models", side_effect=RuntimeError("Offline")),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
        ):
            data = snapshot(self.agent)
        self.assertEqual(data["ollama_error"], "Local model service status is unavailable.")
        self.assertFalse(any(p["installed"] for p in data["profiles"]))

    def test_agent_reads_new_preference_each_turn_and_persists_route_metadata(self):
        self.agent.settings = dataclasses.replace(self.settings, auto_route=True)
        conversation = self.agent.new_conversation("Model preference test")
        save_policy(self.db, "fast")
        with (
            patch.object(self.provider, "models", return_value=INSTALLED),
            patch("jarvis.routing.available_memory_gib", return_value=12),
            patch(
                "jarvis.readiness.memory_snapshot",
                return_value={"state": "observed", "total_gib": 32, "available_gib": 12},
            ),
        ):
            self.agent.ask("Hello", conversation, lambda *_: False)
            save_policy(self.db, "heavy")
            self.agent.ask("Continue", conversation, lambda *_: False)
        routes = [turn["route"] for turn in self.db.transcript(conversation)["turns"]]
        self.assertEqual(routes[0]["model"], FAST)
        self.assertEqual(routes[1]["model"], BALANCED)
        self.assertEqual(routes[1]["requested"], HEAVY)
        self.assertEqual(routes[1]["policy"], "heavy")
        self.assertTrue(routes[1]["fallback"])

    def test_manual_guard_precedes_inference_and_conversation_writes(self):
        conversation = self.agent.new_conversation("Low memory test")
        with (
            patch.object(self.provider, "models", return_value=INSTALLED),
            patch("jarvis.routing.available_memory_gib", return_value=12),
            patch(
                "jarvis.readiness.memory_snapshot",
                return_value={"state": "observed", "total_gib": 32, "available_gib": 12},
            ),
            self.assertRaises(ValueError),
        ):
            self.agent.ask("Hello", conversation, lambda *_: False, model=HEAVY)
        self.assertFalse(self.provider.received)
        self.assertEqual(self.db.history(conversation), [])
        self.assertEqual(self.db.transcript(conversation)["turns"], [])


class ModelPreferenceWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "test-token-" * 5)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_chat_status_includes_both_saved_allocations_without_hardware_probe(self):
        shared = save_token_budget(self.db, 16384, 4096)
        native = save_token_budget(self.db, 131072, 8192, native=True)
        with (
            patch("jarvis.model_controls.memory_snapshot") as ram,
            patch("jarvis.model_controls.gpu_snapshot") as gpu,
        ):
            code, content, _ = self.request("/api/status")
        self.assertEqual(code, 200)
        data = json.loads(content)
        self.assertEqual(data["token_budget"], shared)
        self.assertEqual(data["qwen4_budget"], native)
        ram.assert_not_called()
        gpu.assert_not_called()

    def test_qwen_estimate_accounts_for_its_own_loaded_window_without_saving(self):
        saved = save_token_budget(self.db, qwen4.MAX_CONTEXT, 32768, native=True)
        gpu = {
            "state": "observed",
            "devices": [
                {"name": "Fixture", "total_vram_bytes": 6 << 30, "used_vram_bytes": 5 << 30}
            ],
        }
        ram = {"total_gib": 48, "available_gib": 24}
        slot = dict(name=qwen4.ABLITERATED_MODEL, context_tokens=65536, idle_seconds_left=60)
        with (
            patch.object(self.agent, "warm", self.app.warm),
            patch.object(self.app.warm, "snapshot") as warm,
            patch.object(self.provider, "models", return_value=[slot["name"], FAST]),
            patch("jarvis.model_controls.memory_snapshot", return_value=ram),
            patch("jarvis.model_controls.gpu_snapshot", return_value=gpu),
        ):
            for idle, expected in (
                (slot, 65536),
                (dict(slot, context_tokens=131072), 131072),
                (dict(slot, name=FAST), 32768),
                (dict(slot, idle_seconds_left=0), 32768),
                (None, 32768),
            ):
                with self.subTest(idle=idle):
                    warm.return_value = idle
                    code, body, _ = self.request("/api/model-settings")
                    self.assertEqual(code, 200)
                    data = json.loads(body)
                    self.assertEqual(data["qwen4_context_max"], expected)
                    self.assertEqual(data["qwen4_budget"], saved)
            warm.return_value = slot
            ram["available_gib"] = 40
            gpu["devices"][0]["used_vram_bytes"] = 0
            self.assertEqual(snapshot(self.agent)["qwen4_context_max"], qwen4.MAX_CONTEXT)
        self.assertEqual(read_token_budget(self.db, 8192, 2048, native=True), saved)
        self.assertEqual(self.provider.received, [])

    def test_parked_runner_cannot_raise_the_floor_above_a_new_user_limit(self):
        # Another process can lower the budget before this app releases its slot.
        save_token_budget(self.db, 65536, 8192, native=True)
        slot = dict(name=qwen4.MODEL, context_tokens=131072, idle_seconds_left=60)
        with (
            patch.object(self.agent, "warm", self.app.warm),
            patch.object(self.app.warm, "snapshot", return_value=slot),
            patch.object(self.provider, "models", return_value=[slot["name"]]),
            patch(
                "jarvis.model_controls.memory_snapshot",
                return_value={"total_gib": 48, "available_gib": 24},
            ),
        ):
            data = snapshot(self.agent, gpu={"state": "observed", "devices": []})
        self.assertEqual(data["qwen4_context_max"], 65536)

    def test_settings_require_auth_and_validate_writes(self):
        self.assertEqual(self.request("/api/model-settings", headers={"Authorization": ""})[0], 403)
        self.assertEqual(
            self.request("/api/model-settings", {"policy": "heavy"}, headers={"Authorization": ""})[
                0
            ],
            403,
        )
        self.assertEqual(self.request("/api/model-settings", {"policy": "adaptive"})[0], 200)
        self.assertEqual(json.loads(self.request("/api/model-settings")[1])["policy"], "adaptive")
        status, response, _headers = self.request(
            "/api/model-settings", {"context_tokens": 16384, "response_tokens": 4096}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(response)["token_budget"],
            {"context_tokens": 16384, "response_tokens": 4096},
        )
        self.assertEqual(self.app.agent.settings.context_tokens, 16384)
        self.assertEqual(self.app.agent.settings.response_tokens, 4096)
        for body in (
            {"context_tokens": 1024},
            {"context_tokens": 1024, "response_tokens": 1024},
            {"context_tokens": 16384, "response_tokens": 32769},
            {"context_tokens": True, "response_tokens": 128},
            {"context_tokens": 4096, "response_tokens": 512, "extra": True},
            {"policy": "balanced", "context_tokens": 8192, "response_tokens": 1024},
        ):
            self.assertEqual(self.request("/api/model-settings", body)[0], 400)
        with self.app.lock:
            self.app.active = "active-test-turn"
        try:
            self.assertEqual(
                self.request(
                    "/api/model-settings", {"context_tokens": 8192, "response_tokens": 1024}
                )[0],
                400,
            )
        finally:
            with self.app.lock:
                self.app.active = None
        for body in (
            {"policy": False},
            {"policy": []},
            {"policy": "invalid"},
            {"policy": "fast", "extra": True},
            {},
        ):
            self.assertEqual(self.request("/api/model-settings", body)[0], 400)
        self.assertEqual(read_policy(self.db), "adaptive")

    def test_tools_catalog_matches_executor_and_requires_authentication(self):
        self.assertEqual(self.request("/api/tools", headers={"Authorization": ""})[0], 403)
        status, body, _ = self.request("/api/tools")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["tools"], [s["function"] for s in self.agent.tools.schemas])
        self.assertEqual(data["workspace"], str(self.agent.tools.workspace))
        self.assertEqual(data["inbox"], str(self.settings.inbox))

    def test_unload_requires_idle_runner_and_exact_model(self):
        import fcntl

        with patch.object(self.provider, "unload", create=True) as unload:
            payload = {"model": FAST}
            self.assertEqual(
                self.request("/api/model-unload", payload, headers={"Authorization": ""})[0], 403
            )
            with open(str(self.db.path) + ".agent.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(self.request("/api/model-unload", payload)[0], 400)
            unload.assert_not_called()
            self.assertEqual(self.request("/api/model-unload", payload)[0], 200)
            unload.assert_called_once_with(FAST)

    def test_ollama_unload_checks_loaded_names_and_confirmation(self):
        client = OllamaClient("http://127.0.0.1:11434")
        with (
            patch.object(client, "running_models", return_value=[{"name": FAST}]),
            patch.object(
                client, "_request", return_value={"done": True, "done_reason": "unload"}
            ) as request,
        ):
            with self.assertRaises(ValueError):
                client.unload("missing")
            request.assert_not_called()
            client.unload(FAST)
            request.assert_called_once_with(
                "POST", "/api/generate", {"model": FAST, "keep_alive": 0, "stream": False}
            )
