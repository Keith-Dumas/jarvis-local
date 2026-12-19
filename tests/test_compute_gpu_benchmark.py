"""Synthetic CLI output and mocked processes only. No NVIDIA, systemd or network access."""

import importlib.util
import io
import json
import socket
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy/compute/gpu_benchmark.py"
SPEC = importlib.util.spec_from_file_location("gpu_benchmark", SOURCE)
gpu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gpu)
REPORT = b"""CPU Workers: 0 (Available: 12)
GPU Devices: 1
GPU batch size: 1000000 nonces
Duration: 10 seconds
1.0s - 1.55M H/s
Total time: 10.02s
Total hashes: 15030000
Average rate: 1.50M H/s
Benchmark completed!
"""
IDLE = b"6.1, 53, 0, 812\n"
BUSY = b"6.1, 72, 98, 425\n"


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.sock = self.enterContext(
            patch.object(gpu.socket, "socket", side_effect=PermissionError)
        )
        self.enterContext(patch.object(gpu.sys, "argv", [str(SOURCE)]))
        self.enterContext(
            patch.object(gpu.tempfile, "TemporaryDirectory")
        ).return_value.__enter__.return_value = "/tmp/example"
        self.launch = self.enterContext(patch.object(gpu.subprocess, "Popen"))
        self.enterContext(patch.object(gpu.os, "set_blocking"))
        self.elapsed = 0
        self.clock = Mock()
        self.clock.monotonic.side_effect = lambda: self.elapsed
        self.clock.sleep.side_effect = self.advance
        self.enterContext(patch.object(gpu, "time", self.clock))
        self.readings = [IDLE, BUSY, BUSY, IDLE]
        self.job = self.child(REPORT, 2)
        self.launch.side_effect = self.start_fake

    def advance(self, duration):
        self.elapsed += duration

    def child(self, output, ticks=0):
        child = MagicMock()
        child.__enter__.return_value = child
        child.poll.side_effect = [None] * ticks + [0] * 5
        child.stdout.read.side_effect = [None] * ticks + [output, b""]
        return child

    def start_fake(self, command, **kwargs):
        if command == gpu.SENSOR:
            return self.child(self.readings.pop(0))
        return self.job

    def run_cli(self, error=None):
        console = io.StringIO()
        with redirect_stdout(console):
            status = gpu.main()
        self.assertEqual(len(console.getvalue().splitlines()), 1)
        result = json.loads(console.getvalue())
        if error:
            self.assertEqual(result, {"error": error})
            self.assertEqual(status, 1)
        else:
            self.assertEqual(status, 0)
        return result

    def test_fixed_command_and_environment(self):
        self.assertEqual(
            self.run_cli(),
            {
                "elapsed_s": 10.02,
                "hashes_per_second": 1500000.0,
                "peak_gpu_c": 72.0,
                "min_free_mib": 425,
            },
        )
        self.assertEqual(
            self.sock.call_args_list,
            [call(socket.AF_INET), call(socket.AF_INET6), call(socket.AF_PACKET)],
        )
        job = self.launch.call_args_list[1]
        self.assertEqual(
            job.args[0],
            [
                str(gpu.STAGE / "quantus-miner"),
                "benchmark",
                "--cuda-gpu",
                "--gpu-devices",
                "1",
                "--cpu-workers",
                "0",
                "--gpu-batch-size",
                "1000000",
                "--duration",
                "10",
            ],
        )
        self.assertEqual(job.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(
            job.kwargs["env"],
            {
                **gpu.ENV,
                "HOME": "/tmp/example",
                "LD_LIBRARY_PATH": str(gpu.STAGE),
                "CUDA_VISIBLE_DEVICES": "0",
                "CUDA_CACHE_DISABLE": "1",
                "RUST_LOG": "error",
                "RUST_LOG_STYLE": "never",
            },
        )
        self.job.kill.assert_not_called()

    def test_namespace_denies_inet_and_packet_families(self):
        self.sock.side_effect = OSError(gpu.errno.EAFNOSUPPORT, "no network")
        gpu.check_isolation()
        self.assertEqual(self.sock.call_count, 3)

    def test_network_and_arguments(self):
        self.sock.side_effect = [PermissionError, PermissionError, MagicMock()]
        self.run_cli("isolation")
        with patch.object(gpu.sys, "argv", ["gpu_benchmark.py", "extra"]):
            self.run_cli("invalid_request")
        self.launch.assert_not_called()

    def test_preflight(self):
        for reading, error in [
            (IDLE + IDLE, "gpu_sensor"),
            (b"", "gpu_sensor"),
            (b"6.1, N/A, 0, 800", "gpu_sensor"),
            (b"6.1, 58, 101, 812", "gpu_sensor"),
            (b"6.1, 0, 0, 812", "gpu_sensor"),
            (b"8.9, 58, 0, 812", "gpu_unsupported"),
            (b"6.1, 65, 0, 812", "gpu_temperature"),
            (b"6.1, 55, 20, 812", "gpu_busy"),
            (b"6.1, 55, 0, 639", "gpu_memory"),
        ]:
            with self.subTest(reading=reading):
                self.readings = [reading]
                self.run_cli(error)
        self.job.__enter__.assert_not_called()

    def test_monitor_stops_live_child(self):
        for reading, error in [
            (b"6.1, 78, 97, 512", "gpu_temperature"),
            (b"6.1, 76, 99, 255", "gpu_memory"),
            (b"", "gpu_sensor"),
        ]:
            with self.subTest(reading=reading):
                self.readings = [IDLE, reading]
                self.job = self.child(REPORT, 5)
                self.run_cli(error)
                self.job.kill.assert_called_once()

    def test_idle_and_final_sensor_loss(self):
        self.readings = [IDLE] * 4
        self.run_cli("gpu_inactive")
        self.job = self.child(REPORT, 2)
        self.readings = [IDLE, BUSY, BUSY, b""]
        self.run_cli("gpu_sensor")

    def test_timeout_and_excessive_output(self):
        self.readings = [IDLE] + [BUSY] * 100
        self.job = self.child(b"", 200)
        self.run_cli("timeout")
        self.job.kill.assert_called_once()
        self.assertLess(self.elapsed, 26)
        self.job = self.child(b"", 5)
        self.job.stdout.read.side_effect = [b"x" * 32768, b"x"]
        self.readings = [IDLE, BUSY]
        self.run_cli("output_limit")
        self.job.kill.assert_called_once()

    def test_wildrig_single_gpu_rolling_totals(self):
        title = b"WildRig NG 1.0.14 Benchmark QUANTUS 1060 compute limit 50%\n"
        lines = b"GPU0 70.00 MH/s\n\x1b[1m10s:    30.00 MH/s    100.1W\x1b[0m\n"
        report = title + lines * 3
        self.assertEqual(gpu.wildrig_rate(0, report, 10.5), 30e6)
        for args in (
            (1, report, 10),
            (0, report, 1),
            (0, report, 18),
            (0, title + lines, 10),
            (0, title + lines * 18, 10),
            (0, report + b"paused", 10),
            (0, report + b"stratum", 10),
            (0, report.replace(b"30.00", b"0.00"), 10),
            (0, report.replace(b"1060", b"4060"), 10),
            (0, report.replace(b"1.0.14", b"1.0.13"), 10),
            (0, report.replace(b"compute limit", b"missing"), 10),
            (0, report.replace(b"MH/s", b"GH/s"), 10),
        ):
            with self.subTest(args=args), self.assertRaises(gpu.Abort):
                gpu.wildrig_rate(*args)

    def test_wildrig_fixed_timer_and_hot_gpu_fail_closed(self):
        self.assertEqual(gpu.WILDRIG[1:5], ["--algo", "quantus", "--benchmark-timeout", "10"])
        self.assertNotIn("--user", gpu.WILDRIG)
        self.assertNotIn("--url", gpu.WILDRIG)
        with patch.object(Path, "is_file", return_value=True):
            self.run_cli("gpu_temperature")
            self.job.poll.assert_not_called()
            self.readings = [b"6.1, 45, 0, 6060\n", b"6.1, 75, 80, 5950\n"]
            self.run_cli("gpu_temperature")
            self.job.kill.assert_called_once()

    def test_sandbox_required_for_child_and_failure_sanitized(self):
        with patch.object(gpu.os, "geteuid", return_value=0), self.assertRaises(gpu.Abort):
            gpu.confine("/tmp")
        with patch.object(gpu, "capture", side_effect=subprocess.SubprocessError("private")):
            with patch.object(gpu, "sensor", return_value=(36, 2, 6000)):
                self.run_cli("isolation")
        self.run_cli()
        self.assertTrue(callable(self.launch.call_args_list[1].kwargs["preexec_fn"]))

    def test_parse_rates(self):
        for total, rate, expected in [
            (15030, b"1.50K", 1500),
            (1503, b"150", 150),
        ]:
            raw = REPORT.replace(b"15030000", str(total).encode()).replace(b"1.50M", rate)
            self.assertEqual(gpu.parse(0, raw), (expected, 10.02))

    def test_report_validation_and_redaction(self):
        for source, replacement in [
            (b"CPU Workers: 0", b"CPU Workers: 1"),
            (b"GPU Devices: 1", b"GPU Devices: 0"),
            (b"1.50M", b"0"),
            (b"1.50M", b"nan"),
            (b"10.02s", b"9.99s"),
            (b"15030000", b"0"),
            (b"Benchmark completed!", b""),
        ]:
            with self.assertRaisesRegex(gpu.Abort, "invalid_result"):
                gpu.parse(0, REPORT.replace(source, replacement))
        for note, error in [
            (b"ERROR NVRTC library unavailable", "nvrtc"),
            (b"ERROR CUDA_ERROR_OUT_OF_MEMORY", "gpu_memory"),
            (b"CUDA batch failed", "cuda"),
            (b"thread panicked", "benchmark_failed"),
        ]:
            self.job = self.child(REPORT + note + b" private diagnostic string")
            self.readings = [IDLE]
            self.run_cli(error)
        self.launch.side_effect = OSError("unexpected diagnostic string")
        self.run_cli("gpu_sensor")
