"""Synthetic token estimates and the authenticated, non-mutating sizing endpoint."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis import model_capacity as capacity
from jarvis import model_controls, qwen4
from jarvis.web import LocalServer, WebApp

GIB = 1 << 30
CPU = {"state": "unavailable", "devices": []}
PATH = "/api/model-capacity"


def metadata(**overrides):
    fields = dict(
        name="fixture:8b",
        size_bytes=8 * GIB,
        quantization="Q8_0",
        context_length=262144,
        architecture="llama",
        block_count=32,
        head_count=32,
        kv_heads=8,
        embedding_length=4096,
        loaded_context=None,
    )
    return {**fields, **overrides}


def gpu(used):
    device = dict(name="Fixture GPU", total_vram_bytes=8 * GIB, used_vram_bytes=used)
    return dict(state="observed", devices=[device])


def estimate(*, free=14 * GIB, accelerator=CPU, native=False, **fields):
    hardware = dict(total_ram_bytes=32 * GIB, available_ram_bytes=free)
    return capacity.estimate(metadata(**fields), hardware, accelerator, native=native)


class SizingTests(unittest.TestCase):
    def test_gqa_cache_and_runtime_reserve_with_power_of_two_rounding(self):
        # 32 layers x 8 KV heads x two 128-wide vectors x two bytes (FP16).
        result = estimate()
        self.assertEqual(result["cache_bytes_per_token"], 131072)
        self.assertEqual(result["reserve_bytes"], 5 * GIB)
        self.assertEqual(result["fresh_context"], 8192)
        self.assertIsNone(result["loaded_context"])
        self.assertEqual(result["proposal"], {"context_tokens": 8192, "response_tokens": 2048})
        self.assertEqual(estimate(free=14 * GIB - 1)["fresh_context"], 4096)
        self.assertEqual(estimate(context_length=7000)["fresh_context"], 4096)
        self.assertEqual(estimate(free=13 * GIB + GIB // 8)["fresh_context"], 1024)
        self.assertIsNone(estimate(free=13 * GIB + GIB // 8 - 1)["proposal"])

    def test_hybrid_kv_widths_only_reduce_cost_for_recognized_architectures(self):
        hybrid = dict(
            full_attention_interval=4,
            head_count=16,
            kv_heads=4,
            key_length=256,
            value_length=256,
        )
        for name in ("qwen35", "qwen35moe", "qwen3next"):
            result = estimate(architecture=name, **hybrid)
            self.assertEqual(result["cache_bytes_per_token"], 32768)
            self.assertEqual(result["fresh_context"], 32768)
        self.assertEqual(estimate(**hybrid)["cache_bytes_per_token"], 131072)
        hybrid.update(architecture="qwen35", value_length=128, block_count=33)
        self.assertEqual(estimate(**hybrid)["cache_bytes_per_token"], 9 * 4 * 384 * 2)
        self.assertIsNone(
            estimate(block_count=3, architecture="qwen35", full_attention_interval=4)["proposal"]
        )

    def test_missing_or_invalid_dimensions_do_not_invent_capacity(self):
        for change in (
            {"kv_heads": None},
            {"context_length": None},
            {"head_count": True},
            {"kv_heads": 33},
            {"embedding_length": 4097},
            {"block_count": 0},
            {"key_length": -1},
            {"value_length": 65537},
            {"free": None},
        ):
            with self.subTest(change=change):
                data = estimate(**change)
                self.assertIsNone(data["fresh_context"])
                self.assertIsNone(data["proposal"])
                self.assertTrue(data["reason"])

    def test_no_vram_pooling_for_ollama_fresh_load(self):
        for accelerator in (CPU, gpu(0)):
            result = estimate(free=12 * GIB, accelerator=accelerator)
            self.assertIsNone(result["fresh_context"])
            self.assertIsNone(result["proposal"])
            self.assertIn("RAM", result["reason"])

    def test_resident_context_and_estimate_remain_distinct(self):
        result = estimate(loaded_context=16384)
        self.assertEqual(result["loaded_context"], 16384)
        self.assertEqual(result["fresh_context"], 8192)
        self.assertEqual(result["proposal"]["context_tokens"], 16384)
        result = estimate(free=0, loaded_context=262144)
        self.assertIsNone(result["fresh_context"])
        self.assertTrue(result["reason"])
        self.assertEqual(result["loaded_context"], 262144)
        self.assertEqual(result["proposal"]["context_tokens"], model_controls.CONTEXT_TOKEN_MAX)
        self.assertEqual(result["proposal"]["response_tokens"], model_controls.RESPONSE_TOKEN_MAX)
        self.assertEqual(estimate(loaded_context=2048)["proposal"]["context_tokens"], 8192)

    def test_embedding_models_never_offer_a_chat_profile(self):
        result = estimate(embedding_only=True, loaded_context=8192)
        self.assertIsNone(result["proposal"])
        self.assertIsNone(result["fresh_context"])
        self.assertIsNone(result["loaded_context"])
        self.assertIn("chat model", result["reason"])

    def test_native_cpu_floor_and_gpu_headroom(self):
        native = dict(native=True, context_length=qwen4.MAX_CONTEXT)
        minimum = qwen4.CPU_MIN_RAM_GIB * GIB
        self.assertIsNone(estimate(free=minimum - 1, **native)["proposal"])
        cpu = estimate(free=minimum, **native)
        self.assertEqual(cpu["fresh_context"], qwen4.CPU_MAX_CONTEXT)
        self.assertEqual(cpu["scope"], "qwen4")
        self.assertEqual(cpu["app_limit"], qwen4.MAX_CONTEXT)
        self.assertIsNone(cpu["cache_bytes_per_token"])
        self.assertIsNone(
            estimate(free=(qwen4.MIN_RAM_GIB - 1) * GIB, accelerator=gpu(0), **native)["proposal"]
        )
        for used in (None, 7 * GIB):
            result = estimate(free=32 * GIB, accelerator=gpu(used), **native)
            self.assertEqual(result["fresh_context"], qwen4.STANDARD_CONTEXT)
        long = estimate(free=32 * GIB, accelerator=gpu(0), **native)
        self.assertEqual(long["fresh_context"], 262144)
        self.assertEqual(long["proposal"]["response_tokens"], model_controls.RESPONSE_TOKEN_MAX)


class CgroupTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc = root / "proc"
        self.cgroup = root / "slices"
        self.enterContext(
            patch.object(
                capacity,
                "Path",
                side_effect={
                    "/proc/self/cgroup": self.proc,
                    "/sys/fs/cgroup": self.cgroup,
                }.__getitem__,
            )
        )

    def test_ancestor_available_memory_caps_current_process(self):
        self.proc.write_text("0::/user/service\n")
        child = self.cgroup / "user" / "service"
        child.mkdir(parents=True)
        for path, maximum, used in ((child, 20, 1), (child.parent, 24, 12)):
            (path / "memory.max").write_text(str(maximum * GIB))
            (path / "memory.current").write_text(str(used * GIB))
        self.assertEqual(capacity._cgroup_available(), 12 * GIB)
        with (
            patch.object(
                capacity,
                "memory_snapshot",
                return_value={"total_bytes": 32 * GIB, "available_bytes": 22 * GIB},
            ),
            patch.object(capacity, "gpu_snapshot", return_value=CPU),
        ):
            hardware, _ = capacity._hardware()
        self.assertTrue(hardware["limited"])
        self.assertEqual(hardware["available_ram_bytes"], 12 * GIB)
        (child / "memory.current").write_text(str(22 * GIB))
        self.assertEqual(capacity._cgroup_available(), 0)
        (child / "memory.max").write_text("max")
        self.assertEqual(capacity._cgroup_available(), 12 * GIB)

    def test_unavailable_unbounded_or_unsafe_cgroup_is_unknown(self):
        self.assertIsNone(capacity._cgroup_available())
        self.cgroup.mkdir()
        (self.cgroup / "memory.max").write_text("max")
        for entry in ("0::/", "1:memory:/group", "0::/../escape", "0::/" + "deep/" * 40):
            self.proc.write_text(entry)
            self.assertIsNone(capacity._cgroup_available())
        self.proc.write_text("0::/")
        (self.cgroup / "memory.max").write_text("1234")
        (self.cgroup / "memory.current").write_text("unknown")
        self.assertIsNone(capacity._cgroup_available())


class CapacityWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.inspect = self.enterContext(
            patch.object(capacity.ollama_capacity, "inspect_model", return_value=metadata())
        )
        self.assets = self.enterContext(patch.object(qwen4, "assets", return_value=None))
        self.ram = self.enterContext(
            patch.object(
                capacity,
                "memory_snapshot",
                return_value={"total_bytes": 32 * GIB, "available_bytes": 14 * GIB},
            )
        )
        self.gpu = self.enterContext(patch.object(capacity, "gpu_snapshot", return_value=CPU))
        self.enterContext(patch.object(capacity, "_cgroup_available", return_value=None))
        self.app = WebApp(self.agent, "test-token-" * 5)
        for service in (self.app.background, self.app.learning, self.app.watcher):
            self.enterContext(patch.object(service, "start"))
        self.server = self.enterContext(LocalServer(("127.0.0.1", 0), self.app))
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def test_web_credentials_and_local_origin_required_before_any_probe(self):
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://example.org"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "example.org"},
        ):
            self.assertEqual(self.request(PATH, {"model": "fixture:8b"}, headers)[0], 403)
        self.assertEqual(self.request(PATH)[0], 404)
        self.inspect.assert_not_called()
        self.gpu.assert_not_called()

    def test_strict_post_schema_no_remote_endpoint_or_overrides(self):
        for body in (
            {},
            [],
            {"model": None},
            {"model": 123},
            {"model": []},
            {"model": ""},
            {"model": "x" * 201},
            {"model": "fixture:8b", "url": "https://example.org"},
            {"model": "fixture:8b", "scope": "qwen4"},
            {"model": "fixture:8b", "prompt": "do not run"},
        ):
            status, raw, _ = self.request(PATH, body)
            self.assertEqual(status, 400)
            self.assertEqual(set(json.loads(raw)), {"error"})
        self.inspect.assert_not_called()
        self.gpu.assert_not_called()

    def test_uninstalled_native_or_ollama_model_has_no_fallback(self):
        self.assertEqual(self.request(PATH, {"model": qwen4.MODEL})[0], 400)
        self.inspect.assert_not_called()
        self.inspect.side_effect = ValueError("Model is not installed")
        self.assertEqual(self.request(PATH, {"model": "fixture:missing"})[0], 400)
        self.inspect.assert_called_once_with(self.agent, "fixture:missing")
        self.gpu.assert_not_called()

    def test_native_resident_context_belongs_only_to_selected_checkpoint(self):
        self.assets.return_value = (self.root / "fake", self.root / "fake-model")
        with patch.object(
            self.app.warm, "snapshot", return_value={"name": qwen4.MODEL, "context_tokens": 65536}
        ):
            for name, loaded in ((qwen4.MODEL, 65536), (qwen4.ABLITERATED_MODEL, None)):
                status, raw, _ = self.request(PATH, {"model": name})
                self.assertEqual(status, 200)
                data = json.loads(raw)
                self.assertEqual(data["model"], name)
                self.assertEqual((data["provider"], data["scope"]), ("native", "qwen4"))
                self.assertEqual(data["loaded_context"], loaded)
                self.assertIsNone(data["fresh_context"])
                self.assertEqual(bool(data["proposal"]), bool(loaded))
                self.assertEqual(
                    data["size_bytes"], sum(size for size, _ in qwen4.CHECKPOINTS[name].shards)
                )
        self.inspect.assert_not_called()

    def test_read_only_allowlist_does_not_apply_budget_load_or_generate(self):
        def settings():
            with self.db.connect() as db:
                return db.execute("SELECT name,value FROM app_settings ORDER BY name").fetchall()

        before = settings()
        self.inspect.assert_not_called()
        self.inspect.return_value["template"] = "private-fixture"
        with (
            patch.object(self.app, "load") as load,
            patch.object(self.provider, "models") as inventory,
        ):
            status, raw, headers = self.request(PATH, {"model": "fixture:8b"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn(b"private-fixture", raw)
        data = json.loads(raw)
        self.assertEqual(
            set(data),
            {
                "model",
                "provider",
                "scope",
                "hardware",
                "model_limit",
                "app_limit",
                "fresh_context",
                "loaded_context",
                "proposal",
                "reason",
                "size_bytes",
                "quantization",
                "cache_bytes_per_token",
                "reserve_bytes",
            },
        )
        self.assertEqual(
            set(data["hardware"]),
            {
                "threads",
                "total_ram_bytes",
                "available_ram_bytes",
                "limited",
                "gpus",
                "gpu_state",
            },
        )
        self.assertEqual((data["provider"], data["scope"]), ("ollama", "shared"))
        self.assertEqual(data["proposal"], {"context_tokens": 8192, "response_tokens": 2048})
        self.inspect.assert_called_once_with(self.agent, "fixture:8b")
        load.assert_not_called()
        inventory.assert_not_called()
        self.assertEqual(self.provider.received, [])
        self.assertEqual(self.provider.embedding_calls, 0)
        self.assertEqual(before, settings())

    def test_unknown_gpu_use_is_not_reported_as_free_vram(self):
        self.gpu.return_value = gpu(None)
        status, raw, _ = self.request(PATH, {"model": "fixture:8b"})
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(raw)["hardware"]["gpus"],
            [{"name": "Fixture GPU", "total_bytes": 8 * GIB, "free_bytes": None}],
        )
