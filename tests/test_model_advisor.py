"""Local model recommendations under synthetic Linux memory and provider conditions."""

import json
import unittest
from unittest.mock import patch

import test_release

from jarvis import model_advisor as advisor
from jarvis import model_controls, qwen4

GIB = 1 << 30
CPU = {"state": "unavailable", "devices": []}
NATIVE = (qwen4.MODEL, qwen4.ABLITERATED_MODEL)
LIGHT = "qwen3.5:4b-q4_K_M"
MID = "qwen3.5:9b-q4_K_M"


def gpu(*capacities, used=0):
    return {
        "state": "observed",
        "devices": [
            {
                "name": f"Card {index}",
                "total_vram_bytes": value * GIB,
                "used_vram_bytes": used * GIB,
            }
            for index, value in enumerate(capacities)
        ],
    }


def picks(ram=48, *, free=40, device=CPU, models=(), policy="classic", idle=None, error=False):
    return advisor.recommend(
        {"total_gib": ram, "available_gib": free},
        device,
        models,
        policy,
        idle,
        provider_error=error,
    )["picks"]


class AdvisorTests(unittest.TestCase):
    def test_unknown_and_insufficient_ram_never_offer_a_load_or_download(self):
        for total in (None, 0, -1, False, "48", float("inf"), float("nan"), 10**400, 2):
            with self.subTest(total=total):
                data = picks(total, device=gpu(24), models=NATIVE)
                json.dumps(data, allow_nan=False)
                for choice in data.values():
                    self.assertFalse(choice["can_use"])
                    self.assertFalse(choice["model"])
                    self.assertFalse(choice["action"])
                    self.assertIsNone(choice["context"])
                    self.assertTrue(choice["reason"])

    def test_cpu_choices_for_small_machines(self):
        for ram, tag in ((3, "qwen3.5:0.8b-q8_0"), (4, "qwen3.5:2b-q4_K_M"), (8, LIGHT), (16, MID)):
            with self.subTest(ram=ram):
                result = picks(ram, free=ram - 1)["balanced"]
                self.assertEqual(result["model"], tag)
                self.assertEqual(result["action"], "ollama pull " + tag)
                self.assertEqual(result["source"], "https://ollama.com/library/" + tag)
                self.assertFalse(result["installed"])
                self.assertFalse(result["can_use"])

    def test_cpu_goals_are_distinct_and_coding_handles_larger_machines(self):
        choices = picks(32, free=28)
        self.assertEqual(set(choices), {"balanced", "fast", "coding"})
        self.assertEqual(choices["fast"]["model"], LIGHT)
        self.assertEqual(choices["balanced"]["model"], "qwen3.5:35b-a3b-q4_K_M")
        self.assertEqual(choices["coding"]["model"], "qwen3-coder:30b-a3b-q4_K_M")
        coder = picks(64, free=60)["coding"]
        self.assertEqual(coder["model"], "qwen3-coder-next:q4_K_M")
        self.assertEqual(coder["quant"], "Q4_K_M")
        self.assertEqual(coder["kind"], "MoE")
        self.assertEqual(coder["context"], 8192)
        # The Ollama manifest requires 51,741,611,823 bytes, before cache and buffers.
        self.assertGreaterEqual(coder["size_gb"] * 1e9, 51_741_611_823)

    def test_only_observed_first_card_counts(self):
        memory = {"total_gib": 8, "available_gib": 7}
        both = advisor.recommend(memory, gpu(3, 24), [], "classic")
        self.assertEqual(both["picks"], picks(8, free=7, device=gpu(3)))
        self.assertIn("Card 0", both["hardware"])
        self.assertNotIn("Card 1", both["hardware"])
        self.assertEqual(both["picks"]["fast"]["model"], "qwen3.5:2b-q4_K_M")
        self.assertEqual(picks(8, device=gpu(24, 3))["fast"]["model"], MID)
        stale = dict(gpu(24), state="unavailable")
        self.assertEqual(picks(8, device=stale), picks(8))

    def test_invalid_device_reports_do_not_invent_gpu_memory(self):
        for devices in (None, [], [None], ["GPU"], [{}], [{"total_vram_bytes": -1}]):
            with self.subTest(devices=devices):
                state = {"state": "observed", "devices": devices}
                self.assertEqual(picks(8, device=state), picks(8))

    def test_installed_alias_is_not_assumed_to_have_the_catalog_quant(self):
        alias = "QWEN3.5:4b"
        found = picks(8, models=(alias,))["fast"]
        self.assertTrue(found["installed"])
        self.assertTrue(found["can_use"])
        self.assertEqual(found["model"], alias)
        self.assertFalse(found["action"])
        self.assertIn("quant", found["reason"].lower())
        exact = picks(8, models=(alias, LIGHT.lower()))["fast"]
        self.assertEqual(exact["model"], LIGHT.lower())
        self.assertEqual(exact["source"], "https://ollama.com/library/" + LIGHT)

    def test_missing_or_low_available_memory_blocks_even_installed_options(self):
        for free in (0, -1, None, True, "20", float("inf"), float("nan"), 1):
            with self.subTest(free=free):
                choice = picks(16, free=free, device=gpu(6), models=(MID,))["balanced"]
                self.assertTrue(choice["installed"])
                self.assertFalse(choice["action"])
                self.assertFalse(choice["can_use"])

    def test_unrelated_inventory_names_do_not_enter_actions_or_links(self):
        supplied = ("test-local-secret:latest", "qwen3.5:4b --other", None, {"name": MID})
        result = picks(16, models=supplied)
        self.assertEqual(result, picks(16))
        for item in result.values():
            self.assertEqual(item["action"], "ollama pull " + item["model"])
            self.assertEqual(item["source"], "https://ollama.com/library/" + item["model"])

    def test_reported_gpu_use_must_be_valid_before_counting_free_space(self):
        for used in (None, True, -1, 8 * GIB):
            with self.subTest(used=used):
                cards = gpu(6)
                cards["devices"][0]["used_vram_bytes"] = used
                result = picks(8, free=5, device=cards, models=(MID,))["balanced"]
                self.assertFalse(result["can_use"])

    def test_native_preference_respects_policy_when_both_exist(self):
        for policy, name in (
            ("qwen4", qwen4.MODEL),
            ("qwen4_abliterated", qwen4.ABLITERATED_MODEL),
        ):
            with self.subTest(policy=policy):
                choices = picks(device=gpu(6), models=NATIVE, policy=policy)
                for goal in ("balanced", "coding"):
                    selected = choices[goal]
                    self.assertEqual(selected["model"], name)
                    self.assertTrue(selected["can_use"])
                    self.assertEqual(selected["runtime"], "Native")
                    self.assertFalse(selected["action"])
                    self.assertEqual(selected["context"], 65536)
                    self.assertEqual(
                        selected["source"],
                        "https://huggingface.co/" + qwen4.CHECKPOINTS[name].source,
                    )

    def test_lookalike_ollama_tag_cannot_impersonate_native_runner(self):
        fake = qwen4.MODEL.upper()
        self.assertIsNone(qwen4.canonical_model(fake))
        choice = picks(device=gpu(6), models=(fake,), policy="qwen4", error=True)["balanced"]
        self.assertFalse(choice["can_use"])
        self.assertFalse(choice["installed"])
        self.assertNotIn(fake, choice["action"])

    def test_native_cpu_limit_and_gpu_pressure(self):
        cpu = picks(32, free=26, models=NATIVE)["balanced"]
        self.assertTrue(cpu["can_use"])
        self.assertEqual(cpu["context"], qwen4.CPU_MAX_CONTEXT)
        self.assertFalse(picks(32, free=23, models=NATIVE)["balanced"]["can_use"])
        cuda = picks(device=gpu(6), free=24, models=NATIVE)["balanced"]
        self.assertTrue(cuda["can_use"])
        self.assertEqual(cuda["context"], qwen4.STANDARD_CONTEXT)
        crowded = picks(device=gpu(6, used=5), models=NATIVE)["balanced"]
        self.assertFalse(crowded["can_use"])

    def test_only_matching_reusable_idle_runner_gets_credit_for_its_window(self):
        base = dict(name=qwen4.MODEL, context_tokens=16384, idle_seconds_left=60)
        options = dict(device=gpu(6, used=5), free=10, models=NATIVE, policy="qwen4")
        current = picks(**options, idle=base)["balanced"]
        self.assertTrue(current["can_use"])
        self.assertLessEqual(current["context"], base["context_tokens"])
        for changes in (
            {"name": qwen4.ABLITERATED_MODEL},
            {"idle_seconds_left": 0},
            {"idle_seconds_left": None},
            {"context_tokens": 0},
            {"same_chat_only": True, "context_tokens": 262144},
        ):
            with self.subTest(changes=changes):
                result = picks(**options, idle={**base, **changes})["balanced"]
                self.assertFalse(result["can_use"])

    def test_provider_failure_only_blocks_ollama(self):
        choices = picks(models=(*NATIVE, LIGHT), device=gpu(6), error=True)
        self.assertTrue(choices["balanced"]["can_use"])
        self.assertTrue(choices["fast"]["installed"])
        self.assertFalse(choices["fast"]["can_use"])
        self.assertFalse(choices["fast"]["action"])


class AdvisorSnapshotTests(test_release.Fixture):
    def test_read_only_snapshot_uses_supplied_inventory_and_does_not_load_a_model(self):
        memory = {"total_gib": 16, "available_gib": 12}
        with (
            patch.object(model_controls, "memory_snapshot", return_value=memory),
            patch.object(self.provider, "models", return_value=[MID]) as inventory,
        ):
            result = model_controls.snapshot(self.agent, gpu=CPU)
        inventory.assert_called_once_with()
        self.assertEqual(result["advisor"]["picks"]["balanced"]["model"], MID)
        self.assertTrue(result["advisor"]["picks"]["balanced"]["can_use"])
        self.assertFalse(self.provider.received)
        with self.db.connect() as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM app_settings").fetchone()[0], 0
            )
