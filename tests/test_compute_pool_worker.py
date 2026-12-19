"""Disposable permits and fake clocks, units, telemetry, pipes and miner output only."""

import fcntl
import hashlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy/compute"


def module(name):
    spec = importlib.util.spec_from_file_location(name, SOURCE / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


pool = module("pool_session")
tcp_guard = pool.tcp_guard
worker = module("worker")
NOW = 1_800_000_000
ID = "a1" * 16
KEY = "a2" * 32
BASE = "b3" * 32
ADDRESS = "0x" + "c4" * 20
CHECK = dict(
    type="pool_session",
    coin="POL",
    token=KEY,
    trial=ID,
    issued=NOW * 1000,
    threads=4,
    minutes=15,
    address="",
    action="check",
)
START = dict(CHECK, address=ADDRESS, action="start")
LOGIN = b"net use pool rx.unmineable.com:443 TLSv1.3\n"
JOB = b"net new job from rx.unmineable.com:443 diff 512 algo rx/0 height 500\n"
READY = b"[2026-12-19 00:00:06.321]  cpu      READY threads 4/4 (4) huge pages 0% 0/4 memory 8192 KB (3 ms)\n"
SPEED = b"miner speed 10s/60s/15m 2756.2 n/a n/a H/s max 2800 H/s\n"
EVENTS = LOGIN + JOB + READY + SPEED


def command(action="pulse", trial=ID):
    return json.dumps(dict(action=action, trial=trial)).encode() + b"\n"


class PoolWorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.root / "run"
        self.run.mkdir(mode=0o700)
        self.elapsed = 0
        self.clock = Mock()
        self.clock.time.side_effect = lambda: NOW + self.elapsed
        self.clock.time_ns.side_effect = lambda: int((NOW + self.elapsed) * 1e9)
        self.clock.sleep.side_effect = self.advance
        self.enterContext(patch.multiple(pool, ROOT=self.root, time=self.clock))
        self.enterContext(
            patch.multiple(
                worker, ROOT=self.root, RUN=self.run, BINARY=self.root / "fixture", time=self.clock
            )
        )
        self.enterContext(patch.object(pool, "worker", return_value=worker))
        self.enterContext(patch.object(worker, "now", side_effect=lambda: self.elapsed + 100))
        self.enterContext(patch.object(pool.os, "cpu_count", return_value=12))
        self.load = self.enterContext(patch.object(pool.os, "getloadavg", return_value=(0, 0, 0)))
        self.temp = self.enterContext(patch.object(worker, "temperature", return_value=36))
        self.ram = self.enterContext(patch.object(worker, "headroom", return_value=True))
        self.cpu = self.enterContext(
            patch.object(
                worker,
                "cpu_times",
                side_effect=lambda: (int(self.elapsed * 100), int(self.elapsed * 75)),
            )
        )
        self.binary = self.enterContext(patch.object(worker, "check_binary"))
        self.guard = self.enterContext(patch.object(pool, "tcp_guard"))
        self.proc = self.enterContext(
            patch.object(pool.subprocess, "Popen", side_effect=AssertionError("unexpected child"))
        )
        self.emit = self.enterContext(patch.object(pool, "emit"))
        self.sock = self.enterContext(
            patch("socket.socket", side_effect=AssertionError("unexpected socket"))
        )
        self.enterContext(patch.object(pool.os, "set_blocking"))
        self.enterContext(patch.object(pool, "sys"))
        self.permit = self.root / "pool-permit.json"
        self.base = self.root / "permit.json"
        for path in (self.permit, self.base):
            path.touch(mode=0o600)
        self.write_grant()
        self.base.write_text(
            json.dumps(dict(token=BASE, expires=NOW + 40_000, profiles=["compression", "randomx"]))
        )

    def write_grant(self, **changes):
        self.permit.write_text(json.dumps(dict({"token": KEY, "expires": NOW + 30_000}, **changes)))

    def advance(self, seconds):
        self.elapsed += seconds

    def denied(self, data, reason):
        self.emit.reset_mock()
        self.assertEqual(pool.bridge(data), 0)
        args = self.emit.call_args.args
        self.assertEqual(args[-1], reason)
        self.assertIn(args[1], ("failed", "interrupted"))
        for secret in (ADDRESS, KEY, BASE):
            self.assertNotIn(secret, repr(args))
        self.proc.assert_not_called()

    def enable_gpu(self):
        self.enterContext(patch.object(worker, "model_active", return_value=False))
        base = worker.permit()
        base["profiles"].append("gpu-copy")
        self.base.write_text(json.dumps(base))
        ident = worker.identity(base)
        token = "ba" * 32
        gpu = dict(
            identity=ident,
            token=token,
            expires=NOW + 30_000,
            pool=hashlib.sha256(KEY.encode()).hexdigest(),
        )
        for name, data in (
            ("dedicated", dict(identity=ident, expires=base["expires"], max_threads=12)),
            ("dual-permit", gpu),
        ):
            path = self.root / (name + ".json")
            path.touch(mode=0o600)
            path.write_text(json.dumps(data))
        (self.root / "dual").mkdir(mode=0o700)
        for name in ["gpu_session.py", "gpu_benchmark.py", "dual/wildrig-ng"]:
            (self.root / name).touch(mode=0o600)
        return dict(START, gpu_token=token, threads=12)

    def test_combined_requires_exact_role_duration_and_second_grant(self):
        body = self.enable_gpu()
        first = pool.validate(worker, body)
        self.assertEqual(len(first), 3)
        for updates in (
            dict(coin="SOL", address="A" * 40),
            dict(minutes=60),
            dict(action="check", address=""),
            dict(gpu_token=BASE),
            dict(gpu_token=KEY),
            dict(gpu_token="aa" * 32),
        ):
            self.denied({**body, **updates}, "permit")
        (self.root / "gpu_session.py").write_text("changed")
        self.assertNotEqual(first, pool.grant(worker, body))
        (self.root / "dual-permit.json").chmod(0o644)
        self.denied(body, "permit")
        # The existing CPU grant is independent.
        pool.validate(worker, START)
        (self.root / "dual-permit.json").chmod(0o600)
        (self.root / "dedicated.json").unlink()
        self.denied(dict(body, threads=4), "permit")

    def test_combined_launch_private_and_bounded(self):
        body = self.enable_gpu()
        unit = pool.unit(body)
        for key in (
            "RuntimeMaxSec=900",
            "SystemCallErrorNumber=EPERM",
            "Restart=no",
            "MemoryMax=5600M",
            "CPUQuota=1200%",
            "KillMode=control-group",
        ):
            self.assertIn(key, unit)
        for secret in (ADDRESS, body["gpu_token"], KEY, BASE):
            self.assertNotIn(secret, repr(unit))
        trial, proc = self.new_child(body)
        proc.stdin.write.assert_called_once_with(ADDRESS.encode() + b"\n")
        self.assertIsNone(trial.address)
        for secret in (ADDRESS, body["gpu_token"], KEY, BASE):
            self.assertNotIn(secret, repr(self.proc.call_args))
        frame = dict(pool.gpu_status(), state="running", accepted=3, hashes_per_second=24e6)
        proc.stdout.read.return_value = json.dumps(frame).encode() + b"\n"
        trial.update()
        self.assertEqual(trial.row, frame)
        self.elapsed = 16
        proc.stdout.read.return_value = None
        trial.update()
        self.assertEqual(trial.row["reason"], "timeout")
        self.assertIsNone(trial.proc)

    def new_child(self, body):
        self.proc.side_effect = None
        proc = MagicMock(pid=45678)
        self.proc.return_value = proc
        proc.stdin.write.side_effect = len
        self.enterContext(patch.object(pool.select, "select", return_value=([True], [], [])))
        self.enterContext(patch.object(pool.os, "killpg"))
        trial = pool.GpuTrial(worker, pool.initial(body), body)
        trial.start()
        return trial, proc

    def test_gpu_shutdown_requires_terminal_ack_and_retains_last_counts(self):
        body = self.enable_gpu()
        live = dict(pool.gpu_status(), state="running", accepted=1, hashes_per_second=24e6)
        for end, expected, reason in (
            (dict(live, state="stopped", accepted=2, reason="stop"), "completed", ""),
            (dict(live, state="failed", accepted=2, reason="temperature"), "failed", "temperature"),
            (None, "failed", "timeout"),
        ):
            trial, proc = self.new_child(body)
            trial.row.update(live)
            proc.stdout.read.return_value = b"" if not end else json.dumps(end).encode() + b"\n"
            trial.finish("completed", "")
            self.assertEqual((trial.row["state"], trial.row["reason"]), (expected, reason))
            self.assertEqual(trial.row["accepted"], 2 if end else 1)
            proc.stdin.close.assert_called_once()
            proc.wait.assert_called_once()
            self.assertIsNone(trial.proc)

    def test_gpu_failure_isolated_from_cpu_and_reports_have_no_free_text(self):
        body = self.enable_gpu()
        for invalid in (
            {"address": ADDRESS},
            {"state": "failed", "reason": ADDRESS},
            {"hashes_per_second": float("nan")},
            {"accepted": True},
            {"accepted": -1},
        ):
            trial, proc = self.new_child(body)
            row = dict(pool.gpu_status(), state="running")
            row.update(invalid)
            proc.stdout.read.side_effect = [json.dumps(row).encode() + b"\n", b""]
            trial.update()
            self.assertEqual(trial.row["reason"], "protocol")
            self.assertNotIn(ADDRESS, repr(trial.row))
        self.proc.side_effect = OSError
        with pool.companion(worker, pool.initial(body), body) as stub:
            self.assertEqual(stub.row["state"], "failed")
            self.assertEqual(stub.row["reason"], "runtime")
            self.guard.assert_called_once()

    def test_dedicated_limits_role_and_running_model(self):
        role = self.root / "dedicated.json"
        base = worker.permit()
        data = dict(identity=worker.identity(base), expires=base["expires"], max_threads=12)
        with patch.object(worker, "model_active", return_value=False) as active:
            self.denied(dict(START, threads=12), "permit")
            role.touch(mode=0o600)
            role.write_text(json.dumps(data))
            for n in (8, 10, 12):
                job = dict(START, threads=n)
                pool.validate(worker, job)
                self.assertIn(f"CPUQuota={100 * n}%", pool.unit(job))
                self.assertEqual(pool.config(job)["cpu"]["*"]["threads"], n)
            with patch.object(pool.os, "cpu_count", return_value=10):
                self.denied(dict(START, threads=12), "invalid")
            active.return_value = True
            self.denied(dict(START, threads=12), "permit")
            active.return_value = False
            role.write_text(json.dumps(dict(data, identity="0" * 64)))
            self.denied(dict(START, threads=12), "permit")
            role.unlink()
            with self.assertRaises(pool.End):
                pool.grant(worker, job)

    def test_check_does_not_create_state_launch_or_connect(self):
        for _ in range(2):
            self.assertEqual(pool.bridge(CHECK), 0)
            self.emit.assert_called_with(pool.initial(CHECK), "checked")
        self.guard.assert_called_with(probe=True)
        self.assertEqual(self.binary.call_count, 2)
        self.assertEqual(list(self.run.iterdir()), [])
        self.proc.assert_not_called()
        self.sock.assert_not_called()

    def test_strict_request_and_public_address_scope(self):
        for change in (
            {"type": "custom"},
            {"action": "auto"},
            {"address": ""},
            {"token": None},
            {"trial": "a" * 33},
            {"issued": NOW * 1000 - 15001},
            {"issued": NOW * 1000 + 15001},
            {"issued": True},
            {"minutes": True},
            {"minutes": 15.0},
            {"minutes": 45},
            {"threads": True},
            {"threads": 1},
            {"threads": 4.0},
            {"address": "0x" + "0" * 40},
            {"address": "0x" + "a" * 39},
            {"address": "0x" + "1" * 40 + "\n"},
            {"address": ADDRESS + ".other"},
            {"address": None},
            {"action": "check"},
            {"host": "invalid"},
            {"args": []},
            {"token": "é" * 64},
            {"password": "other"},
            {"tls": False},
        ):
            with self.subTest(fields=list(change)):
                self.denied(dict(START, **change), "invalid")
        for field in START:
            data = START.copy()
            data.pop(field)
            self.denied(data, "invalid")
        self.denied([], "invalid")
        with patch.object(pool.os, "cpu_count", return_value=6):
            self.denied(START, "invalid")
        self.binary.assert_not_called()

    def test_requires_separate_expiring_private_permit_and_randomx(self):
        for changes in (
            {"token": BASE},
            {"token": "ab" * 32},
            {"expires": NOW},
            {"expires": NOW + 899},
            {"expires": NOW + 50000},
            {"expires": True},
            {"extra": 1},
        ):
            self.write_grant(**changes)
            self.denied(START, "permit")
        self.write_grant()
        self.denied(dict(CHECK, token=BASE), "permit")
        self.permit.chmod(0o644)
        self.denied(CHECK, "permit")
        self.permit.chmod(0o600)
        self.base.write_text(
            json.dumps(dict(token=BASE, expires=NOW + 50_000, profiles=["compression"]))
        )
        self.denied(CHECK, "permit")
        self.permit.unlink()
        self.denied(START, "permit")
        self.assertEqual(list(self.run.iterdir()), [])

    def test_preflight_and_shared_resource_busy(self):
        self.binary.side_effect = ValueError(ADDRESS)
        self.denied(START, "binary")
        self.binary.side_effect = None
        self.ram.return_value = False
        self.denied(START, "memory")
        self.ram.return_value = True
        self.temp.return_value = 60
        self.denied(START, "temperature")
        self.temp.return_value = 45
        self.load.return_value = (3, 0, 0)
        self.denied(CHECK, "load")
        self.load.return_value = (0, 0, 0)
        with pool.resource(worker):
            self.denied(CHECK, "busy")
            self.denied(START, "busy")
        self.assertFalse((self.run / "pool-last.json").exists())

    def test_replay_records_only_trial_and_timestamp(self):
        with pool.resource(worker):
            pool.replay(worker, START, commit=True)
        self.assertEqual(worker.read("pool-last.json"), {"trial": ID, "issued": NOW * 1000})
        self.denied(START, "replay")
        self.denied(dict(START, issued=NOW * 1000 + 1), "replay")
        self.denied(dict(START, trial="1" * 32), "replay")
        with patch.object(pool, "relay") as relay:
            fresh = dict(START, trial="1" * 32, issued=NOW * 1000 + 1)
            pool.bridge(fresh)
            relay.assert_called_once_with(worker, fresh)

    def test_units_transient_limited_and_no_identifiers(self):
        for threads in (2, 4, 6):
            for minutes in (15, 60, 360):
                data = dict(START, threads=threads, minutes=minutes)
                pool.validate(worker, data)
                args = pool.unit(data)
                self.assertEqual(args[0], "/usr/bin/systemd-run")
                for arg in (
                    "--user",
                    "--wait",
                    "--collect",
                    "--pipe",
                    "NoNewPrivileges=yes",
                    "MemoryMax=3800M",
                    "Nice=15",
                    f"CPUQuota={threads * 100}%",
                    f"RuntimeMaxSec={minutes * 60}",
                    "Restart=no",
                    "KillMode=control-group",
                ):
                    self.assertIn(arg, args)
                for secret in (ID, KEY, ADDRESS, str(NOW), BASE):
                    self.assertNotIn(secret, repr(args))

    def test_fixed_pinned_tls_config_no_persistent_changes_or_fallback(self):
        data = pool.config(START)
        self.assertNotIn(KEY, repr(data))
        self.assertEqual(len(data["pools"]), 1)
        target = data["pools"][0]
        self.assertEqual(target["url"], "rx.unmineable.com:443")
        self.assertTrue(target["tls"])
        self.assertEqual(
            target["tls-fingerprint"],
            "79b155b671cff2f827d5a9a8e4d608e0194b64799d82679876758fdb59e88997",
        )
        self.assertEqual(target["user"], "POL:" + ADDRESS + ".compute")
        self.assertEqual(target["algo"], "rx/0")
        self.assertNotIn("donate-level", data)
        self.assertFalse(data["randomx"]["wrmsr"])
        self.assertFalse(data["autosave"] or data["watch"] or data["syslog"])
        self.assertFalse(
            data["opencl"]["enabled"] or data["cuda"]["enabled"] or data["http"]["enabled"]
        )
        self.assertEqual(data["cpu"]["*"]["threads"], 4)

    def test_child_payload_is_sealed_and_private_and_stubborn_child_stops(self):
        child = MagicMock()
        child.__enter__.return_value = child
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 1), -9]
        self.proc.side_effect = None
        self.proc.return_value = child
        with pool.resource(worker) as lock, pool.launch(worker, START, lock):
            args, kwargs = self.proc.call_args
            self.assertNotIn(ADDRESS, repr((args, kwargs)))
            self.assertNotIn(KEY, repr((args, kwargs)))
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            config_fd, lock_fd = kwargs["pass_fds"]
            self.assertEqual(lock_fd, lock.fileno())
            self.assertTrue(fcntl.fcntl(config_fd, fcntl.F_GET_SEALS) & fcntl.F_SEAL_WRITE)
            self.assertEqual(
                args[0],
                [str(worker.BINARY), "--data-dir", ".", "--config", f"/proc/self/fd/{config_fd}"],
            )
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
        child.terminate.assert_called_once()
        child.kill.assert_called_once()
        self.assertFalse(Path(kwargs["cwd"]).exists())

    def test_strict_controls_do_not_revive_expired_or_disconnected_sessions(self):
        for chunk, when, reason in (
            (command(), 15, "lease"),
            (None, 16, "lease"),
            (b"", 1, "disconnect"),
            (command("stop"), 1, "stop"),
            (command("start"), 2, "protocol"),
            (command(trial="wrong"), 1, "protocol"),
            (b"{}\n", 1, "protocol"),
            (b"x" * 129, 1, "protocol"),
            (b"[]\n", 1, "protocol"),
        ):
            with self.subTest(reason=reason), self.assertRaises(pool.End) as exc:
                pool.Monitor(pool.initial(START), 0, START["threads"]).controls(chunk, when)
            self.assertEqual(exc.exception.reason, reason)
        mon = pool.Monitor(pool.initial(START), 0, START["threads"])
        mon.controls(command()[:7], 5)
        self.assertEqual(mon.pulse, 0)
        mon.controls(command()[7:], 6)
        mon.controls(command(), 20)
        self.assertEqual(mon.pulse, 20)

    def test_console_report_is_narrow_and_excludes_donations(self):
        row = pool.initial(START)
        mon = pool.Monitor(row, 0, START["threads"])
        mon.output(EVENTS[:15], 1)
        mon.output(EVENTS[15:] + b"cpu accepted (1/0) diff 512\n", 2)
        mon.output(
            b"net dev donate started\ncpu accepted (2/0) diff 512\nnet dev donate finished\n", 3
        )
        mon.output(b"cpu rejected (2/1) diff 512 reason synthetic\n", 4)
        self.assertEqual(row, dict(trial=ID, accepted=1, rejected=1, hashes_per_second=2756.2))
        mon.check(4)
        with self.assertRaises(pool.End) as err:
            mon.check(63)
        self.assertEqual(err.exception.reason, "stale")
        mon.last_speed = 301
        with self.assertRaises(pool.End):
            mon.check(303)

    def test_tls_login_mismatch_and_connection_loss_abort(self):
        for text, reason in (
            ("Failed to verify server certificate fingerprint", "tls"),
            ("net use pool rx.unmineable.com:443 127.0.0.1", "tls"),
            ("net use pool wrong:443 TLSv1.3", "tls"),
            ("net login error code: 5", "login"),
            ("Invalid wallet " + ADDRESS, "login"),
            ("read error: reset", "connection"),
            ("net client.reconnect to unknown", "connection"),
            ("net new job from example.invalid:443 diff 50 algo rx/0", "connection"),
        ):
            with self.subTest(reason=reason), self.assertRaises(pool.End) as err:
                pool.Monitor(pool.initial(START), 0, START["threads"]).output(
                    (text + "\n").encode(), 1
                )
            self.assertEqual(err.exception.reason, reason)
            self.assertNotIn(ADDRESS, str(err.exception))
        with self.assertRaises(pool.End):
            pool.Monitor(pool.initial(START), 0, START["threads"]).check(30)

    def fake_run(self, read):
        stamp = pool.validate(worker, START)
        child = MagicMock()
        child.poll.return_value = None
        child.stdout.read.side_effect = [EVENTS] + [None] * 80
        with (
            patch.object(pool, "control_chunk", side_effect=read),
            patch.object(pool, "launch") as launch,
        ):
            launch.return_value.__enter__.return_value = child
            with self.assertRaises(pool.End) as error:
                pool.run(worker, START, pool.initial(START), stamp, 100, Mock())
            return error.exception, launch

    def test_eof_before_launch_and_on_stop_do_not_leave_work_alive(self):
        error, launch = self.fake_run([b""])
        self.assertEqual(error.reason, "disconnect")
        launch.assert_not_called()
        error, launch = self.fake_run([None, None, command("stop")])
        self.assertEqual(error.state, "stopped")
        launch.return_value.__exit__.assert_called_once()

    def test_missed_pulses_stop_with_bounded_status_updates(self):
        error, launch = self.fake_run(lambda _: None)
        self.assertEqual(error.reason, "lease")
        self.assertEqual(self.elapsed, 15)
        self.assertEqual(self.emit.call_count, 7)
        self.assertEqual(self.emit.call_args.args[1], "running")
        launch.return_value.__exit__.assert_called_once()

    def test_permit_rotation_mid_run_stops_the_child(self):
        def read(_):
            if self.elapsed > 0:
                self.write_grant(token="ed" * 32)

        error, launch = self.fake_run(read)
        self.assertEqual(error.reason, "permit")
        launch.return_value.__exit__.assert_called_once()

    def test_thermal_memory_and_sustained_load_limits_are_enforced(self):
        self.temp.return_value = 75
        self.assertEqual(self.fake_run(lambda _: None)[0].reason, "temperature")
        self.temp.return_value = 41
        self.ram.return_value = False
        self.assertEqual(self.fake_run(lambda _: None)[0].reason, "memory")
        self.ram.return_value = True
        self.cpu.side_effect = [(100, 80), (300, 100)]
        self.assertEqual(self.fake_run(lambda _: None)[0].reason, "load")

    def test_matching_sol_or_pol_is_required_no_automatic_switch(self):
        sol = "Az" * 22
        for coin, address in (
            ("SOL", ADDRESS),
            ("POL", sol),
            ("SOL", "1" * 32),
            ("SOL", "1" * 44),
            ("SOL", "O" * 43),
            ("SOL", "A" * 45),
            ("SOL", "2" * 31),
            ("SOL", "a" * 34 + ".x"),
            ("XMR", ADDRESS),
            ("sol", sol),
            ("MATIC", ADDRESS),
            (None, ADDRESS),
        ):
            self.denied(dict(START, coin=coin, address=address), "invalid")
        self.denied(dict(CHECK, coin="XMR"), "invalid")
        self.assertEqual(pool.bridge(dict(CHECK, coin="SOL")), 0)
        self.emit.assert_called_with(pool.initial(CHECK), "checked")
        validated = dict(START, coin="SOL", address=sol)
        pool.validate(worker, validated)
        targets = pool.config(validated)["pools"]
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["user"], "SOL:" + sol + ".compute")
        self.assertNotIn(sol, repr(pool.unit(validated)))
        self.proc.assert_not_called()

    def test_malformed_or_repeated_control_frames_are_rejected(self):
        duplicate = b'{"trial":"' + ID.encode() + b'","action":"stop","action":"pulse"}\n'
        with self.assertRaises(pool.End):
            pool.Monitor(pool.initial(START), 0, START["threads"]).controls(duplicate, 1)
        with self.assertRaises(pool.End):
            pool.Monitor(pool.initial(START), 0, START["threads"]).output(b"x" * 8193 + b"\n", 1)
        for value in (None, {}, {"issued": True, "trial": ID}):
            worker.write("pool-last.json", value)
            self.denied(START, "replay")

    def test_unprivileged_tcp_restriction_is_mandatory_and_fails_closed(self):
        with (
            patch.object(pool.ctypes, "CDLL") as library,
            patch.object(pool.os, "geteuid", return_value=1000),
            patch.object(pool.os, "uname", return_value=Mock(machine="x86_64")),
            patch.object(pool.os, "close") as close,
        ):
            syscall = library.return_value.syscall
            syscall.return_value = 3
            with self.assertRaises(pool.End):
                tcp_guard(probe=True)
            syscall.reset_mock()
            syscall.side_effect = [4, 90, 0, 0]
            tcp_guard()
            self.assertEqual(
                [args.args[0] for args in syscall.call_args_list], [444, 444, 445, 446]
            )
            self.assertEqual(list(syscall.call_args_list[2].args[3]._obj), [2, 443])
            close.assert_called_once_with(90)
            syscall.side_effect = [4, 92, -1]
            with self.assertRaises(pool.End):
                tcp_guard()
            close.assert_called_with(92)

    def test_bridge_passes_control_stream_only_through_private_pipe(self):
        child = MagicMock()
        child.__enter__.return_value = child
        child.poll.side_effect = [None, None, 0]
        child.wait.return_value = 0
        child.stdin.write.side_effect = len
        self.proc.side_effect = None
        self.proc.return_value = child
        pool.sys.stdin.buffer.read1.side_effect = [command(), b""]
        with patch.object(pool.select, "select", return_value=([True], [], [])):
            pool.bridge(START)
        self.assertEqual(json.loads(child.stdin.write.call_args_list[0].args[0]), START)
        self.assertEqual(child.stdin.write.call_args_list[1].args[0], command())
        child.stdin.close.assert_called_once()
        self.assertNotIn(ADDRESS, repr(self.proc.call_args))
        self.assertNotIn(KEY, repr(self.proc.call_args))
        self.emit.assert_not_called()

    def test_fake_session_reaches_its_original_time_budget_no_extension_by_pulses(self):
        child = MagicMock()
        child.poll.return_value = None
        child.stdout.read.side_effect = lambda _: EVENTS if self.elapsed == 0 else JOB + SPEED
        stamp = pool.validate(worker, START)
        sent = []
        self.emit.side_effect = lambda *args: sent.append(self.elapsed)
        self.clock.sleep.side_effect = lambda _: self.advance(1)
        with (
            patch.object(
                pool,
                "control_chunk",
                side_effect=lambda _: command() if self.elapsed % 4 == 0 else None,
            ),
            patch.object(pool, "launch") as launch,
            patch.object(pool, "grant", return_value=stamp),
        ):
            launch.return_value.__enter__.return_value = child
            pool.run(worker, START, pool.initial(START), stamp, 100, Mock())
        self.assertLessEqual(self.elapsed, 15 * 60)
        self.assertGreaterEqual(self.elapsed, 15 * 60 - 3)
        self.assertTrue(all(b - a <= 3 for a, b in zip(sent, sent[1:])))
        launch.return_value.__exit__.assert_called_once()

    def test_valid_job_waits_for_all_requested_threads_before_running(self):
        for threads in (2, 4, 6):
            with self.subTest(threads=threads):
                monitor = pool.Monitor(pool.initial(START), 0, threads)
                monitor.output(LOGIN + JOB + SPEED, 1)
                self.assertFalse(monitor.running)
                self.assertIsNone(monitor.row["hashes_per_second"])
                line = READY.replace(b"4/4 (4)", f"{threads}/{threads} ({threads})".encode())
                monitor.output(line[:40], 3)
                self.assertFalse(monitor.running)
                monitor.output(line[40:] + SPEED, 4)
                self.assertTrue(monitor.running)
                self.assertEqual(monitor.row["hashes_per_second"], 2756.2)
                monitor.check(20)

    def test_thread_start_failure_partial_counts_and_missing_readiness_abort(self):
        for line in (
            b"cpu disabled (failed to start threads)\n",
            b"cpu READY threads ?/4\n",
            *(
                READY.replace(b"4/4 (4)", bad)
                for bad in (b"3/4 (4)", b"4/6 (4)", b"4/4 (8)", b"6/6 (6)")
            ),
        ):
            monitor = pool.Monitor(pool.initial(START), 0, 4)
            with self.subTest(line=line), self.assertRaises(pool.End) as error:
                monitor.output(LOGIN + JOB + line, 2)
            self.assertEqual(error.exception.reason, "runtime")
        monitor = pool.Monitor(pool.initial(START), 0, 4)
        monitor.output(LOGIN + JOB + SPEED, 1)
        monitor.check(59)
        with self.assertRaises(pool.End) as error:
            monitor.check(60)
        self.assertEqual(error.exception.reason, "runtime")

    def test_job_requires_exact_algorithm_and_host(self):
        for wrong in (b"rx/0-alt", b"rx/0.invalid", b"rx/00", b"rx/wow", b"rx/0/extra"):
            monitor = pool.Monitor(pool.initial(START), 0, 4)
            with self.subTest(algorithm=wrong), self.assertRaises(pool.End) as error:
                monitor.output(LOGIN + JOB.replace(b"rx/0", wrong), 1)
            self.assertEqual(error.exception.reason, "connection")
        monitor = pool.Monitor(pool.initial(START), 0, 4)
        monitor.output(LOGIN + JOB.replace(b" height 500", b"") + READY, 1)
        self.assertTrue(monitor.running)

    def test_only_real_accepted_work_refreshes_the_pool_activity_timer(self):
        monitor = pool.Monitor(pool.initial(START), 0, 4)
        monitor.output(EVENTS, 1)
        monitor.output(b"cpu accepted (1/0) diff 512\n" + SPEED, 290)
        monitor.check(301)
        monitor.output(b"cpu rejected (1/1) diff 512\n" + SPEED, 540)
        monitor.output(
            b"net dev donate started\ncpu accepted (2/1) diff 512\nnet dev donate finished\n"
            + SPEED,
            585,
        )
        monitor.check(589)
        with self.assertRaises(pool.End) as error:
            monitor.check(590)
        self.assertEqual(error.exception.reason, "stale")
        self.assertEqual(monitor.row["accepted"], 1)
        self.assertEqual(monitor.row["rejected"], 1)

    def test_stratum_login_rejections_have_a_specific_sanitized_reason(self):
        for text in (
            'net error: "unrecognized currency", code: -1',
            "pool login rejected",
            "invalid login " + ADDRESS,
            "not authorized",
        ):
            monitor = pool.Monitor(pool.initial(START), 0, 4)
            with self.subTest(detail=text[:10]), self.assertRaises(pool.End) as error:
                monitor.output((text + "\n").encode(), 1)
            self.assertEqual(error.exception.reason, "login")
            self.assertNotIn(ADDRESS, str(error.exception))
        monitor = pool.Monitor(pool.initial(START), 0, 4)
        monitor.output(EVENTS, 1)
        with self.assertRaises(pool.End) as error:
            monitor.output(b'net error: "unavailable", code: 2\n', 2)
        self.assertEqual(error.exception.reason, "connection")

    def test_gpu_heat_stop_leaves_cpu_until_its_deadline_with_no_gpu_restart(self):
        body = self.enable_gpu()
        row = pool.initial(body)
        stamp = pool.validate(worker, body)
        self.proc.side_effect = None
        sidecar = self.proc.return_value
        sidecar.pid = 98765
        sidecar.stdin.write.side_effect = len
        sidecar.stdout.read.return_value = (
            json.dumps(
                dict(pool.gpu_status(), state="failed", reason="temperature", temp_c=74, accepted=2)
            ).encode()
            + b"\n"
        )
        self.clock.sleep.side_effect = lambda _: self.advance(1)
        with (
            patch.object(
                pool,
                "control_chunk",
                side_effect=lambda _: command() if self.elapsed % 4 == 0 else None,
            ),
            patch.object(pool, "launch") as launch,
            patch.object(pool, "grant", return_value=stamp),
            patch.object(pool.os, "killpg") as kill,
        ):
            cpu = launch.return_value.__enter__.return_value
            cpu.poll.return_value = None
            cpu.stdout.read.side_effect = lambda _: (
                EVENTS.replace(b"4/4 (4)", b"12/12 (12)") if not self.elapsed else JOB + SPEED
            )
            pool.run(worker, body, row, stamp, 100, Mock())
            kill.assert_called_once_with(sidecar.pid, pool.signal.SIGKILL)
            sidecar.stdin.close.assert_called_once()
            self.proc.assert_called_once()
            launch.return_value.__exit__.assert_called_once()
        self.assertEqual(self.elapsed, 897)
        self.assertEqual(row["hashes_per_second"], 2756.2)
        self.assertEqual(
            (row["gpu"]["state"], row["gpu"]["reason"], row["gpu"]["accepted"]),
            ("failed", "temperature", 2),
        )
