"""Laptop Compute tests with disposable registrations, fake pipes and no subprocesses."""

import hashlib
import io
import json
import tempfile
import threading
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from jarvis import compute, compute_records, web
from jarvis import compute_spare as spare

ADDRESS = "0x" + "1a" * 20
AT = 1_800_000_000
CPU = dict(threads=1, hashes_per_second=410.1, peak_cpu_c=68.0, at=AT)
GPU = dict(CPU, threads="gpu", hashes_per_second=18.5e6)
E_CORES = tuple(range(8, 16))
COMPUTE = "/api/compute"
POOL = COMPUTE + "/pool"
LAUNCH = spare.launch


def frame(**changes):
    row = dict(
        state="completed",
        reason="",
        accepted=0,
        rejected=0,
        hashes_per_second=420.5,
        temp_c=69,
    )
    return json.dumps({**row, **changes}).encode() + b"\n"


class SpareTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = SimpleNamespace(
            agent=SimpleNamespace(settings=SimpleNamespace(home=self.home)),
            agent_token="fixture-agent",
            token="fixture-operator",
        )
        self.wall = self.enterContext(patch.object(spare, "time"))
        self.wall.time.return_value = AT
        self.now = self.enterContext(patch.object(spare, "now", return_value=10))
        self.threads = SimpleNamespace(
            Thread=Mock(),
            Timer=Mock(),
            Event=threading.Event,
            RLock=threading.RLock,
        )
        self.enterContext(patch.object(spare, "threading", self.threads))
        self.guard = self.enterContext(patch.object(spare.guard, "check", return_value=""))
        self.temp = self.enterContext(
            patch.object(spare.guard, "_temperature", return_value=66_000)
        )
        self.cpus = self.enterContext(
            patch.object(spare.guard, "efficiency_cpus", return_value=E_CORES)
        )
        self.terms = self.enterContext(patch.object(spare.compute_pool, "terms", return_value=True))
        self.launch = self.enterContext(patch.object(spare, "launch"))
        self.proc = self.launch.return_value.__enter__.return_value
        self.proc.wait.return_value = 0
        self.selector = self.enterContext(
            patch.object(spare.selectors, "DefaultSelector")
        ).return_value.__enter__.return_value
        self.selector.select.return_value = [True]
        self.popen = self.enterContext(
            patch.object(spare.subprocess, "Popen", side_effect=AssertionError("No jobs"))
        )
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No connections")))
        self.enterContext(
            patch.object(compute, "_probe", side_effect=AssertionError("No device access"))
        )
        self.app.compute = self.monitor = compute.Monitor(self.app)
        self.addCleanup(self.monitor.close)
        self.job = self.monitor.spare
        self.root = self.job.root
        self.bin = self.root / "spare"
        self.root.mkdir(mode=0o700)
        self.bin.mkdir(mode=0o700)
        binary = b"synthetic"
        spec = (len(binary), hashlib.sha256(binary).hexdigest())
        self.enterContext(
            patch.dict(spare.BINARIES, {name: spec for name in ("xmrig", "wildrig-ng")})
        )
        for name in ("xmrig", "wildrig-ng"):
            path = self.bin / name
            path.write_bytes(binary)
            path.chmod(0o500)
        self.samples(CPU, GPU)

    def samples(self, *rows):
        compute_records.write(self.root, spare.SAMPLES, rows)

    def execute(self, *chunks):
        # Run the captured thread target synchronously, with a synthetic stdout stream.
        task = self.threads.Thread.call_args.kwargs
        with patch.object(spare.os, "read", side_effect=[*chunks, b""]):
            task["target"](*task["args"])
        self.assertFalse(self.job.busy())
        self.assertIsNone(self.job.deadline)
        view = self.job.snapshot()
        self.assertNotIn(ADDRESS, json.dumps(view))
        return view

    def api(
        self, path, body, *, token="fixture-operator", origin="http://localhost", method="POST"
    ):
        # Use real header, body and route validation without creating an HTTP server.
        h = object.__new__(web.Handler)
        h.path, h.command = path, method
        h.server = SimpleNamespace(origin="http://localhost", app=self.app)
        raw = json.dumps(body).encode()
        h.rfile = io.BytesIO(raw)
        h.headers = Message()
        for k, v in (
            ("Host", "localhost"),
            ("Origin", origin),
            ("Authorization", "Bearer " + token),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(raw))),
        ):
            h.headers[k] = v
        h._json = Mock()
        h._guard()
        self.assertTrue(compute.route(h, method, path.partition("?")[0]))
        return h._json.call_args.args[0]

    def test_api_operator_only_no_cross_origin_and_exact_shapes(self):
        review = dict(action="host-review", threads=1, address=ADDRESS)
        test = dict(action="host-test", threads=2)
        for path, body in ((COMPUTE, test), (POOL, review)):
            for changes in (
                dict(token="fixture-agent"),
                dict(token=""),
                dict(origin="http://other"),
            ):
                with self.subTest(path=path, changes=changes), self.assertRaises(PermissionError):
                    self.api(path, body, **changes)
            for extra in (
                dict(minutes=60),
                dict(device="local"),
                dict(gpu=True),
                dict(coin="SOL"),
                dict(command="anything"),
            ):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    self.api(path, {**body, **extra})
            with self.assertRaises(ValueError):
                self.api(path + "?token=none", body)
        for path, body in (
            (COMPUTE, review),
            (POOL, test),
            (COMPUTE, dict(action="host-stop", threads=2)),
            (POOL, dict(action="host-start", ticket="t")),
            (POOL, dict(action="host-start", ticket="t", confirmed=True, address=ADDRESS)),
            (POOL, dict(action="host-review", threads=1)),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.api(path, body)
        with self.assertRaises(ValueError):
            self.api(POOL, review, method="GET")
        self.assertIsNone(self.job.pending)
        self.threads.Thread.assert_not_called()

    def test_api_starts_only_reviewed_option_and_consumes_ticket(self):
        review = self.api(POOL, dict(action="host-review", threads="gpu", address=ADDRESS))
        self.assertEqual(set(review), {"ticket", "expires"})
        self.assertRegex(review["ticket"], r"^[a-f0-9]{64}$")
        self.assertEqual(review["expires"], AT + spare.compute_pool.TTL)
        self.assertNotIn(ADDRESS, json.dumps(self.monitor.snapshot(refresh=False)))
        self.terms.assert_not_called()
        self.threads.Thread.assert_not_called()
        start = dict(action="host-start", confirmed=True, ticket=review["ticket"])
        for changes in (
            dict(ticket="abc"),
            dict(ticket="é"),
            dict(confirmed=False),
            dict(confirmed=1),
        ):
            with self.assertRaises(ValueError):
                self.api(POOL, {**start, **changes})
        with self.assertRaises(ValueError):
            self.api(POOL, dict(start, action="start"))
        view = self.api(POOL, start)
        self.assertEqual(
            (view["kind"], view["threads"], view["state"]), ("pool", "gpu", "checking")
        )
        self.assertIsNone(self.job.pending)
        self.assertNotIn(ADDRESS, json.dumps(view))
        self.assertNotIn(start["ticket"], json.dumps(view))
        with self.assertRaises(ValueError):
            self.api(POOL, start)
        self.assertTrue(self.monitor.snapshot(refresh=False)["devices"][0]["busy"])
        self.assertEqual(self.monitor.pool.snapshot()["state"], "idle")
        result = self.execute(
            frame(state="running", hashes_per_second=19e6, accepted=3),
            frame(hashes_per_second=20e6, accepted=4, rejected=1),
        )
        self.assertEqual(
            (result["state"], result["accepted"], result["rejected"]), ("completed", 4, 1)
        )
        self.assertEqual((result["gpu_temp_c"], result["peak_cpu_c"]), (69, 66))
        self.assertEqual(result["samples"], [CPU, GPU])
        self.terms.assert_called_once_with("POL")
        self.launch.assert_called_once_with(self.root, self.bin / "wildrig-ng", (), ADDRESS)
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(ADDRESS.encode(), path.read_bytes())
                self.assertNotIn(start["ticket"].encode(), path.read_bytes())

    def test_offline_test_requires_fresh_sample_for_matching_option(self):
        self.samples(dict(CPU, at=AT - 86400), GPU)
        for option in (1, 2):
            with self.assertRaises(ValueError):
                self.job.review(option, ADDRESS)
        self.assertEqual(self.job.snapshot()["samples"], [GPU])
        view = self.api(COMPUTE, dict(action="host-test", threads=2))
        self.assertEqual((view["spare"]["kind"], view["spare"]["threads"]), ("test", 2))
        self.assertTrue(view["devices"][0]["busy"])
        self.assertFalse(view["jobs"])
        with self.assertRaises(ValueError):
            self.job.test("gpu")
        with self.assertRaises(ValueError):
            self.job.review("gpu", ADDRESS)
        wire = frame(state="starting", hashes_per_second=None) + frame(state="running") + frame()
        result = self.execute(wire[:12], wire[12:])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(
            result["samples"], [dict(CPU, threads=2, hashes_per_second=420.5, peak_cpu_c=69), GPU]
        )
        self.assertEqual((self.root / spare.SAMPLES).stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.root / "rates.json").exists())
        self.assertFalse((self.root / "activity.json").exists())
        self.terms.assert_not_called()
        self.launch.assert_called_once_with(self.root, self.bin / "xmrig", (8, 12), "")
        self.job.review(2, ADDRESS)

    def test_review_lifecycle_uses_both_clocks_and_handles_replacement(self):
        first = self.job.review(1, ADDRESS)["ticket"]
        second = self.job.review("gpu", ADDRESS)["ticket"]
        self.job.expire(first)
        self.assertEqual(self.job.pending["ticket"], second)
        callback = self.threads.Timer.call_args
        callback.args[1](*callback.kwargs["args"])
        self.assertIsNone(self.job.pending)
        for clock, base in ((self.wall.time, AT), (self.now, 10)):
            ticket = self.job.review(1, ADDRESS)["ticket"]
            clock.return_value = base + spare.compute_pool.TTL
            with self.assertRaises(ValueError):
                self.job.start(ticket, True)
            self.assertIsNone(self.job.pending)
            clock.return_value = base
        self.job.review(1, ADDRESS)
        self.job.test("gpu")
        self.assertIsNone(self.job.pending)
        self.terms.assert_not_called()

    def test_review_bound_to_sample_binary_and_cpus(self):
        for change in ("sample", "cpu", "binary", "power"):
            with self.subTest(change=change):
                self.samples(CPU)
                self.guard.return_value = ""
                self.cpus.return_value = E_CORES
                ticket = self.job.review(1, ADDRESS)["ticket"]
                if change == "sample":
                    self.samples(dict(CPU, hashes_per_second=700))
                elif change == "cpu":
                    self.cpus.return_value = (8, 14)
                elif change == "binary":
                    replacement = self.bin / "replacement"
                    replacement.write_bytes(b"synthetic")
                    replacement.chmod(0o500)
                    replacement.replace(self.bin / "xmrig")
                else:
                    self.guard.return_value = "Connect AC power."
                with self.assertRaises(ValueError):
                    self.job.start(ticket, True)
                self.assertIsNone(self.job.pending)
        self.threads.Thread.assert_not_called()

    def test_rejects_invalid_option_and_untrusted_inputs(self):
        for option in (0, True, False, None, "2", 3, 2.0, [], {}, "gpu "):
            with self.subTest(option=option), self.assertRaises(ValueError):
                self.job.test(option)
            with self.assertRaises(ValueError):
                self.job.review(option, ADDRESS)
        for address in ("0x" + "0" * 40, "0x" + "ab" * 32, "1" * 44, None):
            with self.assertRaises(ValueError):
                self.job.review(1, address)
        for values in (
            dict(at=AT + 100),
            dict(at=True),
            dict(threads="4"),
            dict(address=ADDRESS),
            dict(hashes_per_second=1e6),
            dict(peak_cpu_c=75),
            dict(peak_cpu_c=True),
        ):
            self.samples(dict(CPU, **values))
            self.assertEqual(self.job.snapshot()["samples"], [])
        self.threads.Thread.assert_not_called()

    def test_warm_or_loaded_gpu_disables_gpu_only(self):
        card = dict(
            name="NVIDIA GeForce RTX 4050 Laptop GPU", gpu_c=47, gpu_pct=5, vram_free_mib=5000
        )
        self.assertTrue(self.job.snapshot([card])["gpu_ready"])
        intel = dict(vendor="Intel", kind="integrated", idle_pct=98, gpu_pct=None)
        self.assertTrue(self.job.snapshot([intel, card])["gpu_ready"])
        for cards in ([], [intel], [card, card, intel], [intel, dict(card, gpu_c=48)]):
            self.assertFalse(self.job.snapshot(cards)["gpu_ready"])
        for data in (
            dict(gpu_c=48),
            dict(gpu_pct=20),
            dict(vram_free_mib=4500),
            dict(name="other"),
        ):
            row = self.job.snapshot([{**card, **data}])
            self.assertFalse(row["gpu_ready"])
            self.assertTrue(row["available"])

    def test_installation_and_availability_fail_closed(self):
        self.assertTrue(self.job.snapshot()["gpu_enabled"])
        self.guard.return_value = "Wait for AC power."
        self.assertFalse(self.job.snapshot()["available"])
        with self.assertRaises(ValueError):
            self.job.test(1)
        self.guard.return_value = ""
        gpu = self.bin / "wildrig-ng"
        gpu.chmod(0o700)
        view = self.job.snapshot()
        self.assertTrue(view["enabled"])
        self.assertFalse(view["gpu_enabled"])
        with self.assertRaises(ValueError):
            self.job.test("gpu")
        self.cpus.return_value = ()
        self.assertFalse(self.job.snapshot()["enabled"])
        self.cpus.return_value = E_CORES
        self.bin.chmod(0o755)
        self.assertFalse(self.job.snapshot()["enabled"])
        self.threads.Thread.assert_not_called()

    def test_global_stop_revokes_review_and_laptop_stop_preserves_remote_jobs(self):
        self.job.review(1, ADDRESS)
        self.monitor.change("stop")
        self.assertIsNone(self.job.pending)
        with self.assertRaises(ValueError):
            self.monitor.change("host-test", threads=1)
        with self.assertRaises(ValueError):
            self.monitor.pool_control("host-review", threads=1, address=ADDRESS)
        self.monitor.change("reset")
        self.monitor.change("host-test", threads=1)
        with patch.object(self.monitor.pool, "stop") as stop_remote:
            row = self.api(COMPUTE, dict(action="host-stop"))
            self.assertEqual(row["spare"]["state"], "stopping")
            stop_remote.assert_not_called()
        self.assertEqual(self.execute()["state"], "stopped")
        self.launch.assert_not_called()
        self.monitor.change("host-test", threads=1)
        self.monitor.change("stop")
        self.assertEqual(self.execute()["state"], "stopped")
        self.launch.assert_not_called()

    def test_provider_check_or_thread_failure_never_launches_or_replays(self):
        for result in (False, OSError(ADDRESS)):
            self.terms.side_effect = [result]
            token = self.job.review(1, ADDRESS)["ticket"]
            self.job.start(token, True)
            self.assertEqual(self.execute()["state"], "failed")
            with self.assertRaises(ValueError):
                self.job.start(token, True)
        self.threads.Thread.return_value.start.side_effect = RuntimeError(ADDRESS)
        with self.assertRaisesRegex(ValueError, "supervision"):
            self.job.test(1)
        self.assertFalse(self.job.busy())
        self.launch.assert_not_called()

    def test_metrics_reject_duplicate_fields_forgeries_and_nonfinite_values(self):
        previous = dict(accepted=4, rejected=2)

        def report(**changes):
            return frame(**{**previous, **changes})

        for raw in (
            report().replace(b"{", b'{"state":"running",', 1),
            report(rate=1),
            report(detail=ADDRESS),
            report(accepted=3),
            report(rejected=1),
            report(accepted=1e6),
            report(rejected=True),
            report(state="complete"),
            report(state="failed"),
            report(state="failed", reason=ADDRESS),
            report(state="running", reason="fee"),
            report(hashes_per_second=1e6),
            report(hashes_per_second=None),
            report(hashes_per_second=True),
            report(hashes_per_second=float("inf")),
            report(hashes_per_second=float("nan")),
            report(temp_c=None),
            report(temp_c=150),
            report(temp_c=True),
            b"null",
            b"[]",
            b"{}",
            b"\xff",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                spare.decode(raw, previous, False)
        spare.decode(report(hashes_per_second=30e6), previous, True)
        with self.assertRaises(ValueError):
            spare.decode(report(hashes_per_second=2e8), previous, True)

    def test_bad_runner_or_early_exit_never_overwrites_previous_sample(self):
        for raw in (
            b"",
            b"x" * 513,
            b"x" * 513 + b"\n",
            frame() + b"tail",
            frame() + frame(),
            frame(accepted=1),
            frame(rejected=1),
            frame(reason=ADDRESS, state="failed"),
            frame(accepted=ADDRESS),
            frame(temp_c=None),
            frame(hashes_per_second=1e9),
        ):
            with self.subTest(raw=raw):
                self.job.test(1)
                result = self.execute(raw)
                self.assertEqual(result["state"], "failed")
                self.assertEqual(result["samples"], [CPU, GPU])
        self.proc.wait.return_value = 2
        self.job.test("gpu")
        self.assertEqual(self.execute(frame())["state"], "failed")
        self.proc.wait.return_value = 0
        self.launch.return_value.__enter__.side_effect = OSError(ADDRESS)
        self.job.test(1)
        self.assertEqual(self.execute()["state"], "failed")

    def test_watchdog_and_thermal_shutdown(self):
        self.job.test(1)

        def late(timeout):
            self.now.return_value += 15
            return []

        self.selector.select.side_effect = late
        result = self.execute()
        self.assertEqual(result["state"], "failed")
        self.assertIn("reporting", result["detail"])
        self.selector.select.side_effect = None
        for option in (1, "gpu"):
            self.job.test(option)
            self.assertEqual(self.execute(frame(temp_c=75))["state"], "stopped")
        self.temp.return_value = 75_000
        self.job.test(1)
        self.assertEqual(self.execute(frame())["state"], "stopped")
        self.assertEqual(self.job.snapshot()["samples"], [CPU, GPU])

    def test_stop_and_guard_changes_during_and_after_observation(self):
        for change in ("cancel", "global", "model", "topology"):
            self.job.test("gpu")

            def interrupt(timeout):
                if change == "cancel":
                    self.job.stop()
                elif change == "global":
                    self.monitor.change("stop")
                elif change == "topology":
                    self.cpus.return_value = ()
                else:
                    self.guard.return_value = "JARVIS is busy."
                return []

            self.selector.select.side_effect = interrupt
            with self.subTest(change=change):
                self.assertIn(self.execute()["state"], ("stopped", "failed"))
            if change == "global":
                self.monitor.change("reset")
            self.cpus.return_value = E_CORES
            self.guard.return_value = ""
            self.assertEqual(self.job.snapshot()["samples"], [CPU, GPU])
        self.selector.select.side_effect = None
        self.job.test(1)

        def lose_power(*args):
            self.guard.return_value = "Laptop disconnected."
            return False

        self.launch.return_value.__exit__.side_effect = lose_power
        result = self.execute(frame())
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["samples"], [CPU, GPU])

    def test_paid_stop_and_fee_failures_only_publish_acknowledged_counts(self):
        self.job.start(self.job.review("gpu", ADDRESS)["ticket"], True)
        result = self.execute(
            frame(state="running", accepted=2, rejected=1, hashes_per_second=19e6),
            frame(state="failed", reason="fee", accepted=2, rejected=1, hashes_per_second=None),
        )
        self.assertEqual(
            (result["state"], result["accepted"], result["rejected"]), ("failed", 2, 1)
        )
        self.assertEqual(result["detail"], spare.SAFETY["fee"])
        self.assertEqual(result["samples"], [CPU, GPU])
        self.job.start(self.job.review(1, ADDRESS)["ticket"], True)
        self.monitor.close()
        self.assertEqual(self.execute()["state"], "stopped")
        self.launch.assert_called_once()
        self.terms.assert_called_once_with("POL")
        self.assertFalse(self.job.snapshot()["available"])
        with self.assertRaises(ValueError):
            self.job.test(1)

    def test_units_bound_runtime_affinity_and_network(self):
        for option, cpus in ((1, (12,)), (2, (8, 12)), ("gpu", ())):
            self.assertEqual(spare.select_cpus(option), cpus)
            for paid in (True, False):
                args = spare.unit(self.root, "fixture", cpus, paid)
                self.assertNotIn(ADDRESS, repr(args))
                for flag in (
                    "NoNewPrivileges=yes",
                    "CPUQuota=100%",
                    "Restart=no",
                    "KillMode=control-group",
                    "LimitCORE=0",
                    "Nice=19",
                    "MemorySwapMax=0",
                    "ProtectHome=tmpfs",
                    "RuntimeMaxSec=900" if paid else "RuntimeMaxSec=115",
                ):
                    self.assertIn(flag, args)
                self.assertEqual("PrivateNetwork=yes" in args, not paid)
                if cpus:
                    self.assertIn("CPUAffinity=" + " ".join(map(str, cpus)), args)
                    self.assertIn("sched_setaffinity", repr(args))
        self.popen.assert_not_called()

    def test_launch_uses_private_pipe_and_terminates_only_its_unit(self):
        proc = MagicMock()
        proc.stdin.write.side_effect = len
        proc.wait.side_effect = spare.subprocess.TimeoutExpired("fixture", 3)
        proc.poll.return_value = None
        self.popen.side_effect = None
        self.popen.return_value.__enter__.return_value = proc
        with patch.object(spare, "stage_files"), patch.object(spare.subprocess, "run") as stop:
            with LAUNCH(self.root, self.bin / "xmrig", (12,), ADDRESS) as child:
                self.assertIs(child, proc)
            self.assertNotIn(ADDRESS, repr(self.popen.call_args))
            payload = json.loads(proc.stdin.write.call_args.args[0])
            self.assertEqual(payload, dict(kind="pool", cpus=[12], address=ADDRESS))
            proc.stdin.close.assert_called_once()
            proc.kill.assert_called_once()
            name = next(k for k in self.popen.call_args.args[0] if k.startswith("--unit=")).split(
                "="
            )[1]
            self.assertRegex(name, r"^jarvis-spare-[a-f0-9]{32}$")
            self.assertEqual(stop.call_args.args[0], ["/usr/bin/systemctl", "--user", "stop", name])
