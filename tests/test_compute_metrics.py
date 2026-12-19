"""Synthetic sensor fixtures and a disposable read-only worker bridge."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import compute_metrics as metrics


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("_HWMON", "_PCI", "_PROC"):
            self.enterContext(patch.object(metrics, name, self.root / name))
        self.gpu = self.enterContext(patch.object(metrics.subprocess, "run"))
        self.gpu.return_value.stdout = (
            b"Example GPU, 6144, 5200, 0, 35, 12.67, 105.00\n"
            b"Second GPU, 2048, 11, [N/A], [N/A], [N/A], [N/A]\n"
        )

    @staticmethod
    def put(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)

    def test_metrics_include_only_explicit_fields_and_cpu_sensors(self):
        self.put(metrics._PROC / "cpuinfo", "model name : Sample Processor\nserial : SECRET")
        self.put(metrics._PROC / "meminfo", "MemTotal:  8192 kB\nMemAvailable:    6144 kB\n")
        self.put(metrics._PROC / "uptime", "99.6 31.1")
        for i, chip in enumerate(["coretemp", "k10temp", "nvme"]):
            folder = metrics._HWMON / f"hwmon{i}"
            self.put(folder / "name", chip)
            self.put(folder / "temp1_input", str(41500 + i * 10000))
            self.put(folder / "temp2_input", "invalid")
            self.put(folder / "temp3_input", "655350")
            self.put(folder / "temp4_max", "100000")
            self.put(folder / "temp4_crit", "100000")
        with patch.object(metrics.os, "cpu_count", return_value=12):
            result = metrics.snapshot()
        self.assertEqual(result, metrics.normalize(result))
        self.assertEqual(result["threads"], 12)
        self.assertEqual(result["cpu"], "Sample Processor")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertEqual(result["ram_total_mib"], 8)
        self.assertEqual(result["ram_available_mib"], 6)
        self.assertEqual(result["uptime_s"], 99)
        self.assertEqual(result["cpu_c"], 51.5)
        self.assertEqual(result["gpus"][0]["gpu_pct"], 0)
        self.assertEqual(result["gpus"][0]["watts"], 12.67)
        self.assertEqual(result["gpus"][0]["vram_used_mib"], 5200)
        self.assertIsNone(result["gpus"][1]["watts"])
        self.assertIsNone(result["gpus"][1]["gpu_c"])
        self.assertIsNone(result["gpus"][1]["gpu_pct"])
        self.assertEqual(self.gpu.call_args.args[0][0], "/usr/bin/nvidia-smi")
        self.assertLess(self.gpu.call_args.kwargs["timeout"], 1.0)
        self.assertNotIn("shell", self.gpu.call_args.kwargs)

    def test_package_max_for_coretemp(self):
        folder = metrics._HWMON / "hwmon3"
        self.put(folder / "name", "coretemp\n")
        self.put(folder / "temp1_input", "68000")
        self.put(folder / "temp2_input", "73500")
        self.assertEqual(metrics._temperature(), 73.5)

    def test_proc_load_excludes_duplicate_guest_and_does_not_count_iowait_as_busy(self):
        self.put(metrics._PROC / "stat", "cpu 10 0 5 20 5 0 0 0 88 10\ncpu0 9 9")
        start = metrics._cpu_time()
        self.assertEqual(start, (40, 25))
        self.put(metrics._PROC / "stat", "cpu 15 0 5 28 12 0 0 0 99 17")
        self.assertEqual(metrics._load(start, metrics._cpu_time()), 25)
        for end in (None, start, (4, 4), (66, 52), (60, 12)):
            with self.subTest(end=end):
                self.assertIsNone(metrics._load(start, end))

    def test_missing_or_bad_readings_stay_unknown(self):
        self.put(metrics._PROC / "meminfo", "MemTotal: 16384 kB\nMemAvailable: 999999999 kB")
        self.put(metrics._PROC / "uptime", "inf 3")
        for exc in (FileNotFoundError(), subprocess.TimeoutExpired("fixture", 0.6)):
            with self.subTest(exc=exc):
                self.gpu.side_effect = exc
                result = metrics.snapshot()
                self.assertEqual(result["gpus"], [])
                self.assertIsNone(result["cpu"])
                self.assertIsNone(result["cpu_c"])
                self.assertIsNone(result["cpu_pct"])
                self.assertIsNone(result["ram_available_mib"])
                self.assertIsNone(result["uptime_s"])

    def test_gpu_malformed_and_wake_spike(self):
        self.gpu.return_value.stdout = b"Example, 100, 500, 110, NaN, 590, 75"
        (card,) = metrics._gpus()
        for key in ("vram_used_mib", "gpu_pct", "gpu_c", "watts"):
            self.assertIsNone(card[key])
        for data in (b"short", b"x" * 32769, b"gpu,1,2,3,4,5,6\n" * 17):
            self.gpu.return_value.stdout = data
            self.assertEqual(metrics._gpus(), [])

    def test_driver_inventory_does_not_wake_idle_gpu_or_leak_identifiers(self):
        self.put(metrics._PCI / "slot/power/runtime_status", "suspended")
        self.put(
            metrics._PROC / "driver/nvidia/gpus/slot/information",
            "Model: Example Card\nGPU UUID: SECRET\n",
        )
        result = metrics.snapshot()
        self.gpu.assert_not_called()
        (gpu,) = result["gpus"]
        self.assertEqual(gpu["name"], "Example Card")
        self.assertTrue(all(v is None for k, v in gpu.items() if k != "name"))
        self.assertNotIn("SECRET", json.dumps(result))

    def test_normalization_rejects_untrusted_data(self):
        sample = metrics.snapshot()
        for update in (
            dict(cpu="Call\nme"),
            dict(cpu="<script>"),
            dict(cpu="x" * 145),
            dict(threads=False),
            dict(threads=0),
            dict(cpu_pct=float("nan")),
            dict(cpu_c=float("inf")),
            dict(cpu_c=True),
            dict(threads="12"),
            dict(cpu_pct=101),
            dict(cpu_pct=-1),
            dict(ram_available_mib=90, ram_total_mib=89),
            dict(uptime_s=1.0),
            dict(hostname="SECRET"),
            dict(gpus=None),
            dict(gpus=sample["gpus"] * 9),
            dict(gpus=[{"name": "invalid"}]),
            dict(gpus=[None]),
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                metrics.normalize(dict(sample, **update))
        for update in (
            dict(name="\x00"),
            dict(watts=1e50),
            dict(gpu_pct=False),
            dict(vram_total_mib=100),
            dict(gpu_c=999),
            dict(serial="SECRET"),
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                metrics.normalize(dict(sample, gpus=[dict(sample["gpus"][0], **update)]))
        for bad in (None, [], {}, {"telemetry": sample}):
            with self.assertRaises(ValueError):
                metrics.normalize(bad)
