"""Offline checks for private Compute registrations, trial control and bounded history."""

import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_compute import SAMPLE, add_worker

from jarvis import compute_nodes
from jarvis import compute_trials as trials
from jarvis.streaming import Cancelled

RESULT = dict(threads=4, peak_cpu_c=49.5, hashes_per_second=2000.5, elapsed_s=74)
COMPRESSED = dict(threads=4, peak_cpu_c=41.5, mib_per_second=185.0, elapsed_s=15)
GPU = dict(
    name="NVIDIA Example",
    vram_total_mib=6144,
    vram_used_mib=5632,
    gpu_pct=19,
    gpu_c=64,
    watts=34,
)
GPU_COPY = dict(threads=1, peak_gpu_c=68.0, mib_per_second=18000.0, elapsed_s=8)
GPU_PROFILES = ["compression", "randomx", "gpu-copy"]
ROW = dict(
    kind="pc",
    id="cedar",
    label="Test PC",
    state="online",
    busy=False,
    profiles=["compression", "randomx"],
)


def reply(request, state, result=None):
    return dict(state=state, trial=request["trial"], result=result)


class HubFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = SimpleNamespace(home=self.root)
        self.registry = compute_nodes.Registry(self.settings)
        self.hub = self.registry.root
        self.item = add_worker(self.hub)
        self.folder = self.hub / "devices" / "cedar"
        self.config = self.folder / "device.json"
        self.key = self.folder / "key"
        self.token = self.item["token"]
        self.history = self.hub / "compute-history.json"
        self.process = self.enterContext(
            patch.object(compute_nodes.subprocess, "Popen", side_effect=AssertionError)
        )

    def permit(self, **changes):
        self.config.write_text(json.dumps(dict(self.item, **changes)))


