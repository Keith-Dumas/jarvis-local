"""Bounded multi-PC scheduling with entirely synthetic workers and clocks."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_compute import QUEUE, SAMPLE, add_worker
from test_compute_trials import COMPRESSED, RESULT, reply

from jarvis import compute, compute_metrics, compute_nodes, compute_trials


def plan(**updates):
    start = int(time.time())
    return (
        dict(QUEUE, action="schedule", start_at=start, end_at=start + 180, runs=2, cooldown=30)
        | updates
    )


class HubSchedule(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = SimpleNamespace(agent=SimpleNamespace(settings=SimpleNamespace(home=self.home)))
        self.hub = compute.Monitor(self.app)
        self.root = self.hub.home
        add_worker(self.root)
        add_worker(self.root, id="pine", label="PC 2", target="fixture@192.168.0.2")
        self.enterContext(patch.object(compute_metrics, "snapshot", return_value=SAMPLE))
        self.packets = []
        self.respond = lambda device, p: reply(p, "completed", COMPRESSED)
        self.enterContext(patch.object(compute_nodes, "exchange", side_effect=self.exchange))
        self.enterContext(patch.multiple(compute_trials, _IDLE=0, _POLL=0.01))
        self.addCleanup(self.hub.close)

    def exchange(self, root, item, request, cancel, timeout):
        if request == {"type": "telemetry"}:
            return {"telemetry": SAMPLE}, 0, 0
        self.packets.append((item["id"], request["action"]))
        return self.respond(item["id"], request), 0, 0

    def settle(self, *names):
        for name in names:
            job = self.hub.workers[name]
            job.thread.join(3)
            self.assertFalse(job.thread.is_alive())
        return self.hub.snapshot(refresh=False)

    def test_parallel_results_survive_simultaneous_completion(self):
        ready = threading.Barrier(2, timeout=2)

        def respond(device, request):
            ready.wait()
            return reply(request, "completed", RESULT)

        self.respond = respond
        for name in ("cedar", "pine"):
            self.hub.change("queue", device=name, threads=4, profile="randomx")
        data = self.settle("cedar", "pine")
        for results in [data["rates"], data["trial"]["history"], data["jobs"]]:
            self.assertEqual(sorted(x["device"] for x in results), ["cedar", "pine"])
        self.assertEqual(sum(x["state"] == "completed" for x in data["events"]), 2)
        self.assertFalse(data["log_error"])
        self.assertEqual((self.root / "activity.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("fixture@", json.dumps(data))

    def test_disconnect_one_pc_does_not_stop_second_or_retry(self):
        def respond(device, request):
            if device == "pine":
                raise ConnectionError("private fixture")
            return reply(request, "completed", COMPRESSED)

        self.respond = respond
        self.hub.change(**QUEUE)
        self.hub.change(**plan(device="pine"))
        data = self.settle("cedar", "pine")
        self.assertEqual(
            {job["device"]: job["state"] for job in data["jobs"]},
            {"cedar": "completed", "pine": "failed"},
        )
        self.assertEqual(self.packets.count(("pine", "start")), 1)
        self.assertNotIn("private fixture", json.dumps(data))
        self.assertEqual(len(data["trial"]["history"]), 1)

    def test_target_cancel_global_stop_and_duplicate_run(self):
        start = int(time.time()) + 100
        for name in ("cedar", "pine"):
            self.hub.change(**plan(device=name, start_at=start, end_at=start + 500))
        with self.assertRaises(ValueError):
            self.hub.change(**QUEUE)
        with self.assertRaises(ValueError):
            self.hub.change("cancel-trial")
        self.hub.change("cancel-trial", device="cedar")
        info = self.settle("cedar")
        self.assertEqual([j["state"] for j in info["jobs"]], ["stopped", "scheduled"])
        self.hub.change("stop")
        self.assertTrue(self.settle("pine")["stopped"])
        self.assertFalse(self.packets)
        other = compute.Monitor(self.app)
        self.addCleanup(other.close)
        restarted = other.snapshot(refresh=False)
        self.assertTrue(restarted["stopped"])
        self.assertEqual(restarted["jobs"], [])
        self.assertEqual(len(restarted["events"]), 4)

    def test_global_stop_cancels_both_active_pcs(self):
        started = {key: threading.Event() for key in ("cedar", "pine")}

        def respond(device, p):
            started[device].set()
            return reply(p, "interrupted" if p["action"] == "cancel" else "running")

        self.respond = respond
        for device in started:
            self.hub.change(**dict(QUEUE, device=device))
        for signal in started.values():
            self.assertTrue(signal.wait(2))
        self.hub.change("stop")
        data = self.settle(*started)
        self.assertEqual([j["state"] for j in data["jobs"]], ["stopped", "stopped"])
        for device in started:
            self.assertEqual(self.packets.count((device, "cancel")), 1)

    def test_schedule_bounds_and_permission(self):
        now = int(time.time())
        for values in [
            dict(start_at=now - 7),
            dict(end_at=now + 3601),
            dict(runs=4),
            dict(runs=True),
            dict(runs=0),
            dict(cooldown=29),
            dict(cooldown=901),
            dict(start_at=now + 86410, end_at=now + 86560),
            dict(end_at=now + 65),
            dict(end_at=now + 99.9),
            dict(profile="randomx", end_at=now + 100),
            dict(extra="command"),
            dict(start_at=now + 3590, end_at=now + 3700),
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.hub.change(**plan(**values))
        self.assertFalse(self.hub.workers)
        self.assertFalse(self.packets)

    def test_scheduled_runs_honor_count_and_preserve_event_order(self):
        seen = []

        def slot(job, delay, *args):
            seen.append(delay)
            return True

        with patch.object(compute_trials.Trials, "_wait_for_slot", slot):
            self.hub.change(**plan(runs=3, end_at=int(time.time()) + 300))
            data = self.settle("cedar")
        self.assertEqual(seen, [0, 30, 30])
        self.assertEqual(self.packets, [("cedar", "start")] * 3)
        self.assertEqual(data["jobs"][0]["run_number"], 3)
        self.assertEqual(
            [row["state"] for row in data["events"]][::-1],
            ["scheduled", "queued", "running", "completed"]
            + ["cooldown", "queued", "running", "completed"] * 2,
        )

    def test_stopping_cooldown_prevents_next_launch(self):
        self.hub.change(**plan())
        deadline = time.monotonic() + 2
        while self.hub.trials.status()["state"] != "cooldown" and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.hub.trials.status()["state"], "cooldown")
        self.hub.change("pause", device="cedar")
        data = self.settle("cedar")
        self.assertEqual(data["jobs"][0]["state"], "stopped")
        self.assertEqual(self.packets, [("cedar", "start")])
        self.assertEqual(len(data["trial"]["history"]), 1)

    def test_expired_slot_cannot_catch_up_after_sleep(self):
        target = int(time.time()) + 20
        with patch.object(compute_trials, "clock", side_effect=[100, 100, 100, 260, 260, 260]):
            self.hub.change(**plan(start_at=target, end_at=target + 300))
            data = self.settle("cedar")
        self.assertFalse(self.packets)
        self.assertEqual(data["jobs"][0]["state"], "interrupted")

    def test_rates_retained_outside_history_and_poisoned_events_rejected(self):
        self.respond = lambda device, p: reply(
            p, "completed", RESULT if p["profile"] == "randomx" else COMPRESSED
        )
        self.hub.change(**dict(QUEUE, profile="randomx"))
        self.settle("cedar")
        for _ in range(16):
            self.hub.change(**QUEUE)
            data = self.settle("cedar")
        self.assertEqual(len(data["events"]), 48)
        self.assertEqual(len(data["rates"]), 1)
        self.assertEqual(data["rates"][0]["hashes_per_second"], RESULT["hashes_per_second"])
        self.assertTrue(all(item["algorithm"] == "zlib" for item in data["trial"]["history"]))
        for key in ("activity", "rates"):
            (self.root / (key + ".json")).write_text('[{"untrusted":"private content"}]')
        self.assertEqual(self.hub.snapshot()["rates"], [])
        self.assertEqual(self.hub.snapshot()["events"], [])
