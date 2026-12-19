"""Private-pipe fixtures only. No systemd, hardware, credentials or network."""

import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy/compute/spare_gpu.py"
SPEC = importlib.util.spec_from_file_location("spare_gpu", SOURCE)
unit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(unit)
sensor_report = unit.sensor_report
capture = unit.bench.capture
TEST = dict(kind="test", cpus=[], address="")
POOL = dict(TEST, kind="pool", address="0x" + "ab" * 20)
GROUP = "0::/user.slice/app.slice/jarvis-spare-" + "ab" * 16 + ".service\n"
STATUS = "NoNewPrivs:\t1\nSeccomp:\t2\n"
TITLE = b"WildRig NG 1.0.14 Benchmark QUANTUS RTX 4050 Laptop compute limit 20%\n"
TOTAL = b"GPU0 40.00 MH/s\n\x1b[1m10s: 47.32 MH/s\x1b[0m\n"
REPORT = TITLE + TOTAL * 28


def reading(
    temp=47, load=19, free=4608, total=6141, cap="8.9", name="NVIDIA GeForce RTX 4050 Laptop GPU"
):
    return f"{name}, {cap}, {temp}, {load}, {free}, {total}\n".encode()


class SpareGpuTests(unittest.TestCase):
    def setUp(self):
        self.frames, self.queue = [], []
        self.now = 100
        self.group, self.status = GROUP, STATUS
        self.memory, self.cpu, self.mains = 10 * 1024**2, 74000, True
        self.guard = dict(
            _temperature=lambda: self.cpu,
            _available_kib=lambda: self.memory,
            _plugged_in=lambda: self.mains,
        )
        self.initial = reading()
        self.live = reading(71, 100, 3072)
        self.cli = SimpleNamespace(argv=[str(SOURCE)], flags=SimpleNamespace(isolated=1))
        self.enterContext(patch.object(unit, "sys", self.cli))
        self.enterContext(
            patch.object(unit, "runpy", SimpleNamespace(run_path=Mock(return_value=self.guard)))
        )
        self.os = self.enterContext(patch.object(unit, "os", Mock()))
        self.os.geteuid.return_value = 1000
        self.os.read.side_effect = lambda fd, limit: self.queue.pop(0)
        self.select = self.enterContext(patch.object(unit, "select", Mock()))
        self.select.select.side_effect = lambda *_: ([0] if self.queue else [], [], [])
        self.enterContext(
            patch.object(
                unit.Path, "read_text", lambda p: self.group if p.name == "cgroup" else self.status
            )
        )
        self.check = self.enterContext(patch.object(unit.gpu, "check_binary"))
        self.serve = self.enterContext(patch.object(unit.gpu, "serve"))
        self.clock = self.enterContext(
            patch.object(unit.gpu, "clock", side_effect=lambda: self.now)
        )
        self.send = self.enterContext(
            patch.object(
                unit.gpu, "send_status", side_effect=lambda r: self.frames.append(r.copy())
            )
        )
        self.isolated = self.enterContext(patch.object(unit.bench, "check_isolation"))
        self.launch = self.enterContext(patch.object(unit.subprocess, "Popen"))
        self.temp = self.enterContext(patch.object(unit.tempfile, "TemporaryDirectory"))
        self.temp.return_value.__enter__.return_value = "/tmp/synthetic"
        self.smi = self.enterContext(patch.object(unit, "sensor_report", side_effect=self.sample))
        self.capture = self.enterContext(
            patch.object(unit.bench, "capture", side_effect=self.fake_capture)
        )
        self.get_sample = self.initial

    def sample(self):
        return self.get_sample

    def fake_capture(self, command, env, cwd, timeout, limit, monitor):
        for t in (1, 2, 3):
            self.now += 1
            self.get_sample = self.live if t < 3 else self.initial
            monitor()
        self.now += 57
        return 0, REPORT

    def run_case(self, payload=TEST, reason=""):
        self.frames.clear()
        self.queue = payload if type(payload) is list else [unit.gpu.encode(payload)]
        code = unit.main()
        self.assertEqual(code, int(bool(reason)))
        row = self.frames[-1]
        self.assertEqual(row["state"], "failed" if reason else "completed")
        self.assertEqual(row["reason"], reason)
        for frame in self.frames:
            self.assertEqual(set(frame), set(unit.gpu.empty()))
            self.assertNotIn(POOL["address"], repr(frame))
        return row

    def test_cgroup_root_and_sandbox_checks_precede_request(self):
        for group in (
            "",
            GROUP + "extra",
            GROUP.replace("jarvis-spare", "other"),
            GROUP.replace(".service", ".scope"),
            GROUP.replace("ab", "zz"),
        ):
            self.group = group
            self.run_case(reason="permit")
        self.group = GROUP
        for status in ("", STATUS.replace("1", "0"), STATUS.replace("2", "0")):
            self.status = status
            self.run_case(reason="permit")
        self.status = STATUS
        self.cli.argv.append("extra")
        self.run_case(reason="permit")
        self.cli.argv.pop()
        self.cli.flags.isolated = 0
        self.run_case(reason="permit")
        self.cli.flags.isolated = 1
        self.os.geteuid.return_value = 0
        self.run_case(reason="permit")
        self.os.read.assert_not_called()
        self.check.assert_not_called()
        self.launch.assert_not_called()
        self.serve.assert_not_called()

    def test_request_requires_one_bounded_frame_and_exact_keys(self):
        valid = unit.gpu.encode(TEST)
        for malformed in (
            [valid + valid],
            [valid + b"!"],
            [b"x" * 257],
            [b"not json\n"],
            [b'{"kind":"pool","kind":"test","address":"","cpus":[]}\n'],
            [b"{}\n"],
            [b"[]\n"],
            [b"\xff\n"],
            dict(TEST, kind=True),
            dict(TEST, cpus=[0]),
            dict(TEST, cpus={}),
            dict(TEST, kind="other"),
            dict(TEST, threads=1),
            dict(TEST, address=POOL["address"]),
            dict(POOL, address=1),
            dict(POOL, address=""),
            dict(POOL, address="0x" + "f" * 40),
            dict(POOL, address="0x" + "0" * 39 + "5"),
            dict(POOL, address="0x" + "gh" * 20),
            dict(POOL, url="fake"),
            dict(POOL, address=POOL["address"] + ".extra"),
        ):
            with self.subTest(malformed=malformed):
                self.run_case(malformed, "protocol")
        self.run_case([], "timeout")
        self.run_case([b""], "stop")
        self.run_case([valid, b"x"], "stop")
        self.smi.assert_not_called()
        self.check.assert_not_called()
        self.serve.assert_not_called()

    def test_mixed_chunks_offline_only_fixed_arguments_and_peak_temperature(self):
        data = json.dumps(TEST).encode() + b"\n"
        row = self.run_case([data[:4], data[4:]])
        self.assertEqual(
            row, dict(unit.gpu.empty(), state="completed", hashes_per_second=47320000, temp_c=71)
        )
        self.assertTrue(
            all(
                r["state"] == "starting" and r["hashes_per_second"] is None
                for r in self.frames[:-1]
            )
        )
        self.isolated.assert_called_once()
        self.check.assert_called_once()
        self.serve.assert_not_called()
        command, env, cwd, timeout, limit, monitor = self.capture.call_args.args
        self.assertTrue(callable(monitor))
        self.assertEqual(command[0], str(SOURCE.parent / "dual/wildrig-ng"))
        self.assertEqual(command[command.index("--benchmark-timeout") + 1], "60")
        self.assertEqual(command[command.index("--gpu-limit-compute") + 1], "20")
        self.assertEqual(command[command.index("--gpu-list") + 1], "0")
        self.assertEqual(command[command.index("--gpu-temp-limit") + 1], "75")
        self.assertEqual(command[command.index("--algo") + 1], "quantus")
        self.assertFalse(
            {"--user", "--url", "--pass", "--api-port", "--log-file"}.intersection(command)
        )
        self.assertEqual(unit.bench.WILDRIG[4], "10")
        self.assertEqual((env["HOME"], env["TMPDIR"], cwd), ("/tmp/synthetic",) * 3)
        self.assertEqual((timeout, limit), (70, 131072))

    def test_paid_mode_only_delegates_with_laptop_hardware_profile(self):
        def serve(row, address, *, profile):
            self.assertEqual(address, POOL["address"])
            self.assertEqual(profile.compute, "20")
            self.assertEqual(profile.sensor(initial=True), 47)
            self.get_sample = self.live
            row.update(
                state="running",
                temp_c=profile.sensor(),
                hashes_per_second=47e6,
                accepted=2,
                rejected=1,
            )
            unit.gpu.send_status(row)

        self.serve.side_effect = serve
        row = self.run_case(POOL)
        self.assertEqual((row["accepted"], row["rejected"], row["hashes_per_second"]), (2, 1, 47e6))
        self.assertEqual(self.frames[0]["state"], "running")
        self.capture.assert_not_called()
        self.isolated.assert_not_called()
        self.check.assert_called_once()

    def test_binary_and_offline_network_fail_closed(self):
        self.check.side_effect = unit.gpu.Halt("binary")
        self.run_case(TEST, "binary")
        self.run_case(POOL, "binary")
        self.check.side_effect = None
        self.isolated.side_effect = unit.bench.Abort("isolation")
        self.run_case(TEST, "runtime")
        self.serve.assert_not_called()
        self.capture.assert_not_called()
        self.smi.assert_not_called()

    def test_bad_sensors_and_incompatible_hardware(self):
        laptop = unit.Laptop(SimpleNamespace(**self.guard))
        for raw, reason in (
            (b"", "sensor"),
            (self.initial * 2, "sensor"),
            (b"\xff", "sensor"),
            (reading(temp=0), "sensor"),
            (reading(load=101), "sensor"),
            (reading(free=6142), "sensor"),
            (reading(free=-1), "sensor"),
            (reading(load="N/A"), "sensor"),
            (reading(cap="8.6"), "unsupported"),
            (reading(name="NVIDIA GeForce GTX 1060"), "unsupported"),
            (reading(name="NVIDIA GeForce RTX 4050"), "unsupported"),
            (reading(total=8192), "unsupported"),
            (reading(total=6139), "unsupported"),
            (reading(total=6145), "unsupported"),
        ):
            self.get_sample = raw
            with self.subTest(raw=raw), self.assertRaisesRegex(unit.gpu.Halt, reason):
                laptop.sensor()
        self.smi.side_effect = OSError("untrusted")
        self.run_case(TEST, "sensor")

    def test_hardware_limits_and_losses_before_and_after_launch(self):
        laptop = unit.Laptop(SimpleNamespace(**self.guard))
        self.assertEqual(laptop.sensor(True), 47)
        for raw, initial, reason in (
            (reading(temp=48), True, "temperature"),
            (reading(temp=75), False, "temperature"),
            (reading(load=20), True, "load"),
            (reading(free=4607), True, "load"),
            (reading(free=3071), False, "load"),
        ):
            self.get_sample = raw
            with self.assertRaisesRegex(unit.gpu.Halt, reason):
                laptop.sensor(initial)
        self.get_sample = reading(temp=74, load=100, free=3072)
        self.assertEqual(laptop.sensor(), 74)
        self.cpu = 75000
        self.run_case(TEST, "temperature")
        self.cpu = 65000
        self.memory -= 1
        self.run_case(TEST, "load")
        self.memory += 1
        self.mains = False
        self.run_case(TEST, "load")
        self.capture.assert_not_called()

    def test_inactive_gpu_or_fault_during_benchmark(self):
        for reading_now, reason in (
            (reading(load=1), "load"),
            (reading(temp=75), "temperature"),
            (reading(free=3071), "load"),
            (b"", "sensor"),
        ):
            self.get_sample = self.initial
            self.live = reading_now
            self.run_case(TEST, reason)

    def test_control_eof_during_benchmark_or_after_last_sample(self):
        def drop(*args):
            self.queue.append(b"")
            args[-1]()
            self.fail("EOF was ignored")

        self.capture.side_effect = drop
        self.run_case(TEST, "stop")

        def after(*args):
            value = self.fake_capture(*args)
            self.queue.append(b"x")
            return value

        self.capture.side_effect = after
        self.run_case(TEST, "stop")

    def test_failure_messages_never_contain_addresses_or_diagnostics(self):
        self.serve.side_effect = unit.gpu.Halt(POOL["address"])
        self.run_case(POOL, "runtime")
        self.serve.side_effect = Exception(POOL["address"])
        self.run_case(POOL, "runtime")
        self.serve.side_effect = None
        self.run_case(POOL, "timeout")
        self.capture.side_effect = unit.bench.Abort("timeout")
        self.run_case(TEST, "timeout")

    def test_verified_rolling_mh_totals_only(self):
        self.assertEqual(unit.average(0, TITLE + TOTAL * 3, 60), 47.32e6)
        startup = b"10s:             0.000 H/s        33.6W 0.000    Accepted: - [0.00%]\n"
        self.assertEqual(unit.average(0, TITLE + startup + TOTAL * 28, 60), 47.32e6)
        for invalid in (
            TITLE + startup * 2 + TOTAL * 5,
            REPORT + startup,
            REPORT + startup.replace(b"0.000 H/s", b"1.000 H/s"),
        ):
            with self.assertRaises(unit.gpu.Halt):
                unit.average(0, invalid, 60)
        for code, raw, elapsed in (
            (1, REPORT, 60),
            (0, REPORT, 59),
            (0, REPORT, 71),
            (0, TITLE + TOTAL * 2, 60),
            (0, TITLE + TOTAL * 36, 60),
            (0, REPORT.replace(b"1.0.14", b"1.0.12"), 60),
            (0, REPORT.replace(b"47.32", b"0.00"), 60),
            (0, REPORT.replace(b"47.32", b"200"), 60),
            (0, REPORT.replace(b"MH/s", b"GH/s", 2), 60),
            (0, REPORT.replace(b"4050", b"1060"), 60),
            (0, REPORT.replace(b"compute limit", b"blank"), 60),
        ):
            with self.assertRaises(unit.gpu.Halt):
                unit.average(code, raw, elapsed)
        for error in (
            b"login",
            b"stratum",
            b"overheat",
            b"paused",
            b"failed",
            b"error",
            b"not applied",
        ):
            with self.assertRaises(unit.gpu.Halt):
                unit.average(0, REPORT + error, 60)

    def test_sensor_worker_fixed_environment_and_bounded_output(self):
        child = self.launch.return_value.__enter__.return_value
        child.poll.side_effect = [None, None, 0, 0]
        child.stdout.read.return_value = self.initial
        self.assertEqual(sensor_report(), self.initial)
        self.assertEqual(self.launch.call_args.args[0], unit.SENSOR)
        self.assertEqual(unit.SENSOR[0], "/usr/bin/nvidia-smi")
        self.assertEqual(self.launch.call_args.kwargs["env"], unit.bench.ENV)
        self.assertEqual(self.launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
        child.stdout.read.assert_called_once_with(193)
        child.kill.assert_not_called()
        for code, data in ((0, b"x" * 193), (1, self.initial)):
            child.poll.side_effect = [code, code]
            child.stdout.read.return_value = data
            with self.assertRaisesRegex(unit.gpu.Halt, "sensor"):
                sensor_report()

    def test_sensor_worker_interrupts_a_slow_gpu_wake(self):
        child = self.launch.return_value.__enter__.return_value
        child.poll.return_value = None
        self.clock.side_effect = [100, 101.8, 104.01]
        with self.assertRaisesRegex(unit.gpu.Halt, "sensor"):
            sensor_report()
        child.kill.assert_called_once()
        child.kill.reset_mock()
        self.clock.side_effect = [100, 100.1]
        self.queue.append(b"")
        with self.assertRaisesRegex(unit.gpu.Halt, "stop"):
            sensor_report()
        child.kill.assert_called_once()
        child.stdout.read.assert_not_called()

    def test_actual_capture_installs_landlock_and_kills_on_control_eof(self):
        # Exercise gpu_benchmark.capture with no real system call or child.
        child = MagicMock()
        child.poll.return_value = None
        child.stdout.read.return_value = None

        def launch(*args, **kwargs):
            self.queue.append(b"")
            kwargs["preexec_fn"]()
            child.__enter__.return_value = child
            return child

        self.launch.side_effect = launch
        self.capture.side_effect = capture
        confine = Mock()
        with patch.dict(capture.__globals__, confine=confine, os=Mock()):
            self.run_case(TEST, "stop")
        confine.assert_called_once_with("/tmp/synthetic")
        child.kill.assert_called_once()
        self.serve.assert_not_called()