class ComputeRegistryTests(HubFixture):
    def test_registration_metadata_excludes_token_and_grant_is_revision_bound(self):
        item, stamp = self.registry._read("cedar", with_stamp=True)
        self.assertNotIn("token", item)
        self.assertEqual(self.registry._snapshots(), [(item, stamp)])
        self.assertEqual(compute_nodes.grant(self.hub, item, stamp)["token"], self.token)
        self.assertTrue(self.registry._current(item, stamp))
        self.registry.enable("cedar", False)
        self.assertFalse(self.registry._read("cedar")["enabled"])
        self.assertFalse(self.registry._current(item, stamp))
        with self.assertRaises(ValueError):
            compute_nodes.grant(self.hub, item, stamp)
        self.registry.enable("cedar", True)
        item, stamp = self.registry._read("cedar", with_stamp=True)
        self.permit(token="cd" * 32)
        self.assertFalse(self.registry._current(item, stamp))
        with self.assertRaises(ValueError):
            compute_nodes.grant(self.hub, item, stamp)

    def test_missing_exposed_linked_or_invalid_records_are_skipped(self):
        for changes in (
            dict(id="other"),
            dict(profiles=[]),
            dict(profiles=["randomx"]),
            dict(profiles=["compression", "online"]),
            dict(token="cd"),
            dict(token="AB" * 32),
            dict(expires=True),
            dict(expires=-1),
            dict(shell="untrusted"),
            dict(label="unsafe\nlabel"),
            dict(target="fixture@example.org"),
            dict(target="fixture@127.0.0.1"),
            dict(target="fixture@169.254.169.254"),
            dict(target="fixture@8.8.8.8"),
            dict(target="fixture@192.168.1.3 -p 2222"),
        ):
            with self.subTest(fields=changes):
                self.permit(**changes)
                self.assertFalse(self.registry._snapshots())
        self.permit()
        for path in (self.hub, self.folder.parent, self.folder, self.config, self.key):
            mode = path.stat().st_mode & 0o777
            path.chmod(mode | 0o040)
            self.assertFalse(self.registry._snapshots())
            path.chmod(mode)
        link = self.root / "link"
        link.hardlink_to(self.key)
        self.assertFalse(self.registry._snapshots())
        self.key.unlink()
        self.key.symlink_to(link)
        self.assertFalse(self.registry._snapshots())
        self.key.unlink()
        self.assertFalse(self.registry._snapshots())

    def test_paused_marker_symlink_cannot_be_removed_by_resume(self):
        marker = self.folder / "paused"
        marker.symlink_to(self.config)
        self.assertFalse(self.registry._snapshots())
        with self.assertRaises(ValueError):
            self.registry.enable("cedar", True)
        self.assertTrue(marker.is_symlink())
        self.assertEqual(json.loads(self.config.read_text()), self.item)

    def test_cancelled_expired_and_unknown_operations_cannot_reach_transport(self):
        item = self.registry._read("cedar")
        cancel = threading.Event()
        for device, request in (
            (dict(item, enabled=False), {"type": "telemetry"}),
            (dict(item, expires=10), {"type": "telemetry"}),
            (item, {"type": "ask", "prompt": "unrelated"}),
            (item, {"type": "telemetry", "extra": "data"}),
            (item, {"type": "offline_trial", "payload": "x" * 1025}),
        ):
            with self.subTest(request=request), self.assertRaises(ValueError):
                compute_nodes.exchange(self.hub, device, request, cancel, 1)
        cancel.set()
        with self.assertRaises(Cancelled):
            compute_nodes.exchange(self.hub, item, {"type": "telemetry"}, cancel, 1)

    def _pipe_response(self, raw):
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "wb") as out:
            out.write(raw)
        self.process.side_effect = None
        proc = self.process.return_value.__enter__.return_value
        proc.stdout = self.enterContext(os.fdopen(read_fd, "rb"))
        proc.wait.return_value = proc.poll.return_value = 0
        return proc

    def test_transport_only_uses_the_compute_key_and_strict_host_pinning(self):
        raw = b'{"telemetry":{}}'
        proc = self._pipe_response(raw)
        item = self.registry._read("cedar")
        request = {"type": "telemetry"}
        reply, sent, received = compute_nodes.exchange(
            self.hub, item, request, threading.Event(), 1
        )
        self.assertEqual(reply, {"telemetry": {}})
        self.assertEqual(received, len(raw))
        packet = proc.stdin.write.call_args.args[0]
        self.assertEqual(sent, len(packet))
        self.assertEqual(json.loads(packet), request)
        args = self.process.call_args.args[0]
        self.assertEqual(args[-1], self.item["target"])
        self.assertEqual(args[args.index("-i") + 1], str(self.key))
        for flag in (
            "StrictHostKeyChecking=yes",
            "IdentitiesOnly=yes",
            "IdentityAgent=none",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
        ):
            self.assertIn("-o" + flag, args)
        self.assertNotIn(self.token, repr(self.process.call_args))
        self.assertFalse(self.process.call_args.kwargs.get("shell"))
        proc.kill.assert_not_called()

    def test_transport_rejects_malformed_or_oversize_replies_and_kills_stalled_process(self):
        item = self.registry._read("cedar")

        def exchange(timeout=1):
            return compute_nodes.exchange(
                self.hub, item, {"type": "telemetry"}, threading.Event(), timeout
            )

        for data in (b"", b"invalid", b"[]", b'{"error":"refused"}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self._pipe_response(data)
                exchange()
        proc = self._pipe_response(b"{}")
        proc.wait.return_value = 1
        with self.assertRaises(ValueError):
            exchange()
        proc = self._pipe_response(b"{}")
        proc.poll.return_value = None
        with (
            patch.object(compute_nodes.os, "read", return_value=b"x" * 8192),
            self.assertRaises(ValueError),
        ):
            exchange()
        proc.kill.assert_called_once()
        proc.kill.reset_mock()
        with self.assertRaises(ValueError):
            exchange(0)
        proc.kill.assert_called_once()


class TrialHostTests(HubFixture):
    def setUp(self):
        super().setUp()
        app = SimpleNamespace(agent=SimpleNamespace(settings=self.settings))
        self.trials = trials.Trials(app, self.registry)
        self.sensor = lambda: SAMPLE
        self.packets = []
        self.respond = lambda request: reply(request, "interrupted")
        self.transport = self.enterContext(
            patch.object(compute_nodes, "exchange", side_effect=self.exchange)
        )
        self.enterContext(patch.multiple(trials, _POLL=0.005, _SAMPLE=0.005, _IDLE=0))
        self.addCleanup(self.trials.close)

    def exchange(self, root, item, request, cancel, timeout):
        if request == {"type": "telemetry"}:
            return {"telemetry": self.sensor()}, 0, 0
        self.packets.append(request)
        return self.respond(request), 0, 0

    def settle(self, expected):
        thread = self.trials.thread
        thread.join(3)
        self.assertFalse(thread.is_alive())
        state = self.trials.snapshot([ROW])
        self.assertEqual(state["state"], expected, state)
        self.assertIsNone(state["seconds_left"])
        self.assertIsNone(self.trials.cancel)
        self.assertIsNone(self.trials.active_device())
        return state

    def actions(self):
        return [x["action"] for x in self.packets]

    def queue(self, profile="randomx"):
        self.trials.queue("cedar", 4, profile)

    def test_only_permitted_profiles_and_current_devices(self):
        for changes in (dict(token="bad"), dict(expires=1), dict(expires=int(time.time()) + 2)):
            self.permit(**changes)
            self.assertFalse(self.trials.snapshot([ROW])["eligible"])
            with self.assertRaises(ValueError):
                self.queue()
        self.permit(profiles=["compression"])
        with self.assertRaises(ValueError):
            self.queue()
        self.registry.enable("cedar", False)
        with self.assertRaises(ValueError):
            self.queue("compression")
        self.registry.enable("cedar", True)
        self.transport.assert_not_called()
        self.queue("compression")
        self.settle("interrupted")
        self.assertEqual(self.packets[0]["profile"], "compression")

    def test_only_online_registered_workers_are_eligible(self):
        for changed in (
            dict(state="offline"),
            dict(busy=True),
            dict(kind="host"),
            dict(state="expired"),
        ):
            self.assertFalse(self.trials.snapshot([dict(ROW, **changed)])["eligible"])
        with (
            patch.object(self.registry, "_snapshots", return_value=[]),
            self.assertRaises(ValueError),
        ):
            self.queue()
        self.trials.close()
        with self.assertRaises(ValueError):
            self.queue()
        self.transport.assert_not_called()

    def test_remaining_permission_window_is_checked_per_profile(self):
        self.permit(expires=int(time.time()) + 60)
        with patch.object(trials, "_IDLE", 10):
            eligible = self.trials.snapshot([ROW])["eligible"]
            self.assertEqual(eligible[0]["profiles"], ["compression"])
            with self.assertRaises(ValueError):
                self.queue("randomx")
        self.transport.assert_not_called()
        self.queue("compression")
        self.settle("interrupted")

    def test_failed_thread_creation_releases_queue(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            with self.assertRaises(ValueError):
                self.queue()
        self.assertIsNone(self.trials.active_device())
        self.transport.assert_not_called()
        self.queue()
        self.settle("interrupted")

    def test_compression_alone_never_supplies_an_earning_estimate(self):
        self.respond = lambda p: reply(p, "completed", COMPRESSED)
        self.queue("compression")
        self.assertEqual(self.settle("completed")["history"][0]["algorithm"], "zlib")
        self.assertIsNone(self.trials.benchmark())

    def test_gpu_copy_requires_explicit_permission_and_a_single_thread(self):
        with self.assertRaises(ValueError):
            self.trials.queue("cedar", 1, "gpu-copy")
        self.permit(profiles=GPU_PROFILES)
        for threads in (0, 2, 4, 6, True, 1.0):
            with self.subTest(threads=threads), self.assertRaises(ValueError):
                self.trials.queue("cedar", threads, "gpu-copy")
        for cpu_profile in ("compression", "randomx"):
            with self.assertRaises(ValueError):
                self.trials.queue("cedar", 1, cpu_profile)
        self.transport.assert_not_called()
        self.sensor = lambda: dict(SAMPLE, gpus=[GPU])
        self.respond = lambda p: reply(p, "completed", GPU_COPY)
        self.trials.queue("cedar", 1, "gpu-copy")
        data = self.settle("completed")
        self.assertEqual(self.packets[0]["profile"], "gpu-copy")
        self.assertEqual(self.packets[0]["threads"], 1)
        gpu_result = data["history"][0]
        self.assertEqual(gpu_result["algorithm"], "GPU copy")
        self.assertEqual(gpu_result["peak_gpu_c"], GPU_COPY["peak_gpu_c"])
        self.assertEqual(gpu_result["mib_per_second"], GPU_COPY["mib_per_second"])
        self.assertNotIn("peak_cpu_c", gpu_result)
        self.assertIsNone(self.trials.benchmark())

    def test_gpu_copy_checks_the_nvidia_card_on_a_hybrid_pc(self):
        self.permit(profiles=GPU_PROFILES)
        igpu = dict(
            name="Intel Graphics",
            vendor="Intel",
            kind="integrated",
            idle_pct=96,
            gpu_pct=None,
            gpu_c=None,
            watts=None,
            vram_total_mib=None,
            vram_used_mib=None,
        )
        for cards, eligible in (([igpu], False), ([GPU, igpu, GPU], False), ([igpu, GPU], True)):
            device = dict(ROW, telemetry=dict(SAMPLE, gpus=cards))
            profiles = self.trials.snapshot([device])["eligible"][0]["profiles"]
            self.assertEqual("gpu-copy" in profiles, eligible)
            self.assertIn("compression", profiles)
        self.respond = lambda p: reply(p, "completed", GPU_COPY)
        for cards in ([igpu], [igpu, dict(GPU, gpu_pct=80)], [GPU, igpu, GPU]):
            self.sensor = lambda: dict(SAMPLE, gpus=cards)
            self.trials.queue("cedar", 1, "gpu-copy")
            self.settle("interrupted")
        self.assertFalse(self.packets)
        self.sensor = lambda: dict(SAMPLE, gpus=[igpu, GPU])
        self.trials.queue("cedar", 1, "gpu-copy")
        self.settle("completed")
        self.assertEqual(len(self.packets), 1)

    def test_gpu_copy_rejects_missing_hot_loaded_or_low_memory_hardware(self):
        self.permit(profiles=GPU_PROFILES)
        for gpus in (
            [],
            [GPU, GPU],
            [dict(GPU, name="Other GPU")],
            [dict(GPU, gpu_c=None)],
            [dict(GPU, gpu_c=0)],
            [dict(GPU, gpu_c=65)],
            [dict(GPU, gpu_pct=None)],
            [dict(GPU, gpu_pct=20)],
            [dict(GPU, vram_total_mib=None)],
            [dict(GPU, vram_used_mib=None)],
            [dict(GPU, vram_used_mib=5633)],
        ):
            with self.subTest(gpus=gpus):
                self.sensor = lambda: dict(SAMPLE, gpus=gpus)
                self.trials.queue("cedar", 1, "gpu-copy")
                self.settle("interrupted")
        self.assertFalse(self.packets)

    def test_gpu_copy_rejects_invalid_or_mislabeled_results(self):
        self.permit(profiles=GPU_PROFILES)
        self.sensor = lambda: dict(SAMPLE, gpus=[GPU])
        for bad in (
            dict(GPU_COPY, peak_cpu_c=45),
            dict(GPU_COPY, peak_gpu_c=0),
            dict(GPU_COPY, peak_gpu_c=78),
            dict(GPU_COPY, threads=2),
            dict(GPU_COPY, elapsed_s=6),
            dict(GPU_COPY, elapsed_s=26),
            dict(GPU_COPY, mib_per_second=float("nan")),
            dict(GPU_COPY, mib_per_second=-1),
        ):
            with self.subTest(result=bad):
                self.respond = lambda p: reply(p, "completed", bad)
                self.trials.queue("cedar", 1, "gpu-copy")
                self.assertFalse(self.settle("failed")["history"])
        self.assertFalse(self.history.exists())

    def test_compression_and_randomx_save_distinct_units_without_overwriting(self):
        for profile, result in (("randomx", RESULT), ("compression", COMPRESSED)):
            self.respond = lambda p: reply(p, "completed", result)
            self.queue(profile)
            data = self.settle("completed")
            self.assertEqual(self.packets[-1]["profile"], profile)
            self.assertEqual(data["history"][0]["device"], "cedar")
        compression, randomx = data["history"]
        self.assertEqual(compression["algorithm"], "zlib")
        self.assertEqual(compression["mib_per_second"], COMPRESSED["mib_per_second"])
        self.assertNotIn("hashes_per_second", compression)
        self.assertEqual(randomx["algorithm"], "RandomX (rx/0)")
        self.assertEqual(randomx["hashes_per_second"], RESULT["hashes_per_second"])
        self.assertNotIn("mib_per_second", randomx)
        self.assertEqual(self.trials.benchmark(), randomx)
        self.assertFalse((self.root / self.history.name).exists())

    def test_rejects_mixed_units_and_mismatched_reports(self):
        for profile, result in (
            ("randomx", COMPRESSED),
            ("compression", RESULT),
            ("compression", dict(COMPRESSED, elapsed_s=74)),
            ("compression", dict(COMPRESSED, hashes_per_second=1)),
            ("compression", dict(COMPRESSED, mib_per_second=0)),
            ("compression", dict(COMPRESSED, mib_per_second=float("inf"))),
            ("compression", dict(COMPRESSED, mib_per_second=True)),
        ):
            with self.subTest(profile=profile, result=result):
                self.respond = lambda p: reply(p, "completed", result)
                self.queue(profile)
                self.assertFalse(self.settle("failed")["history"])
        self.assertFalse(self.history.exists())

    def test_idle_checks_must_cover_entire_window_and_send_one_fixed_request(self):
        self.now = 100

        def sample():
            self.now += 1
            return SAMPLE

        self.sensor = sample

        def respond(packet):
            if packet["action"] == "start":
                return reply(packet, "starting")
            if len(self.packets) == 2:
                return reply(packet, "running")
            self.now += 74
            return reply(packet, "completed", RESULT)

        self.respond = respond
        with patch.object(trials, "clock", lambda: self.now), patch.object(trials, "_IDLE", 4):
            self.queue()
            data = self.settle("completed")
        self.assertEqual(self.transport.call_count, 7)
        self.assertEqual(self.actions(), ["start", "poll", "poll"])
        packet = self.packets[0]
        self.assertEqual(
            set(packet), {"action", "type", "trial", "token", "issued", "threads", "profile"}
        )
        self.assertEqual(packet["type"], "offline_trial")
        self.assertEqual(packet["profile"], "randomx")
        self.assertEqual(packet["threads"], 4)
        self.assertEqual(packet["token"], self.token)
        self.assertRegex(packet["trial"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.packets[1:], [dict(packet, action="poll")] * 2)
        self.assertEqual(data["history"][0]["hashes_per_second"], RESULT["hashes_per_second"])
        self.assertEqual(self.history.stat().st_mode & 0o077, 0)
        for secret in (self.token, packet["trial"], self.item["target"]):
            self.assertNotIn(secret, self.history.read_text() + json.dumps(data))

    def test_sensors_and_capacity_deny_start(self):
        for conditions in (
            dict(cpu_c=None),
            dict(cpu_c=0),
            dict(cpu_c=-1),
            dict(cpu_c=60),
            dict(cpu_pct=None),
            dict(cpu_pct=25),
            dict(threads=7),
            dict(ram_available_mib=6143),
            dict(threads=None),
        ):
            with self.subTest(conditions=conditions):
                self.sensor = lambda: dict(SAMPLE, **conditions)
                self.queue()
                self.settle("interrupted")
        self.assertFalse(self.packets)
        self.assertFalse(self.history.exists())

    def test_suspend_during_final_sensor_read_fails_closed(self):
        self.now = 100

        def stale():
            self.now += 90
            return SAMPLE

        self.sensor = stale
        with patch.object(trials, "clock", lambda: self.now), patch.object(trials, "_IDLE", 60):
            self.queue()
            self.settle("failed")
        self.assertFalse(self.packets)

    def test_invalid_results_do_not_replace_a_previous_sample(self):
        previous = dict(RESULT, at=int(time.time()), algorithm="RandomX (rx/0)", device="cedar")
        trials._save(self.hub, [previous])
        for bad in (
            dict(threads=6),
            dict(threads=4.0),
            dict(raw="hidden"),
            dict(elapsed_s=69),
            dict(elapsed_s=91),
            dict(peak_cpu_c=75),
            dict(hashes_per_second=float("nan")),
            dict(hashes_per_second=True),
            dict(peak_cpu_c=-1),
            dict(peak_cpu_c=0),
            dict(peak_cpu_c=None),
        ):
            with self.subTest(fields=bad):
                self.respond = lambda p: reply(p, "completed", dict(RESULT, **bad))
                self.queue()
                self.assertEqual(self.settle("failed")["history"], [previous])
        for bad in (
            dict(state="unknown"),
            dict(state="interrupted"),
            dict(trial="another"),
            dict(log="hidden"),
        ):
            with self.subTest(fields=bad):
                self.respond = lambda p: dict(reply(p, "completed", RESULT), **bad)
                self.queue()
                self.assertEqual(self.settle("failed")["history"], [previous])

    def test_expiry_rotation_and_revocation_in_flight_discard_late_result(self):
        for change in ("expiry", "key", "revoke"):
            with self.subTest(change=change):
                self.config.touch(mode=0o600)
                self.permit()

                def reply_late(p):
                    if change == "expiry":
                        self.permit(expires=1)
                    elif change == "key":
                        self.key.unlink()
                        self.key.touch(mode=0o600)
                    else:
                        self.config.unlink()
                    return reply(p, "completed", RESULT)

                self.respond = reply_late
                self.queue()
                self.assertFalse(self.settle("failed")["history"])
        self.assertFalse(self.history.exists())

    def test_expiry_during_final_sample_cannot_start_and_queue_is_reusable(self):
        def expire():
            self.permit(expires=1)
            return SAMPLE

        self.sensor = expire
        self.trials.queue("cedar", 2, "randomx")
        self.assertFalse(self.settle("failed")["history"])
        self.assertFalse(self.packets)
        self.sensor = lambda: SAMPLE
        self.permit()
        self.trials.queue("cedar", 2, "randomx")
        self.assertFalse(self.settle("interrupted")["history"])
        self.assertEqual(self.actions(), ["start"])
        self.assertEqual(self.packets[0]["threads"], 2)

    def test_stop_while_poll_waits_discards_a_late_completed_result(self):
        def respond(packet):
            if packet["action"] == "start":
                return reply(packet, "running")
            self.trials.stop()
            return reply(packet, "completed", dict(RESULT, threads=6))

        self.respond = respond
        self.trials.queue("cedar", 6, "randomx")
        self.assertFalse(self.settle("stopped")["history"])
        self.assertEqual(self.actions(), ["start", "poll"])
        self.assertFalse(self.history.exists())

    def test_cancel_waits_for_pause_marker_mutation_without_holding_lock_over_ssh(self):
        started = threading.Event()
        release = threading.Event()
        sent = threading.Event()

        def respond(packet):
            if packet["action"] == "start":
                started.set()
                release.wait(2)
                return reply(packet, "running")
            sent.set()
            return reply(packet, "interrupted")

        self.respond = respond
        self.queue()
        try:
            self.assertTrue(started.wait(1))
            self.assertTrue(self.registry.lock.acquire(timeout=1))
            try:
                self.trials.stop(device="cedar")
                release.set()
                # Pause is still writing the marker. The cancelling thread must
                # not try to read a changing directory or contact the PC yet.
                self.assertFalse(sent.wait(0.1))
                (self.folder / "paused").touch(mode=0o600)
            finally:
                self.registry.lock.release()
        finally:
            release.set()
        self.settle("stopped")
        self.assertTrue(sent.is_set())
        self.assertEqual(self.actions(), ["start", "cancel"])

    def test_cancel_does_not_send_old_permission_to_replaced_registration(self):
        for changed in ("token", "key", "target"):
            self.packets.clear()
            self.permit()

            def replace_during_start(packet):
                if packet["action"] == "start":
                    self.trials.stop()
                    if changed == "key":
                        self.key.unlink()
                        self.key.touch(mode=0o600)
                    elif changed == "target":
                        self.permit(target="other@192.168.0.2")
                    else:
                        self.permit(token="ef" * 32)
                    return reply(packet, "running")
                return reply(packet, "interrupted")

            with self.subTest(changed=changed):
                self.respond = replace_during_start
                self.queue()
                self.assertIn("unconfirmed", self.settle("failed")["detail"].lower())
                self.assertEqual(self.actions(), ["start"])

    def test_timeout_or_ambiguous_disconnect_never_replays_start(self):
        for phase in ("start", "poll", "timeout"):
            self.packets.clear()
            self.now = 100

            def lose(p):
                if phase == p["action"]:
                    raise ConnectionError("fixture-private")
                if phase == "timeout":
                    self.now += 100
                return reply(p, "running")

            self.respond = lose
            with self.subTest(phase=phase), patch.object(trials, "clock", lambda: self.now):
                self.queue()
                data = self.settle("failed")
                self.assertEqual(self.actions().count("start"), 1)
                self.assertIn("unconfirmed", data["detail"].lower())
                self.assertNotIn("fixture-private", json.dumps(data))
                self.assertFalse(data["history"])

    def test_competing_queue_requests_and_stop_during_start(self):
        entered, release = threading.Event(), threading.Event()

        def hold(p):
            if p["action"] == "start":
                entered.set()
                release.wait(3)
                return reply(p, "running")
            return reply(p, "interrupted")

        self.respond = hold

        def queue():
            try:
                self.queue()
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(6) as pool:
            try:
                futures = [pool.submit(queue) for _ in range(6)]
                self.assertTrue(entered.wait(2))
                self.assertEqual(sum(f.result(2) for f in futures), 1)
                pool.submit(self.trials.stop).result(1)
                self.assertEqual(self.trials.snapshot([ROW])["state"], "stopping")
                self.assertFalse(queue())
            finally:
                release.set()
        self.assertFalse(self.settle("stopped")["history"])
        self.assertEqual(self.actions(), ["start", "cancel"])

    def test_history_is_private_bounded_and_rejects_unknown_fields(self):
        entries = [
            dict(RESULT, at=i, algorithm="RandomX (rx/0)", device="cedar") for i in range(20, 0, -1)
        ]
        trials._save(self.hub, entries)
        self.assertEqual(trials._history(self.hub), entries[:10])
        self.assertEqual(self.trials.snapshot([])["history"], entries[:5])
        self.history.chmod(0o644)
        self.assertFalse(self.trials.snapshot([])["history"])
        self.history.chmod(0o600)
        self.history.write_text(json.dumps([dict(entries[0], secret="private")]))
        self.assertFalse(self.trials.snapshot([])["history"])
        self.history.unlink()
        self.history.symlink_to(self.config)
        self.assertFalse(self.trials.snapshot([])["history"])
