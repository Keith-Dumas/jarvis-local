"""Synthetic laptop worker I/O only. No actual miner, server, GPU or user data."""

import contextlib
import fcntl
import importlib.util
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.compute_pool_stream import MESSAGES


def module(name):
    source = Path(__file__).resolve().parents[1] / "deploy/compute" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, source)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


spare = module("spare_cpu")
pool = module("pool_session")
ADDRESS = "0x" + "de" * 20
TEST = dict(kind="test", cpus=[12], address="")
PAID = dict(kind="pool", cpus=[8, 12], address=ADDRESS)
JOB = b"net new job from rx.unmineable.com:443 diff 512 algo rx/0 height 1\n"
LOGIN = b"net use pool rx.unmineable.com:443 TLSv1.3\n" + JOB
READY = b"cpu READY threads 1/1 (1) huge pages 0%\n"
SPEED = b"miner speed 10s/60s/15m 118.2 n/a n/a H/s\n"
BENCH = b"benchmark hashes 1M algo rx/0\n"


def payload(row):
    return json.dumps(row).encode() + b"\n"


class SpareCpuTests(unittest.TestCase):
    def setUp(self):
        self.popen = self.enterContext(patch.object(spare.subprocess, "Popen"))
        self.socket = self.enterContext(patch.object(socket, "socket", side_effect=PermissionError))
        self.tcp = self.enterContext(patch.object(pool, "tcp_guard"))
        self.enterContext(patch.object(spare.os, "set_blocking"))
        self.select = self.enterContext(
            patch.object(spare.select, "select", return_value=([0], [], []))
        )
        self.affinity = self.enterContext(
            patch.object(spare.os, "sched_getaffinity", return_value={12})
        )
        self.guard = SimpleNamespace(
            efficiency_cpus=lambda: (12,),
            _temperature=lambda: 64_999,
            _plugged_in=lambda: True,
            _available_kib=lambda: 10 * 1024**2,
        )
        self.row = dict(hashes_per_second=None, accepted=0, rejected=0, temp_c=None)

    def request(self, *pieces):
        with patch.object(spare.os, "read", side_effect=pieces):
            return spare.packet()

    def test_request_is_one_small_strict_frame(self):
        raw = payload(TEST)
        self.assertEqual(self.request(raw[:11], raw[11:]), ((12,), ""))
        self.assertEqual(self.request(payload(PAID)), ((8, 12), ADDRESS))
        changes = [
            {"cpus": [True]},
            {"cpus": [12, 12]},
            {"cpus": [8, 9, 10]},
            {"cpus": [-1]},
            {"cpus": []},
            {"cpus": [12, 8]},
            {"cpus": [1.0]},
            {"cpus": "12"},
            {"kind": "gpu"},
            {"kind": "pool"},
            {"address": ADDRESS},
            {"address": False},
            {"duration": 999},
            {"host": "invalid"},
            {"kind": "pool", "address": "0x" + "0" * 40},
            {"kind": "pool", "address": "0x" + "a" * 40},
            {"kind": "pool", "address": ADDRESS + "\n"},
        ]
        for packet in [
            *(payload(TEST | update) for update in changes),
            raw + raw,
            raw + b"x",
            b"x" * 257,
            b"{}\n",
            b"[]\n",
            b"\xff\n",
            b'{"kind":"test","kind":"test","cpus":[12],"address":""}\n',
        ]:
            with self.assertRaisesRegex(spare.Halt, "invalid"):
                self.request(packet)
        with self.assertRaisesRegex(spare.Halt, "disconnect"):
            self.request(b"")
        self.select.return_value = ([], [], [])
        with self.assertRaisesRegex(spare.Halt, "disconnect"):
            self.request(raw)
        self.popen.assert_not_called()

    def test_only_unprivileged_matching_service_and_isolated_python(self):
        status = "NoNewPrivs:\t1\nSeccomp:\t2\n"
        cgroup = "0::/user.slice/jarvis-spare-" + "b" * 32 + ".service\n"
        fake = SimpleNamespace(flags=SimpleNamespace(isolated=1), argv=["spare_cpu.py"])
        with (
            patch.object(spare, "sys", fake),
            patch.object(spare.os, "geteuid", return_value=1000) as uid,
        ):
            with patch.object(Path, "read_text", side_effect=[status, cgroup]):
                spare.supervised()
            for user, flags, unit, isolated in [
                (0, status, cgroup, 1),
                (1000, status, "bad", 1),
                (1000, status, cgroup, 0),
                (1000, status.replace("1", "0"), cgroup, 1),
                (1000, status.replace("2", "0"), cgroup, 1),
            ]:
                uid.return_value = user
                fake.flags.isolated = isolated
                with (
                    patch.object(Path, "read_text", side_effect=[flags, unit]),
                    self.assertRaisesRegex(spare.Halt, "unit"),
                ):
                    spare.supervised()

    def test_binary_verification_requires_real_owner_only_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "xmrig"
            with path.open("xb") as stream:
                stream.truncate(9934136)
            path.chmod(0o500)
            with (
                patch.object(spare, "BINARY", path),
                patch.object(spare.hashlib, "file_digest") as digest,
            ):
                with self.assertRaisesRegex(spare.Halt, "binary"):
                    spare.check_binary()
                digest.return_value.hexdigest.return_value = spare.DIGEST
                spare.check_binary()
                path.chmod(0o700)
                with self.assertRaisesRegex(spare.Halt, "binary"):
                    spare.check_binary()
        self.popen.assert_not_called()

    def test_eof_and_extra_bytes_both_revoke(self):
        with self.assertRaisesRegex(spare.Halt, "disconnect"):
            spare.connected()
        self.select.return_value = ([], [], [])
        spare.connected()

    def test_host_limits_and_cpu_affinity_required(self):
        self.assertEqual(spare.safety(self.guard, (12,), True), 64.999)
        self.affinity.return_value = {0, 12}
        with self.assertRaisesRegex(spare.Halt, "unit"):
            spare.safety(self.guard, (12,))
        self.affinity.return_value = {12}
        for field, bad, initial, why in (
            ("efficiency_cpus", (8,), False, "unit"),
            ("_temperature", 65000, True, "temperature"),
            ("_temperature", 75000, False, "temperature"),
            ("_temperature", 0, False, "temperature"),
            ("_available_kib", 10 * 1024**2 - 1, False, "memory"),
            ("_plugged_in", False, False, "load"),
        ):
            with (
                patch.object(self.guard, field, return_value=bad),
                self.assertRaisesRegex(spare.Halt, why),
            ):
                spare.safety(self.guard, (12,), initial)

    def child(self):
        self.select.return_value = ([], [], [])
        proc = self.popen.return_value.__enter__.return_value
        proc.returncode = 0
        proc.poll.return_value = None
        return proc

    def test_offline_arguments_and_no_execution_if_sockets_allowed(self):
        proc = self.child()
        self.socket.side_effect = None
        with self.assertRaisesRegex(spare.Halt, "unit"), spare.launch(pool, "", 1):
            self.fail()
        self.popen.assert_not_called()
        self.socket.side_effect = PermissionError
        self.socket.reset_mock()
        with spare.launch(pool, "", 2):
            args = self.popen.call_args.args[0]
            for expected in ("--threads=2", "--randomx-init=2", "--bench=1M", "--randomx-wrmsr=-1"):
                self.assertIn(expected, args)
            self.assertNotIn("--config", args)
            self.assertEqual(self.popen.call_args.kwargs["pass_fds"], ())
        self.tcp.assert_not_called()
        self.assertEqual(self.socket.call_count, 3)
        proc.terminate.assert_called_once()

    def test_pool_uses_only_sealed_config_and_a_single_pinned_pool(self):
        proc = self.child()
        with spare.launch(pool, ADDRESS, 2):
            self.tcp.assert_called_once_with()
            self.assertNotIn(ADDRESS, repr(self.popen.call_args))
            args = self.popen.call_args.args[0]
            (fd,) = self.popen.call_args.kwargs["pass_fds"]
            self.assertIn(f"/proc/self/fd/{fd}", args)
            doc = json.loads(os.pread(fd, 4096, 0))
            self.assertEqual(doc["cpu"]["*"]["threads"], 2)
            (only,) = doc["pools"]
            self.assertEqual(only["user"], "POL:" + ADDRESS + ".computeLaptop")
            self.assertEqual(only["url"], "rx.unmineable.com:443")
            self.assertTrue(only["tls"])
            self.assertEqual(only["tls-fingerprint"], pool.PIN)
            self.assertGreater(doc["retry-pause"], 900)
            self.assertFalse(doc["autosave"])
            self.assertTrue(fcntl.fcntl(fd, fcntl.F_GET_SEALS) & fcntl.F_SEAL_WRITE)
            with self.assertRaises(PermissionError):
                os.pwrite(fd, b"x", 0)
        proc.terminate.assert_called_once()
        self.popen.assert_called_once()
        with self.assertRaises(OSError):
            os.fstat(fd)

    def simulate(self, events, paid=False, cut=None):
        self.tick = 0
        self.frames = []

        def wait(seconds=0):
            self.tick = round(self.tick + seconds, 3)
            if cut is not None and self.tick >= cut:
                raise spare.Halt("disconnect")

        def emit(row, state):
            self.frames.append(dict(row, state=state))

        child = SimpleNamespace(
            poll=lambda: None, stdout=SimpleNamespace(read=lambda size: events.get(self.tick))
        )
        with patch.multiple(
            spare,
            now=lambda: self.tick,
            connected=wait,
            check_binary=lambda: None,
            emit=emit,
            launch=lambda *args: contextlib.nullcontext(child),
        ):
            spare.run(self.row, self.guard, pool, (12,), ADDRESS if paid else "")

    def test_offline_requires_marker_and_three_rates_and_averages_them(self):
        self.simulate(
            {0: BENCH[:8], 1: BENCH[8:], 75: SPEED, 90: SPEED, 105: SPEED.replace(b"118", b"121")}
        )
        self.assertEqual(self.tick, 108)
        self.assertEqual(self.row["hashes_per_second"], 119.2)
        self.assertEqual(self.frames[0]["state"], "starting")
        self.assertEqual(self.frames[-1]["state"], "running")
        self.assertEqual(len(self.frames), 109)
        for events, why in [
            ({0: BENCH + SPEED * 2}, "stale"),
            ({0: SPEED * 3}, "stale"),
            ({0: BENCH + b"strat", 1: b"um"}, "protocol"),
        ]:
            with self.assertRaisesRegex(spare.Halt, why):
                self.simulate(events)

    def test_slow_pool_start_and_only_pool_shares_count(self):
        events = {
            0: LOGIN,
            66: READY,
            80: SPEED,
            82: b"cpu accepted (1/0) diff 500\nnet dev donate started\ncpu accepted (2/0) diff 501\n",
            83: b"net dev donate finished\ncpu rejected (2/1) diff 510\n",
            **{t: JOB + SPEED for t in range(105, 897, 40)},
            896: SPEED.replace(b"118", b"119"),
        }
        self.simulate(events, paid=True)
        self.assertEqual(self.tick, 897)
        self.assertEqual((self.row["accepted"], self.row["rejected"]), (1, 1))
        self.assertEqual(self.row["hashes_per_second"], 119.2)
        self.assertEqual(len(self.frames), 898)

    def test_no_retry_missing_job_missing_speed_or_revocation(self):
        for events, when, why in [
            ({}, 30, "connection"),
            ({0: LOGIN}, 90, "runtime"),
            ({0: LOGIN + READY}, 90, "stale"),
            ({0: LOGIN + READY + SPEED}, 60, "stale"),
        ]:
            with self.assertRaises(pool.End) as failure:
                self.simulate(events, paid=True)
            self.assertEqual(failure.exception.reason, why)
            self.assertEqual(self.tick, when)
        for paid in (False, True):
            with self.assertRaisesRegex(spare.Halt, "disconnect"):
                self.simulate({}, paid=paid, cut=4)
            self.assertEqual(self.tick, 4)

    def test_terminal_json_is_sanitized_and_never_includes_destination(self):
        self.assertLessEqual(spare.REASONS, MESSAGES.keys())
        for exc, why in [
            (pool.End("login"), "login"),
            (pool.End(ADDRESS), "runtime"),
            (OSError(ADDRESS), "runtime"),
            (None, ""),
        ]:
            with (
                patch.object(spare.os, "umask"),
                patch.object(spare, "supervised"),
                patch.object(spare, "packet", return_value=((12,), ADDRESS)),
                patch.object(spare.runpy, "run_path", side_effect=[{}, dict(End=pool.End)]),
                patch.object(spare, "run", side_effect=exc),
                patch.object(spare.os, "write", side_effect=lambda fd, data: len(data)) as write,
            ):
                spare.main()
                write.assert_called_once()
                fd, frame = write.call_args.args
                self.assertEqual(fd, 1)
                self.assertNotIn(ADDRESS.encode(), frame)
                self.assertEqual(
                    json.loads(frame),
                    dict(self.row, state="failed" if exc else "completed", reason=why),
                )
