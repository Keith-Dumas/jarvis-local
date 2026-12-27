"""Exercise the Compute browser API with disposable files and synthetic hardware."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import test_qwen_warm

from jarvis import agent_nodes, compute, compute_metrics, compute_nodes, compute_trials

SAMPLE = dict(
    cpu="Example CPU",
    threads=12,
    cpu_pct=3.0,
    cpu_c=36,
    ram_total_mib=16384,
    ram_available_mib=12288,
    gpus=[],
    uptime_s=500,
)
QUEUE = dict(action="queue", device="cedar", threads=4, profile="compression")
CANCEL = {"action": "cancel-trial"}
PAUSE = {"action": "pause", "device": "cedar"}
RESUME = {"action": "resume", "device": "cedar"}
STOP = {"action": "stop"}
RESET = {"action": "reset"}


def add_worker(root, **overrides):
    """Set up the real private-file registry, but never use any SSH credentials."""
    item = dict(
        id="cedar",
        target="fixture@192.168.0.1",
        label="Test PC",
        profiles=["compression", "randomx"],
        expires=int(time.time()) + 3600,
        token="ab" * 32,
    )
    item.update(overrides)
    folder = root / "devices" / item["id"]
    for path in (root, root / "devices", folder):
        path.mkdir(mode=0o700, exist_ok=True)
    (folder / "key").touch(mode=0o600)
    config = folder / "device.json"
    config.touch(mode=0o600)
    config.write_text(json.dumps(item))
    return item


class ComputeWebTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.m = self.app.compute
        self.hub = self.root / "compute-hub"
        self.assertEqual(self.m.registry.root, self.hub)
        self.assertNotEqual(self.app.team.registry.root, self.hub)
        self.local = self.enterContext(
            patch.object(compute_metrics, "snapshot", return_value=SAMPLE)
        )
        self.remote = self.enterContext(
            patch.object(compute_nodes, "exchange", return_value=({"telemetry": SAMPLE}, 0, 0))
        )
        self.enterContext(patch.object(agent_nodes, "exchange", side_effect=AssertionError))
        self.folder = self.hub / "devices" / "cedar"

    def test_bursts_between_samples_and_restart_or_replacement(self):
        disk = dict(
            name="sda",
            kind="SSD",
            size_mib=2048,
            read_mib=2,
            write_mib=10,
            read_mib_s=0,
            write_mib_s=0,
        )
        before = dict(SAMPLE, drives=[disk])
        now = dict(disk, read_mib=34, write_mib=26)
        after = dict(SAMPLE, uptime_s=508, drives=[now.copy()])
        compute._drive_interval(after, before, 8)
        self.assertEqual(after["drives"][0], dict(now, read_mib_s=4, write_mib_s=2))
        for uptime, change, seconds in (
            (1, {}, 8),
            (508, {"name": "sdb"}, 8),
            (508, {"size_mib": 4096}, 8),
            (508, {"read_mib": 0}, 8),
            (508, {"read_mib": None}, 8),
            (599, {}, 99),
        ):
            drive = dict(now, **change)
            compute._drive_interval(dict(after, uptime_s=uptime, drives=[drive]), before, seconds)
            self.assertEqual(drive, dict(now, **change))

    def settle(self):
        thread = self.m.trials.thread
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(self.m.trials.cancel)
        return self.m.snapshot(refresh=False)["trial"]

    def test_requires_browser_token_and_same_origin_even_for_controls(self):
        self.assertEqual(self.request("/compute.js")[0], 200)
        for body in (None, QUEUE, CANCEL, PAUSE, RESUME, STOP, RESET):
            for headers in (
                {"Authorization": ""},
                {"Authorization": "Bearer " + self.app.agent_token},
                {"Origin": "https://other.invalid"},
                {"Sec-Fetch-Site": "cross-site"},
            ):
                with self.subTest(body=body, headers=list(headers)):
                    self.assertEqual(self.request("/api/compute", body, headers)[0], 403)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.assertFalse(self.hub.exists())

    def test_only_exact_actions_and_known_profiles(self):
        add_worker(self.hub)
        for body in (
            {},
            {"action": []},
            {"action": "drill"},
            {"action": "run"},
            {"action": "start", "address": "unknown"},
            {"mode": "shared"},
            {"action": "pause"},
            {"action": "resume"},
            {"action": "queue", "device": "cedar", "threads": 4},
            dict(QUEUE, command="run"),
            dict(QUEUE, token="untrusted"),
            dict(QUEUE, pool="example.invalid"),
            dict(CANCEL, device="cedar"),
            dict(STOP, device="cedar"),
            dict(RESET, token=True),
            dict(PAUSE, enabled=True),
            dict(RESUME, device="../cedar"),
            *(dict(QUEUE, device=name) for name in ("local", "../cedar", "iphone", ["cedar"], "")),
            *(dict(QUEUE, threads=n) for n in (0, 8, True, None, "2", 2.0, -4, [])),
            *(dict(QUEUE, profile=p) for p in ("", "online", "zlib", "RandomX", [], None, True)),
        ):
            with self.subTest(body=body):
                self.api("compute", body, 400)
        self.api("compute?peer=x", status=400)
        self.api("compute?device=cedar", QUEUE, 400)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.assertIsNone(self.m.trials.thread)
        self.assertFalse((self.folder / "paused").exists())

    def test_empty_hub_has_no_side_effects_and_stop_survives_restart(self):
        first = self.api("compute")
        self.assertFalse(first["stopped"])
        self.assertFalse(first["trial"]["eligible"])
        self.assertFalse(self.hub.exists())
        self.assertTrue(self.api("compute", STOP)["stopped"])
        marker = self.hub / "compute-stop"
        self.assertTrue(marker.is_file())
        self.assertEqual(marker.stat().st_mode & 0o077, 0)
        # A monitor only needs the settings object, even when there is no AI team.
        app = SimpleNamespace(agent=SimpleNamespace(settings=self.settings))
        other = compute.Monitor(app)
        self.addCleanup(other.close)
        self.assertTrue(other.snapshot(refresh=False)["stopped"])
        self.assertFalse(self.api("compute", RESET)["stopped"])
        self.assertFalse(other.snapshot(refresh=False)["stopped"])
        self.assertFalse(marker.exists())
        self.remote.assert_not_called()

    def test_cached_get_is_telemetry_only_and_independent_of_ai_team(self):
        item = add_worker(self.hub)
        with (
            patch.object(self.app.team, "running", {"_selected": ["cedar"]}),
            patch.object(self.app.team.registry, "_snapshots", side_effect=AssertionError),
        ):
            first = self.api("compute")
            self.assertEqual(first["devices"], self.api("compute")["devices"])
        self.assertEqual([d["state"] for d in first["devices"]], ["online", "online"])
        self.assertEqual([d["id"] for d in first["trial"]["eligible"]], ["cedar"])
        self.assertEqual(first["trial"]["state"], "idle")
        self.assertNotIn("drill", first)
        self.assertFalse(first["stopped"])
        self.assertIsNone(self.m.trials.thread)
        self.local.assert_called_once()
        self.remote.assert_called_once()
        self.assertEqual(self.remote.call_args.args[2], {"type": "telemetry"})
        for secret in (item["target"], item["token"], str(self.hub), self.app.token):
            self.assertNotIn(secret, json.dumps(first))

    def test_independent_monitor_never_restores_work_or_uses_compute_credential(self):
        from jarvis import monitor_nodes

        permit = ("read-only", int(time.time()) + 400)
        with (
            patch.object(self.m, "_monitor", side_effect=lambda item: permit if item else None),
            patch.object(monitor_nodes, "registration", return_value=permit),
            patch.object(monitor_nodes, "snapshot", return_value=SAMPLE) as readings,
        ):
            pause = dict(action="pause-monitor", device="cedar")
            resume = dict(action="resume-monitor", device="cedar")
            add_worker(self.hub)
            self.api("compute", pause, 400)
            self.api("compute", resume, 400)
            add_worker(self.hub, expires=10)
            data = self.api("compute")
            row = data["devices"][1]
            self.assertTrue(row["monitor_only"])
            self.assertEqual((row["state"], row["monitor_state"]), ("expired", "online"))
            self.assertIsNotNone(row["telemetry"])
            self.assertFalse(row["profiles"])
            self.assertFalse(data["trial"]["eligible"])
            self.api("compute", QUEUE, 400)
            self.api("compute", RESUME, 400)
            self.api("compute", pause)
            self.assertEqual(self.api("compute")["devices"][1]["monitor_state"], "disabled")
            self.api("compute", resume)
            self.assertEqual(self.api("compute")["devices"][1]["monitor_state"], "online")
            self.api("compute", STOP)
            self.assertIsNone(self.api("compute")["devices"][1]["telemetry"])
            self.api("compute", RESET)
            self.app.team.pause_remote(True)
            self.assertIsNone(self.api("compute")["devices"][1]["telemetry"])
            self.assertEqual(readings.call_count, 2)
            self.remote.assert_not_called()

    def test_pause_resume_revoke_and_reregister_invalidate_cache(self):
        add_worker(self.hub)
        self.api("compute")
        paused = self.api("compute", PAUSE)
        self.assertTrue((self.folder / "paused").is_file())
        self.assertFalse(paused["trial"]["eligible"])
        self.assertIsNone(paused["devices"][1]["telemetry"])
        self.api("compute", QUEUE, 400)
        self.api("compute")
        self.remote.assert_called_once()
        self.api("compute", RESUME)
        self.assertFalse((self.folder / "paused").exists())
        self.assertEqual(self.api("compute")["devices"][1]["state"], "online")
        add_worker(self.hub, expires=10)
        row = self.api("compute")["devices"][1]
        self.assertEqual(row["state"], "expired")
        self.assertIsNone(row["telemetry"])
        add_worker(self.hub)
        self.remote.return_value = ({"unsupported": True}, 0, 0)
        self.assertEqual(self.api("compute")["devices"][1]["state"], "unsupported")
        (self.folder / "key").unlink()
        self.assertEqual(len(self.api("compute")["devices"]), 1)
        self.assertIsNone(self.m.trials.thread)

    def test_key_rotation_during_read_discards_stale_sample(self):
        add_worker(self.hub)

        def change(*args):
            key = self.folder / "key"
            key.unlink()
            key.touch(mode=0o600)
            return {"telemetry": SAMPLE}, 0, 0

        self.remote.side_effect = change
        data = self.api("compute")
        self.assertIsNone(data["devices"][1]["telemetry"])
        self.assertFalse(data["trial"]["eligible"])

    def test_malformed_peer_or_missing_sensors_never_hide_other_machines(self):
        add_worker(self.hub)
        self.remote.return_value = ({"telemetry": dict(SAMPLE, private="never display")}, 0, 0)
        data = self.api("compute")
        self.assertNotIn("never display", json.dumps(data))
        self.assertEqual(data["devices"][0]["state"], "online")
        self.assertIsNone(data["devices"][1]["telemetry"])
        self.m.cache.clear()
        self.local.side_effect = OSError()
        self.remote.side_effect = ValueError("sensitive exception")
        data = self.api("compute")
        self.assertNotIn("sensitive", json.dumps(data))
        self.assertEqual([d["state"] for d in data["devices"]], ["unavailable", "offline"])

    def test_stop_not_queued_behind_probes(self):
        add_worker(self.hub)
        started, release = threading.Event(), threading.Event()

        def slow(*args):
            started.set()
            release.wait(5)
            return {"telemetry": SAMPLE}, 0, 0

        self.remote.side_effect = slow
        with ThreadPoolExecutor(2) as pool:
            first, other = pool.submit(self.m.snapshot), pool.submit(self.m.snapshot)
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(self.api("compute", STOP)["stopped"])
                self.assertFalse(first.done())
            finally:
                release.set()
            self.assertTrue(first.result()["stopped"])
            self.assertTrue(other.result()["stopped"])
        self.remote.assert_called_once()

    def test_queued_cancel_is_local_and_global_stop_latches_until_explicit_reset(self):
        add_worker(self.hub)
        with patch.object(compute_trials, "_IDLE", 30):
            queued = self.api("compute", QUEUE)
            self.assertEqual(queued["trial"]["state"], "queued")
            self.api("compute", QUEUE, 400)
            self.api("compute", CANCEL)
            self.assertEqual(self.settle()["state"], "stopped")
            self.assertFalse(self.api("compute", CANCEL)["stopped"])
            self.api("compute", QUEUE)
            self.assertTrue(self.api("compute", STOP)["stopped"])
            self.assertEqual(self.settle()["state"], "stopped")
            self.api("compute", QUEUE, 400)
            self.api("compute", PAUSE)
            self.api("compute", RESUME)
            self.api("compute", QUEUE, 400)
            self.assertFalse(self.api("compute", RESET)["stopped"])
            self.api("compute", QUEUE)
            self.api("compute", CANCEL)
            self.assertFalse(self.settle()["history"])
        self.assertTrue(all(c.args[2] == {"type": "telemetry"} for c in self.remote.call_args_list))

    def test_pause_only_cancels_the_selected_computer(self):
        add_worker(self.hub)
        add_worker(self.hub, id="pine", label="Other PC")
        with patch.object(compute_trials, "_IDLE", 30):
            self.api("compute", QUEUE)
            self.api("compute", dict(PAUSE, device="pine"))
            self.assertFalse(self.m.trials.cancel.is_set())
            self.api("compute", PAUSE)
            self.assertFalse(self.settle()["history"])
            self.api("compute", QUEUE, 400)
            self.api("compute", RESUME)
            self.assertIsNone(self.m.trials.cancel)
        self.assertFalse(self.m.stop_path.exists())

    def test_pause_after_start_still_sends_cancel_when_marker_has_changed(self):
        add_worker(self.hub)
        started, release = threading.Event(), threading.Event()
        packets = []

        def respond(root, item, packet, cancel, timeout):
            if packet == {"type": "telemetry"}:
                return {"telemetry": SAMPLE}, 0, 0
            packets.append(packet)
            if packet["action"] == "start":
                started.set()
                release.wait(4)
            state = "interrupted" if packet["action"] == "cancel" else "running"
            return dict(state=state, trial=packet["trial"], result=None), 0, 0

        self.remote.side_effect = respond
        with patch.object(compute_trials, "_IDLE", 0):
            try:
                self.api("compute", QUEUE)
                self.assertTrue(started.wait(2))
                self.api("compute", PAUSE)
                self.assertTrue((self.folder / "paused").is_file())
            finally:
                release.set()
            self.assertEqual(self.settle()["state"], "stopped")
        self.assertEqual(packets[1:], [dict(packets[0], action="cancel")])
        self.assertFalse(self.api("compute")["trial"]["eligible"])

    def test_persistence_failure_still_stops_the_session(self):
        add_worker(self.hub)
        self.hub.chmod(0o755)
        self.api("compute", STOP, 400)
        self.hub.chmod(0o700)
        self.assertFalse(self.m.stop_path.exists())
        self.assertTrue(self.m.snapshot(refresh=False)["stopped"])
        self.api("compute", QUEUE, 400)
        self.assertFalse(self.api("compute", RESET)["stopped"])
        self.remote.assert_not_called()

    def test_global_stop_reaches_running_worker_and_discards_results(self):
        add_worker(self.hub)
        started = threading.Event()
        actions = []

        def respond(root, item, packet, cancel, timeout):
            if packet == {"type": "telemetry"}:
                return {"telemetry": SAMPLE}, 0, 0
            actions.append(packet["action"])
            started.set()
            state = "interrupted" if packet["action"] == "cancel" else "running"
            return dict(state=state, trial=packet["trial"], result=None), 0, 0

        self.remote.side_effect = respond
        with patch.object(compute_trials, "_IDLE", 0):
            self.api("compute", dict(QUEUE, profile="randomx"))
            self.assertTrue(started.wait(2))
            self.assertTrue(self.api("compute", STOP)["stopped"])
            self.assertEqual(self.settle()["state"], "stopped")
        self.assertEqual(actions.count("start"), 1)
        self.assertEqual(actions[-1], "cancel")
        self.assertFalse((self.hub / "compute-history.json").exists())

    def test_reset_never_follows_a_symlink(self):
        add_worker(self.hub)
        target = self.folder / "device.json"
        before = target.read_bytes()
        self.m.stop_path.symlink_to(target)
        self.assertTrue(self.api("compute")["stopped"])
        self.api("compute", RESET, 400)
        self.assertTrue(self.m.stop_path.is_symlink())
        self.assertEqual(target.read_bytes(), before)
