"""Only synthetic requests, disposable file locks, a fake clock and a fake child."""

import ctypes as ct
import fcntl
import importlib.util
import io
import json
import signal
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy/compute/worker.py"
SPEC = importlib.util.spec_from_file_location("compute_worker", SOURCE)
trial = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trial)
GPU_SPEC = importlib.util.spec_from_file_location("gpu_copy", SOURCE.with_name("gpu_copy.py"))
gpu = importlib.util.module_from_spec(GPU_SPEC)
GPU_SPEC.loader.exec_module(gpu)
WALL = 1800000000
ISSUED = WALL * 1000
ID = "ab" * 16
TOKEN = "de" * 32
OUTPUT = b"benchmark hashes 1M algo rx/0\n" + b"".join(
    f"speed 10s/60s/15m {value} n/a n/a H/s\n".encode() for value in (100, 240, 290)
)


class ComputeWorkerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = root / "run"
        run.mkdir(mode=0o700)
        self.grant = root / "permit.json"
        self.grant.touch(mode=0o600)
        self.permit()
        self.elapsed = 0
        self.clock = Mock()
        self.clock.time.side_effect = lambda: WALL + self.elapsed
        self.clock.time_ns.side_effect = lambda: int((WALL + self.elapsed) * 10**9)
        self.clock.clock_gettime.side_effect = lambda *_: 500 + self.elapsed
        self.clock.sleep.side_effect = self.advance
        self.enterContext(
            patch.multiple(
                trial,
                ROOT=root,
                RUN=run,
                BINARY=root / "fixture",
                time=self.clock,
                DURATION={"randomx": 1, "compression": 1, "gpu-copy": 1},
            )
        )
        self.enterContext(patch.object(trial.os, "cpu_count", return_value=12))
        self.enterContext(patch.object(trial.os, "getloadavg", return_value=(0, 0, 0)))
        self.temp = self.enterContext(patch.object(trial, "temperature", return_value=38))
        self.room = self.enterContext(patch.object(trial, "headroom", return_value=True))
        self.ticks = self.enterContext(
            patch.object(
                trial,
                "cpu_times",
                side_effect=lambda: (int(100 * self.elapsed), int(50 * self.elapsed)),
            )
        )
        self.binary = self.enterContext(patch.object(trial, "check_binary"))
        self.socket = self.enterContext(
            patch.object(trial.socket, "socket", side_effect=PermissionError)
        )
        self.unit = self.enterContext(patch.object(trial.subprocess, "run"))
        self.child = MagicMock()
        self.child.__enter__.return_value = self.child
        self.child.poll.return_value = None
        self.child.returncode = 0
        self.output = OUTPUT
        self.blocking = self.enterContext(patch.object(trial.os, "set_blocking"))
        self.launch = self.enterContext(
            patch.object(trial.subprocess, "Popen", side_effect=self.start_fake)
        )

    def permit(self, **fields):
        grant = {"token": TOKEN, "expires": WALL + 300, "profiles": ["compression", "randomx"]}
        self.grant.write_text(json.dumps({**grant, **fields}))

    def advance(self, seconds):
        self.elapsed += seconds

    def start_fake(self, cmd, **kwargs):
        self.child.stdout.read.side_effect = [self.output, None] + [None] * 100
        return self.child

    def control(self, action="start", **fields):
        req = dict(
            type="offline_trial", profile="randomx", token=TOKEN, trial=ID, threads=6, issued=ISSUED
        )
        return trial.control({**req, "action": action, **fields})

    def test_dedicated_offline_trial_rechecks_role_and_capacity(self):
        self.enterContext(patch.object(trial, "model_active", return_value=False))
        role = trial.ROOT / "dedicated.json"
        role.touch(mode=0o600)
        base = trial.permit()
        role.write_text(
            json.dumps(dict(identity=trial.identity(base), expires=base["expires"], max_threads=12))
        )
        for extra in (dict(profile="compression", threads=8), dict(threads=7), dict(threads=14)):
            with self.assertRaises(ValueError):
                self.control(**extra)
        self.control(threads=12)
        self.assertIn("CPUQuota=1200%", self.unit.call_args.args[0])
        self.assertEqual(trial.available(ID)["threads"], 12)
        role.unlink()
        with self.assertRaises(trial.Interrupted):
            trial.available(ID)
        self.control("cancel", threads=12)

    def test_request_shape_permissions_and_time_window(self):
        for bad in (
            {"action": "resume"},
            {"type": "ask"},
            {"extra": "arg"},
            {"threads": True},
            {"threads": 6.0},
            {"threads": 8},
            {"token": "0" * 64},
            {"trial": "../unknown"},
            {"trial": None},
            {"token": "é"},
            {"issued": True},
            {"issued": ISSUED - 15001},
            {"issued": ISSUED + 15001},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.control(**bad)
        with patch.object(trial.os, "cpu_count", return_value=6), self.assertRaises(ValueError):
            self.control(threads=4)
        self.unit.assert_not_called()
        self.launch.assert_not_called()

    def test_missing_expired_overlong_or_exposed_permit(self):
        for expires in (WALL, WALL - 1, WALL + trial.MAX_SECONDS["randomx"] - 1):
            self.permit(expires=expires)
            with self.subTest(expires=expires), self.assertRaises(ValueError):
                self.control()
        self.permit()
        self.grant.chmod(0o644)
        with self.assertRaises(ValueError):
            self.control()
        self.grant.unlink()
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.control()
        self.unit.assert_not_called()

    def test_unit_is_restricted_and_credential_stays_out_of_state(self):
        session = self.control(threads=4)
        self.assertEqual(session, {"trial": ID, "state": "starting", "result": None})
        args = self.unit.call_args.args[0]
        self.assertIn("CPUQuota=400%", args)
        self.assertIn("NoNewPrivileges=yes", args)
        self.assertIn("RuntimeMaxSec=90", args)
        self.assertTrue(any("@network-io" in arg for arg in args))
        self.assertFalse(self.unit.call_args.kwargs.get("shell"))
        self.assertNotIn(TOKEN, repr(args))
        self.assertNotIn(TOKEN, (trial.RUN / "trial.json").read_text())

    def test_no_overlapping_launch_or_replayed_start_and_cancel_is_final(self):
        self.control()
        for fields in ({}, {"trial": "a" * 32, "issued": ISSUED + 1}):
            with self.assertRaises(ValueError):
                self.control(**fields)
        for fields in ({"trial": "a" * 32}, {"issued": ISSUED + 1}, {"threads": 2}):
            with self.assertRaises(ValueError):
                self.control("cancel", **fields)
        self.assertEqual(self.control("cancel")["state"], "stopping")
        self.assertEqual(self.control("poll")["state"], "stopping")
        trial.supervise(ID)
        self.assertEqual(self.control("poll")["state"], "interrupted")
        with self.assertRaises(ValueError):
            self.control()
        with self.assertRaises(ValueError):
            self.control(issued=ISSUED + 1)
        self.unit.assert_called_once()
        self.launch.assert_not_called()

    def test_poll_renews_only_unexpired_lease_and_times_out(self):
        self.control()
        self.advance(trial.LEASE - 1)
        self.assertEqual(self.control("poll")["state"], "starting")
        self.advance(2)
        self.assertEqual(self.control("poll")["state"], "starting")
        self.advance(trial.LEASE)
        self.assertEqual(self.control("poll")["state"], "stopping")
        self.advance(trial.MAX_SECONDS["randomx"])
        self.assertEqual(self.control("poll")["state"], "failed")
        self.launch.assert_not_called()

    def test_grant_is_rechecked_after_waiting_for_guard(self):
        previous = trial.permit()
        current = dict(previous, token="cd" * 32)
        with (
            patch.object(trial, "permit", side_effect=[previous, current]),
            self.assertRaises(ValueError),
        ):
            self.control()
        self.unit.assert_not_called()

    def test_grant_rotation_while_running_invalidates_original_work(self):
        self.control()

        def rotate(seconds):
            self.advance(seconds)
            self.permit(token="cd" * 32)

        self.clock.sleep.side_effect = rotate
        trial.supervise(ID)
        self.child.send_signal.assert_called_once_with(signal.SIGINT)
        self.assertEqual(trial.read("trial.json")["state"], "interrupted")
        with self.assertRaises(ValueError):
            self.control("poll")

    def test_bad_binary_and_unit_timeout_both_fail_closed(self):
        self.binary.side_effect = ValueError
        with self.assertRaises(ValueError):
            self.control()
        self.unit.assert_not_called()
        self.binary.side_effect = None
        self.unit.side_effect = subprocess.TimeoutExpired(["fixture"], 3)
        self.assertEqual(self.control()["state"], "failed")
        self.assertEqual(self.control("poll")["state"], "failed")
        self.launch.assert_not_called()

    def test_network_and_unsafe_initial_temperature_block_sample(self):
        self.control()
        self.socket.side_effect = None
        trial.supervise(ID)
        self.assertEqual(self.control("poll")["state"], "failed")
        self.socket.side_effect = PermissionError
        self.temp.return_value = 60
        self.control(trial="c" * 32, issued=ISSUED + 1)
        trial.supervise("c" * 32)
        self.assertEqual(
            self.control("poll", trial="c" * 32, issued=ISSUED + 1)["state"], "interrupted"
        )
        self.launch.assert_not_called()

    def test_offline_launch_and_bounded_report(self):
        self.control()
        self.temp.side_effect = lambda: 38 if self.elapsed == 0 else 44
        trial.supervise(ID)
        reply = self.control("poll")
        self.assertEqual(reply["state"], "completed")
        self.assertEqual(
            reply["result"],
            dict(
                threads=6,
                hashes_per_second=210.0,
                elapsed_s=1.0,
                peak_cpu_c=44,
            ),
        )
        self.assertEqual(
            self.socket.call_args_list,
            [call(f) for f in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX)],
        )
        args = self.launch.call_args.args[0]
        options = self.launch.call_args.kwargs
        self.assertEqual(args[0], str(trial.BINARY))
        self.assertEqual(options["stdout"], subprocess.PIPE)
        self.assertEqual(options["bufsize"], 0)
        self.blocking.assert_called_once_with(self.child.stdout.fileno(), False)
        self.assertIn("--bench=1M", args)
        self.assertIn("--threads=6", args)
        self.assertNotIn("--submit", args)
        self.assertNotIn(TOKEN, repr(self.launch.call_args))
        self.assertEqual(options["cwd"], options["env"]["HOME"])
        self.assertFalse(Path(options["cwd"]).exists())
        self.child.send_signal.assert_called_once_with(signal.SIGINT)

    def test_rejects_incomplete_or_online_report_and_unresponsive_child(self):
        for i, output in enumerate((b"no rates", OUTPUT + b"STRATUM", OUTPUT)):
            name = f"{i:032x}"
            fields = dict(trial=name, issued=ISSUED + 1000 * i)
            self.control(**fields)
            self.output = output
            if i == 2:
                self.child.returncode = -9
                self.child.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), -9]
            trial.supervise(name)
            response = self.control("poll", **fields)
            self.assertEqual(response["state"], "failed")
            self.assertIsNone(response["result"])
        self.child.kill.assert_called_once()

    def hold(self, name):
        lock = self.enterContext((trial.RUN / name).open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_no_headroom_blocks_and_competing_cpu_load_preempts(self):
        self.control()
        self.room.return_value = False
        trial.supervise(ID)
        self.assertEqual(self.control("poll")["state"], "interrupted")
        self.launch.assert_not_called()
        self.room.return_value = True
        self.ticks.side_effect = [(100, 60), (300, 80)]
        fields = dict(trial="1" * 32, issued=ISSUED + 1)
        self.control(**fields)
        with patch.dict(trial.DURATION, randomx=4):
            trial.supervise(fields["trial"])
        self.child.send_signal.assert_called_once_with(signal.SIGINT)
        self.assertEqual(self.control("poll", **fields)["state"], "interrupted")
        self.assertLess(self.elapsed, 4)

    def test_memory_pressure_during_run_stops_child(self):
        self.control()
        self.room.side_effect = [True, False]
        with patch.dict(trial.DURATION, randomx=4):
            trial.supervise(ID)
        self.assertEqual(self.control("poll")["state"], "interrupted")
        self.child.send_signal.assert_called_once_with(signal.SIGINT)

    def test_revocation_during_sampling_stops_child(self):
        self.control()

        def revoke(seconds):
            self.advance(seconds)
            self.grant.unlink(missing_ok=True)

        self.clock.sleep.side_effect = revoke
        trial.supervise(ID)
        self.child.send_signal.assert_called_once_with(signal.SIGINT)
        self.assertIn(trial.read("trial.json")["state"], {"failed", "interrupted"})

    def test_private_telemetry_requires_permit_and_fixed_script(self):
        script = trial.ROOT / "compute_metrics.py"
        script.touch(mode=0o600)
        response = {"threads": 12}
        fake = {"snapshot": lambda: response}
        with patch.object(trial.runpy, "run_path", return_value=fake) as run:
            for ending in (b"", b"\n"):
                request = io.BytesIO(b'{"type":"telemetry"}' + ending)
                self.assertEqual(trial.request(request), {"telemetry": response})
                run.assert_called_with(str(script))
            self.permit(expires=WALL)
            with self.assertRaises(ValueError):
                trial.control({"type": "telemetry"})
            self.permit()
            script.chmod(0o666)
            with self.assertRaises(ValueError):
                trial.control({"type": "telemetry"})
            self.assertEqual(run.call_count, 2)
        self.unit.assert_not_called()

    def test_reject_bad_input_commands_and_disclosure(self):
        for data in (
            b"",
            b"null",
            b"{}",
            b"[]",
            b"1",
            b"\xff",
            b"!" * 1025,
            b'{"type":"telemetry","type":"telemetry"}',
            b'{"type":"telemetry","path":"/other"}',
            b'{"type":"telemetry"}' + b" " * 1024,
            b'{"type":"offline_trial"}',
        ):
            with self.subTest(data=data[:40]), self.assertRaises(ValueError):
                trial.request(io.BytesIO(data))
        with (
            patch.dict(trial.os.environ, SSH_ORIGINAL_COMMAND=TOKEN),
            patch.object(trial.os, "umask"),
            patch.object(trial.sys, "stdout", new_callable=io.StringIO) as out,
        ):
            self.assertEqual(trial.main(), 2)
            self.assertEqual(json.loads(out.getvalue()), {"error": "request denied"})
        self.unit.assert_not_called()

    def test_invalid_profiles_and_permit_scope(self):
        for profiles in (None, [], ["randomx"], ["compression"] * 2, ["compression", "other"]):
            self.permit(profiles=profiles)
            with self.subTest(profiles=profiles), self.assertRaises(ValueError):
                trial.permit()
        self.permit(profiles=["compression"])
        for profile in ("randomx", None, [], {}, "", "bogus"):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                self.control(profile=profile)
        self.unit.assert_not_called()
        self.binary.assert_not_called()
        self.control(profile="compression")
        self.assertIn("RuntimeMaxSec=30", self.unit.call_args.args[0])
        self.assertIn("MemoryMax=256M", self.unit.call_args.args[0])
        self.assertIn("--unit=jarvis-compute-" + ID, self.unit.call_args.args[0])
        self.binary.assert_not_called()

    def test_profile_switch_and_cancellation(self):
        self.control(profile="compression")
        for action in ("poll", "cancel"):
            with self.assertRaises(ValueError):
                self.control(action)
        self.control("cancel", profile="compression")
        with patch.object(trial, "compression") as sample:
            trial.supervise(ID)
            sample.assert_not_called()
        self.assertEqual(self.control("poll", profile="compression")["state"], "interrupted")

    def test_compression_synthetic_rate_and_no_binary(self):
        self.permit(profiles=["compression"])
        for count in (2, 4, 6):
            fields = dict(
                profile="compression",
                threads=count,
                issued=ISSUED + 1000 * count,
                trial=f"{count:032x}",
            )
            self.control(**fields)
            with patch.object(trial, "compress_buffer", return_value=20 * 2**20) as compressed:
                trial.supervise(fields["trial"])
            self.assertEqual(compressed.call_count, count)
            self.assertEqual(len(compressed.call_args.args[0]), 2**20)
            response = self.control("poll", **fields)
            self.assertEqual(response["state"], "completed")
            self.assertEqual(
                response["result"],
                dict(threads=count, elapsed_s=1, peak_cpu_c=38, mib_per_second=20 * count),
            )
        self.binary.assert_not_called()
        self.launch.assert_not_called()

    def test_real_synthetic_zlib_short_run(self):
        self.control(profile="compression", threads=2)
        import time

        with (
            patch.object(trial, "now", side_effect=time.monotonic),
            patch.object(trial, "time", time),
            patch.dict(trial.DURATION, compression=0.10),
            patch.object(trial, "available", side_effect=lambda _: trial.read("trial.json")),
        ):
            trial.supervise(ID)
        response = self.control("poll", profile="compression", threads=2)
        self.assertEqual(response["state"], "completed")
        self.assertGreater(response["result"]["mib_per_second"], 0)
        self.assertGreaterEqual(response["result"]["elapsed_s"], 0.10)

    def test_final_lease_and_permit_checked_after_last_sample(self):
        for index, late in enumerate(("expired", "revoked", "cancel")):
            fields = dict(trial=f"{index:032x}", issued=int((WALL + self.elapsed) * 1000) + index)
            self.control(**fields)

            def finish(*args):
                if late == "expired":
                    self.advance(trial.LEASE)
                elif late == "revoked":
                    self.permit(profiles=["compression"])
                else:
                    self.control("cancel", **fields)
                return {"hashes_per_second": 120}

            with patch.object(trial, "randomx", side_effect=finish):
                trial.supervise(fields["trial"])
            self.permit()
            response = self.control("poll", **fields)
            self.assertEqual(response["state"], "interrupted")
            self.assertIsNone(response["result"])

    def test_overflow_and_unexpected_exit_reject_without_private_output(self):
        for i, output in enumerate((b"0" * (trial.MAX_OUTPUT + 1), OUTPUT + TOKEN.encode())):
            fields = dict(trial=f"{i:032x}", issued=ISSUED + i)
            self.control(**fields)
            self.output = output
            if i:
                self.child.poll.return_value = 0
            trial.supervise(fields["trial"])
            response = self.control("poll", **fields)
            self.assertEqual(response["state"], "failed")
            self.assertNotIn("reason", response)
            self.assertNotIn(TOKEN, (trial.RUN / "trial.json").read_text())

    def test_partial_pipe_reads_and_tail_after_interrupt(self):
        self.control()
        self.child.returncode = -signal.SIGINT
        self.launch.side_effect = None
        self.launch.return_value = self.child
        self.child.stdout.read.side_effect = (
            [OUTPUT[:21], None, OUTPUT[21:45]] + [None] * 5 + [OUTPUT[45:], b""]
        )
        trial.supervise(ID)
        self.assertEqual(self.control("poll")["result"]["hashes_per_second"], 210)

    def test_worker_lock_blocks_simultaneous_supervisor(self):
        self.control()
        self.hold("trial.resource")
        trial.supervise(ID)
        self.launch.assert_not_called()
        self.assertEqual(self.control("poll")["state"], "starting")

    def gpu_request(self, action="start", threads=1):
        return self.control(action, profile="gpu-copy", threads=threads)

    def test_gpu_explicit_permit_fixed_threads_and_private_helper(self):
        script = trial.ROOT / "gpu_copy.py"
        script.touch(mode=0o600)
        with self.assertRaises(ValueError):
            self.gpu_request()
        self.permit(profiles=["compression", "gpu-copy", "randomx"])
        for threads in (True, 1.0, 2, 4, 6):
            with self.assertRaises(ValueError):
                self.gpu_request(threads=threads)
        script.chmod(0o644)
        with self.assertRaises(ValueError):
            self.gpu_request()
        script.unlink()
        with self.assertRaises(FileNotFoundError):
            self.gpu_request()
        self.unit.assert_not_called()
        self.binary.assert_not_called()

    def test_gpu_uses_fixed_unit_and_reports_payload_once(self):
        script = trial.ROOT / "gpu_copy.py"
        script.touch(mode=0o600)
        self.permit(profiles=["compression", "gpu-copy"])
        self.gpu_request()
        args = self.unit.call_args.args[0]
        self.assertIn("CPUQuota=100%", args)
        self.assertIn("RuntimeMaxSec=25", args)
        self.assertIn("MemoryMax=512M", args)
        self.assertTrue(any("@network-io" in arg for arg in args))
        with (
            patch.object(trial.runpy, "run_path", return_value={"sample": gpu.sample}) as load,
            patch.object(gpu, "sensor", side_effect=[45, 46, 60, 56]) as sensor,
            patch.object(gpu, "Buffers") as buffers,
        ):
            buffers.return_value.copy.side_effect = lambda: self.advance(0.025)
            trial.supervise(ID)
            load.assert_called_once_with(str(script))
            self.assertEqual(sensor.call_args_list[0], call(initial=True))
            buffers.return_value.verify.assert_called_once_with()
            copies = buffers.return_value.copy.call_count
        response = self.gpu_request("poll")
        self.assertEqual(response["state"], "completed")
        self.assertEqual(
            response["result"],
            dict(
                threads=1,
                peak_gpu_c=60,
                elapsed_s=round(self.elapsed, 2),
                mib_per_second=round(copies * 32 / self.elapsed, 2),
            ),
        )
        self.launch.assert_not_called()
        self.binary.assert_not_called()

    def test_gpu_cancellation_is_checked_during_copy(self):
        self.permit(profiles=["compression", "gpu-copy"])
        (trial.ROOT / "gpu_copy.py").touch(mode=0o600)
        self.gpu_request()

        def cancel():
            self.advance(0.25)
            self.gpu_request("cancel")

        with (
            patch.object(trial.runpy, "run_path", return_value={"sample": gpu.sample}),
            patch.object(gpu, "sensor", return_value=44),
            patch.object(gpu, "Buffers") as buffers,
        ):
            buffers.return_value.copy.side_effect = cancel
            trial.supervise(ID)
            buffers.return_value.copy.assert_called_once_with()
            buffers.return_value.verify.assert_not_called()
        self.assertEqual(self.gpu_request("poll")["state"], "interrupted")
        self.assertIsNone(self.gpu_request("poll")["result"])

    def test_gpu_telemetry_is_single_device_strict_and_bounded(self):
        for row in (
            b"",
            b"20,0,800\n20,0,900",
            b"N/A,10,1024",
            b"65,0,512",
            b"60,20,512",
            b"60,10,511",
            b"60,0,N/A",
            b"-1,0,1000",
            b"50,101,1024",
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.unit.return_value.stdout = row
                gpu.sensor(initial=True)
        self.unit.return_value.stdout = b"64, 19, 512\n"
        self.assertEqual(gpu.sensor(initial=True), 64)
        self.assertEqual(self.unit.call_args.args[0][0], "/usr/bin/nvidia-smi")
        self.assertEqual(self.unit.call_args.kwargs["timeout"], 1)
        self.unit.return_value.stdout = b"77,100,256"
        self.assertEqual(gpu.sensor(), 77)
        for row in (b"78,99,300", b"75,50,255", b"N/A,10,800"):
            with self.assertRaises(ValueError):
                self.unit.return_value.stdout = row
                gpu.sensor()

    def test_gpu_hot_during_sample_never_returns_rate(self):
        self.permit(profiles=["compression", "gpu-copy"])
        (trial.ROOT / "gpu_copy.py").touch(mode=0o600)
        self.gpu_request()
        with (
            patch.object(trial.runpy, "run_path", return_value={"sample": gpu.sample}),
            patch.object(gpu, "sensor", side_effect=[44, 47, ValueError]),
            patch.object(gpu, "Buffers") as buffers,
        ):
            buffers.return_value.copy.side_effect = lambda: self.advance(0.025)
            trial.supervise(ID)
        self.assertEqual(self.gpu_request("poll"), dict(trial=ID, state="failed", result=None))
        buffers.return_value.verify.assert_not_called()
        self.assertLess(self.elapsed, 1)

    def test_gpu_device_selection_requires_exactly_one_nvidia(self):
        def enumerate_ids(_, ids, count):
            ids[0] = 10
            count._obj.value = 1
            return 0

        def enumerate_gpu(platform, kind, size, items, count):
            count._obj.value = len(vendors)
            for offset in range(len(vendors)):
                items[offset] = 20 + offset
            return 0

        def vendor(device, field, size, data, length):
            data._obj.value = vendors[device - 20]
            return 0

        lib = Mock()
        lib.clGetPlatformIDs.side_effect = enumerate_ids
        lib.clGetDeviceIDs.side_effect = enumerate_gpu
        lib.clGetDeviceInfo.side_effect = vendor
        for vendors in ([], [0x8086], [gpu.NVIDIA, gpu.NVIDIA]):
            with self.assertRaises(ValueError):
                gpu.device(lib)
        vendors = [0x8086, gpu.NVIDIA]
        self.assertEqual(gpu.device(lib).value, 21)

    def test_gpu_bounded_buffers_verified_readback_and_cleanup(self):
        with (
            patch.object(gpu.ct, "CDLL") as library,
            patch.object(gpu, "device", return_value=ct.c_void_p(42)),
        ):
            lib = gpu.library()
            library.assert_called_once_with("libOpenCL.so.1")
            lib.clCreateContext.return_value = 1
            lib.clCreateCommandQueue.return_value = 2
            lib.clCreateBuffer.side_effect = [3, 4]
            lib.clEnqueueFillBuffer.return_value = 0
            lib.clEnqueueCopyBuffer.return_value = 0
            lib.clEnqueueReadBuffer.return_value = 0
            lib.clFinish.return_value = 0

            def read(queue, dst, blocking, off, length, out, events, wait, token):
                self.assertEqual(length, len(gpu.PATTERN))
                self.assertEqual(off + length, 32 * 2**20)
                ct.memmove(out, gpu.PATTERN, length)
                return 0

            with gpu.ExitStack() as stack:
                buffers = gpu.Buffers(stack)
                self.assertEqual(lib.clCreateBuffer.call_count, 2)
                self.assertTrue(
                    all(c.args[2] == 32 * 2**20 for c in lib.clCreateBuffer.call_args_list)
                )
                buffers.copy()
                self.assertEqual(
                    lib.clEnqueueCopyBuffer.call_args.args[1:6], (3, 4, 0, 0, 32 * 2**20)
                )
                self.assertEqual(lib.clFinish.call_count, 2)
                with self.assertRaises(ValueError):
                    buffers.verify()
                lib.clEnqueueReadBuffer.side_effect = read
                buffers.verify()
            self.assertEqual(lib.clReleaseMemObject.call_args_list, [call(4), call(3)])
            lib.clReleaseCommandQueue.assert_called_once_with(2)
            lib.clReleaseContext.assert_called_once_with(1)
