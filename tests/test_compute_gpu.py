"""Read-only hardware planning and local sample storage, with no real worker traffic."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_compute

from jarvis import compute_gpu as gpu
from jarvis import compute_metrics as metrics
from jarvis import compute_nodes as nodes

RAW = ["NVIDIA GeForce GTX 1060 6GB", "6144", "5259", "0", "40", "6.12", "120", "808", "6.1"]
CARD = metrics._gpu_row(RAW)
MEASURED = dict(elapsed_s=10.1, peak_gpu_c=53, min_free_mib=582, hashes_per_second=14000000.0)


def worker(card=CARD, **changes):
    doc = dict(
        id="cedar",
        label="Lab PC",
        state="online",
        kind="pc",
        profiles=["compression", "gpu-copy"],
        busy=False,
        telemetry=dict(test_compute.SAMPLE, gpus=[card]),
    )
    return dict(doc, **changes)


class GpuTests(unittest.TestCase):
    def test_only_one_nvidia_card_qualifies_even_on_hybrid_systems(self):
        intel = dict(name="Intel Graphics", vendor="Intel", kind="integrated", idle_pct=98)
        amd = dict(name="AMD GPU", vendor="AMD", kind="discrete")
        for cards, state in (
            ([intel], "unsupported"),
            ([amd], "unsupported"),
            ([intel, CARD], "available"),
            ([CARD, intel, amd], "available"),
            ([CARD, intel, CARD], "unsupported"),
            ([dict(CARD, vendor="AMD")], "unsupported"),
            ([dict(CARD, kind="integrated")], "unsupported"),
            ([intel, dict(CARD, gpu_c=68)], "hot"),
        ):
            with self.subTest(cards=cards):
                device = worker(telemetry=dict(test_compute.SAMPLE, gpus=cards))
                row = gpu.readiness(device, "Quantus")
                self.assertEqual(row["state"], state)
                if state == "available":
                    self.assertEqual(row["gpu"], CARD["name"])

    def test_driver_free_accounts_for_reservations(self):
        sample = metrics.normalize(worker()["telemetry"])
        self.assertEqual(sample["gpus"][0], CARD)
        row = gpu.readiness(worker(), "Quantus")
        self.assertTrue(row["exact"])
        self.assertEqual(row["free_mib"], 808)
        self.assertEqual(row["state"], "available")
        self.assertEqual(gpu.readiness(worker(), "Etchash")["state"], "insufficient")

    def test_legacy_memory_is_bound_never_clearance(self):
        row = gpu.readiness(worker(metrics._gpu_row(RAW[:7])), "Quantus")
        self.assertFalse(row["exact"])
        self.assertEqual(row["free_mib"], 885)
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(
            gpu.readiness(worker(dict(CARD, vram_free_mib=609)), "Quantus")["state"], "insufficient"
        )

    def test_fallback_to_old_query(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(metrics, "_PROC", Path(temp)),
            patch.object(metrics.subprocess, "run") as call,
        ):
            call.side_effect = [
                subprocess.CalledProcessError(1, ["test"]),
                SimpleNamespace(stdout=(",".join(RAW[:7]) + "\n").encode()),
            ]
            rows = metrics._gpus()
            self.assertEqual(rows, [metrics._gpu_row(RAW[:7])])
            self.assertEqual(call.call_count, 2)
            self.assertIn("memory.free", call.call_args_list[0].args[0][1])

    def test_unknown_and_invalid_fields_fail_safe(self):
        for change in [
            dict(vram_free_mib=True),
            dict(vram_free_mib=886),
            dict(compute_cap=6.1),
            dict(compute_cap="6.1 misuse"),
            dict(other=1),
        ]:
            with self.assertRaises(ValueError):
                metrics.normalize(worker(dict(CARD, **change))["telemetry"])
        self.assertIsNone(metrics._gpu_row(RAW[:7] + ["invalid", "6.1"])["vram_free_mib"])
        self.assertIsNone(metrics._gpu_row(RAW[:7] + ["999", "6.1"])["vram_free_mib"])

    def test_profiles_never_override_busy_or_stopped_controls(self):
        for changed, state in [
            (dict(busy=True), "busy"),
            (dict(profiles=["compression"]), "paused"),
            (dict(state="disabled"), "paused"),
            (dict(state="expired"), "paused"),
            (dict(state="offline"), "offline"),
            (dict(telemetry=None), "unknown"),
        ]:
            self.assertEqual(gpu.readiness(worker(**changed), "Quantus")["state"], state)
        self.assertEqual(gpu.readiness(worker(), "Quantus", True)["state"], "paused")
        for change, state in [
            (dict(compute_cap="8.9"), "unsupported"),
            (dict(name="AMD"), "unsupported"),
            (dict(gpu_pct=20), "busy"),
            (dict(gpu_c=65), "hot"),
            (dict(gpu_pct=None), "unknown"),
        ]:
            self.assertEqual(gpu.readiness(worker(dict(CARD, **change)), "Quantus")["state"], state)

    def test_sample_bound_to_current_registration_and_never_becomes_cpu_rate(self):
        with tempfile.TemporaryDirectory() as temp:
            reg = nodes.Registry(SimpleNamespace(home=temp))
            test_compute.add_worker(reg.root, profiles=["compression", "gpu-copy"])
            item, stamp = reg._read("cedar", with_stamp=True)
            row = gpu.readiness(worker(), "Quantus")
            gpu.save(reg.root, item, stamp, row, MEASURED)
            self.assertIsNone(gpu.snapshot(reg, [worker()], False)[0]["wildrig"])
            gpu.save(reg.root, item, stamp, row, dict(MEASURED, min_free_mib=777), wildrig=True)
            result = gpu.snapshot(reg, [worker(), dict(kind="host")], False)
            self.assertEqual(result[0]["wildrig"]["min_free_mib"], 777)
            self.assertNotIn("wildrig", result[1])
            self.assertEqual(len(result), 2)
            self.assertEqual(result[0]["sample"]["min_free_mib"], 582)
            self.assertNotIn("sample", result[1])
            self.assertFalse((reg.root / "rates.json").exists())
            path = reg.root / "gpu-cedar.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("token", path.read_text())
            config = reg.root / "devices" / "cedar" / "device.json"
            config.write_text(json.dumps(dict(json.loads(config.read_text()), token="cd" * 32)))
            self.assertIsNone(gpu.snapshot(reg, [worker()], False)[0]["sample"])
            self.assertIsNone(gpu.snapshot(reg, [worker()], False)[0]["wildrig"])
            with self.assertRaises(ValueError):
                gpu.save(reg.root, item, stamp, row, MEASURED)

    def test_invalid_samples_rejected(self):
        for change in (
            dict(elapsed_s=1),
            dict(peak_gpu_c=78),
            dict(address="bogus"),
            dict(min_free_mib=255),
            dict(hashes_per_second=True),
            dict(hashes_per_second=float("nan")),
        ):
            self.assertFalse(gpu.valid_sample(dict(MEASURED, **change), 6144))
