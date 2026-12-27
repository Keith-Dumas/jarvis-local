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
        for name in ("_HWMON", "_PCI", "_PROC", "_DRM", "_BLOCK"):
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

    def test_drm_mixed_inventory_does_not_double_count_or_assign_dedicated_vram(self):
        card = metrics._DRM / "card0"
        self.put(card / "device/vendor", "0x8086")
        self.put(card / "device/device", "0x5912")
        self.put(card / "gt/gt0/rc6_residency_ms", "90000")
        self.put(metrics._DRM / "card0-HDMI-1/device/vendor", "0x8086")
        self.put(metrics._DRM / "card1/device/vendor", "0x10de")
        self.put(metrics._DRM / "card2/device/vendor", "0x1002")
        self.put(metrics._DRM / "card2/device/gpu_busy_percent", "67")
        self.put(metrics._DRM / "card2/device/hwmon/hwmon2/temp1_input", "32100")
        with patch.object(metrics.time, "monotonic", side_effect=[5, 6]):
            cards = metrics._drm_start()
            self.put(card / "gt/gt0/rc6_residency_ms", "90910")
            intel, amd = metrics._graphics(cards)
        self.assertEqual(intel["idle_pct"], 91)
        self.assertIsNone(intel["gpu_pct"])
        self.assertIsNone(intel["vram_total_mib"])
        self.assertEqual(intel["name"], "Intel HD Graphics 630")
        self.assertEqual(amd["gpu_pct"], 67)
        self.assertEqual(amd["gpu_c"], 32.1)
        sample = metrics.snapshot()
        self.assertEqual(len(sample["gpus"]), 4)
        for update in (
            dict(idle_pct=101),
            dict(kind="GPU"),
            dict(vendor=""),
            dict(vram_total_mib=8),
        ):
            with self.assertRaises(ValueError):
                metrics.normalize(dict(sample, gpus=[dict(intel, **update)]))

    def test_deep_idle_missing_reset_disabled_and_clock_granularity(self):
        for last in (None, (2, 50), (1.01, 102), (2, 5000)):
            self.assertIsNone(metrics._idle_pct((1, 100), last))
        self.assertEqual(metrics._idle_pct((1, 100), (2, 1102)), 100)
        self.put(metrics._DRM / "card1/power/rc6_enable", "0")
        self.put(metrics._DRM / "card1/power/rc6_residency_ms", "10")
        self.assertIsNone(metrics._idle_counter(metrics._DRM / "card1"))

    def test_sleeping_intel_gpu_is_reported_without_reading_wakeup_sensors(self):
        card = metrics._DRM / "card0"
        self.put(card / "device/vendor", "0x8086")
        self.put(card / "device/device", "0x5912")
        self.put(card / "device/power/runtime_status", "suspended")
        with patch.object(metrics, "_counter", side_effect=AssertionError("GPU wake")):
            sample = metrics.snapshot()
        row = sample["gpus"][-1]
        self.assertIs(row["suspended"], True)
        self.assertIsNone(row["idle_pct"])
        self.assertIsNone(row["gpu_pct"])
        for update in (dict(suspended=1), dict(idle_pct=99), dict(gpu_pct=0)):
            with self.assertRaises(ValueError):
                metrics.normalize(dict(sample, gpus=[dict(row, **update)]))

    def test_disk_rates_exclude_stacked_devices_and_survive_reset(self):
        disk = metrics._BLOCK / "nvme0n1"
        for name in ("nvme0n1", "nvme0n1p1", "dm-0", "loop22", "zram0", "md0", "sda1", "sdb"):
            self.put(metrics._BLOCK / name / "size", "0" if name == "sdb" else "2097152")
            self.put(metrics._BLOCK / name / "stat", "1 2 2048 2 1 2 1024 2 0 0 0")
        self.put(disk / "serial", "SECRET")
        with patch.object(metrics.time, "monotonic", side_effect=[10, 12, 13]):
            start = metrics._disk_start()
            self.put(disk / "stat", "1 2 6144 2 1 2 2048 2 0 0 0")
            (row,) = metrics._disks(start)
            self.assertEqual(
                row,
                dict(
                    name="nvme0n1",
                    kind="NVMe",
                    size_mib=1024,
                    read_mib=3,
                    write_mib=1,
                    read_mib_s=1,
                    write_mib_s=0.25,
                ),
            )
            self.put(disk / "stat", "1 2 1 2 1 2 0 2 0 0 0")
            (reset,) = metrics._disks(start)
            self.assertIsNone(reset["read_mib_s"])
            self.assertIsNone(reset["write_mib_s"])
        sample = metrics.snapshot()
        self.assertNotIn("SECRET", json.dumps(sample))
        legacy = {k: v for k, v in sample.items() if k != "drives"}
        self.assertEqual(metrics.normalize(legacy), legacy)
        for bad in (
            None,
            [row, row],
            [dict(row, name="../sda")],
            [dict(row, read_mib_s=-1)],
            [dict(row, write_mib_s=float("nan"))],
            [dict(row, serial="SECRET")],
        ):
            with self.assertRaises(ValueError):
                metrics.normalize(dict(legacy, drives=bad))
        self.put(disk / "stat", "bad")
        (missing,) = metrics._disks(metrics._disk_start())
        self.assertIsNone(missing["read_mib"])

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
