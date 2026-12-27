"""One owner-approved run or bounded test series for a single Compute device."""

import json
import math
import os
import secrets
import subprocess
import tempfile
import threading
import time

from . import compute_dedicated, compute_gpu, compute_metrics, compute_nodes
from .compute_records import Records
from .streaming import Cancelled

_IDLE = 10
_SAMPLE = 5
_POLL = 2
_ERRORS = (
    ValueError,
    OSError,
    KeyError,
    TypeError,
    OverflowError,
    RecursionError,
    subprocess.SubprocessError,
    Cancelled,
)


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _private_json(path):
    compute_nodes.private(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        return json.loads(f.read(8193))


PROFILES = {
    "gpu-copy": ("GPU copy", "mib_per_second", 7, 25),
    "compression": ("zlib", "mib_per_second", 14, 30),
    "randomx": ("RandomX (rx/0)", "hashes_per_second", 70, 90),
}


def _valid(entry):
    if type(entry) is not dict or entry.get("algorithm") not in (
        "zlib",
        "GPU copy",
        "RandomX (rx/0)",
    ):
        return False
    metric = "mib_per_second" if entry["algorithm"] != "RandomX (rx/0)" else "hashes_per_second"
    bounds = {
        "at": (1, time.time() + 60),
        "threads": (1, 65536),
        ("peak_gpu_c" if entry["algorithm"] == "GPU copy" else "peak_cpu_c"): (0.01, 150),
        metric: (0.01, 1e10),
        "elapsed_s": (1, 86400),
    }
    return (
        type(entry) is dict
        and set(entry) == {"device", "algorithm", *bounds}
        and compute_nodes.valid_name(entry["device"])
        and type(entry["threads"]) is int
        and type(entry["at"]) is int
        and all(
            type(entry[k]) in (int, float) and low <= entry[k] <= high
            for k, (low, high) in bounds.items()
        )
    )


def last_sample(path):
    try:
        entry = _private_json(path)
        if _valid(entry):
            return entry
    except _ERRORS:
        pass
    return None


def _history(home):
    try:
        entries = _private_json(home / "compute-history.json")
        if type(entries) is list and len(entries) <= 10 and all(_valid(x) for x in entries):
            return entries
    except _ERRORS:
        pass
    return []


def _save(home, history):
    with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as f:
        json.dump(history[:10], f, allow_nan=False)
    os.replace(f.name, home / "compute-history.json")


def _grant(home, item, stamp):
    return compute_nodes.grant(home, item, stamp)


def validate_plan(plan, profile):
    now = time.time()
    if (
        type(plan) is not dict
        or set(plan) != {"start_at", "end_at", "runs", "cooldown"}
        or any(type(x) is not int for x in plan.values())
    ):
        raise ValueError("Choose a complete schedule")
    start, end, count, gap = (plan[k] for k in ("start_at", "end_at", "runs", "cooldown"))
    budget = count * (_IDLE + PROFILES[profile][3] + 5) + (count - 1) * gap
    if not (
        now - 5 <= start <= now + 86400
        and 1 <= count <= 3
        and 30 <= gap <= 900
        and budget <= end - start <= 3600
        and end > now
    ):
        raise ValueError("Choose 1–3 tests with room for all tests, safety checks and cooldowns.")


class Trials:
    def __init__(self, app, registry, records=None):
        self.records = records or Records(registry.root)
        self.registry = registry
        self.home = registry.root
        self.lock = threading.Lock()
        self.thread = None
        self.cancel = None
        self.closed = False
        self.deadline = None
        self.view = dict(state="idle", device=None, profile=None, threads=None, detail="")

    def status(self):
        with self.lock:
            seconds = max(0, math.ceil(self.deadline - clock())) if self.deadline else None
            return dict(self.view, seconds_left=seconds)

    def active_device(self):
        with self.lock:
            return self.view["device"] if self.cancel else None

    def _history(self):
        entries = _history(self.home)
        prior = last_sample(self.home / "compute-benchmark.json")
        if prior and prior not in entries:
            entries.append(prior)
        return entries

    def benchmark(self):
        return next((x for x in self._history() if x["algorithm"] == "RandomX (rx/0)"), None)

    def snapshot(self, devices):
        eligible = []
        for row in devices:
            if row["kind"] != "pc" or row["state"] != "online" or row["busy"]:
                continue
            try:
                item, stamp = self.registry._read(row["id"], with_stamp=True)
                grant = _grant(self.home, item, stamp)
                cards = (row.get("telemetry") or {}).get("gpus", [])
                card = compute_gpu.single_nvidia(cards)
                has_cuda = (card.get("name") or "").startswith("NVIDIA ")
                profiles = [
                    p
                    for p in grant["profiles"]
                    if grant["expires"] > time.time() + _IDLE + PROFILES[p][3] + 5
                    and (p != "gpu-copy" or has_cuda)
                ]
                if profiles:
                    eligible.append(dict(id=row["id"], label=row["label"], profiles=profiles))
            except _ERRORS:
                continue
        return dict(self.status(), eligible=eligible, history=self._history()[:5])

    def stop(self, *, device=None):
        with self.lock:
            if self.cancel is None or device is not None and self.view["device"] != device:
                return
            if not self.cancel.is_set():
                self.cancel.set()
                self.deadline = None
                self.view.update(state="stopping", detail="Waiting for the PC to confirm the stop.")

    def close(self):
        with self.lock:
            self.closed = True
            thread = self.thread
        self.stop()
        if thread and thread.is_alive():
            thread.join(3)

    def queue(self, name, threads, profile, *, plan=None):
        if (
            not compute_nodes.valid_name(name)
            or type(threads) is not int
            or not compute_dedicated.allowed(self.home, name, threads, profile)
        ):
            raise ValueError("Choose a Compute PC and a supported thread count.")
        if not isinstance(profile, str) or profile not in PROFILES:
            raise ValueError("Choose an available Compute workload.")
        if plan is not None:
            validate_plan(plan, profile)
        try:
            item, stamp = self.registry._read(name, with_stamp=True)
            grant = _grant(self.home, item, stamp)
            if (
                profile not in grant["profiles"]
                or (plan is not None and plan["end_at"] >= grant["expires"])
                or grant["expires"] <= time.time() + _IDLE + PROFILES[profile][3] + 5
                or (item, stamp) not in self.registry._snapshots()
            ):
                raise ValueError
        except _ERRORS:
            raise ValueError("This PC needs a current permit for the selected workload.") from None
        with self.lock:
            if self.closed or self.cancel is not None:
                raise ValueError("Wait for the current Compute job to finish.")
            self.cancel = threading.Event()
            self.deadline = clock() + _IDLE
            self.view = dict(
                state="queued",
                device=name,
                profile=profile,
                threads=threads,
                detail="Checking system load, temperature and available memory.",
            )
            if plan:
                self.deadline = clock() + max(0, plan["start_at"] - time.time())
                self.view.update(
                    state="scheduled",
                    detail="Waiting for the scheduled start.",
                    start_at=plan["start_at"],
                    end_at=plan["end_at"],
                    planned_runs=plan["runs"],
                    run_number=1,
                )
            self.records.record(self.view)
            self.thread = threading.Thread(
                target=self._run,
                args=(item, stamp, grant, threads, profile, self.cancel, plan),
                name="compute-test",
                daemon=True,
            )
            try:
                self.thread.start()
            except RuntimeError:
                self.cancel = self.deadline = None
                self.view.update(state="failed", detail="Could not start the test.")
                self.records.record(self.view)
                raise ValueError("Could not start the test.") from None

    def _idle(self, item, stamp, grant, threads, cancel):
        start = previous = clock()
        while not cancel.is_set():
            if (
                not self.registry._current(item, stamp)
                or _grant(self.home, item, stamp) != grant
                or clock() - previous > _SAMPLE + 7
            ):
                raise ValueError
            previous = clock()
            answer, _, _ = compute_nodes.exchange(
                self.registry.root, item, {"type": "telemetry"}, cancel, 5
            )
            if clock() - previous > 6 or set(answer) != {"telemetry"}:
                raise ValueError
            stats = compute_metrics.normalize(answer["telemetry"])
            if (
                stats["cpu_c"] is None
                or not 0 < stats["cpu_c"] < 60
                or stats["cpu_pct"] is None
                or stats["cpu_pct"] >= 25
                or not compute_dedicated.capacity(
                    self.home, item["id"], threads, stats["threads"] or 0
                )
                or (stats["ram_available_mib"] or 0) < 6144
            ):
                return False
            if threads == 1:
                gpu = compute_gpu.single_nvidia(stats["gpus"])
                if (
                    not (gpu.get("name") or "").startswith("NVIDIA ")
                    or not 0 < (gpu["gpu_c"] or 0) < 65
                    or gpu["gpu_pct"] is None
                    or gpu["gpu_pct"] >= 20
                    or gpu["vram_used_mib"] is None
                    or (gpu["vram_total_mib"] or 0) - gpu["vram_used_mib"] < 512
                    or ("vram_free_mib" in gpu and (gpu["vram_free_mib"] or 0) < 512)
                ):
                    return False
            remain = start + _IDLE - clock()
            if remain <= 0:
                return not cancel.is_set()
            cancel.wait(min(remain, _SAMPLE))
        return False

    def _run(self, item, stamp, grant, threads, profile, cancel, plan):
        """Never resume a series after an interrupted, missed or uncertain run."""
        try:
            for number in range(1, 1 + (plan["runs"] if plan else 1)):
                if plan:
                    delay = (
                        plan["cooldown"] if number > 1 else max(0, plan["start_at"] - time.time())
                    )
                    if number > 1:
                        with self.lock:
                            if cancel.is_set():
                                break
                            self.deadline = clock() + delay
                            self.view.update(
                                state="cooldown",
                                detail="Cooling down before the next test.",
                                run_number=number,
                            )
                            self.records.record(self.view)
                    if not self._wait_for_slot(delay, cancel, item, stamp, plan, profile):
                        break
                    with self.lock:
                        if cancel.is_set():
                            break
                        self.deadline = clock() + _IDLE
                        self.view.update(
                            state="queued",
                            detail="Checking system load, temperature and available memory.",
                        )
                        self.records.record(self.view)
                self._one(item, stamp, grant, threads, profile, cancel, plan)
                with self.lock:
                    if cancel.is_set() or self.view["state"] != "completed":
                        break
        finally:
            with self.lock:
                if self.view["state"] in ("scheduled", "cooldown", "queued", "running", "stopping"):
                    if cancel.is_set():
                        self.view.update(state="stopped", detail="Stopped. No more tests will run.")
                    else:
                        self.view.update(
                            state="interrupted",
                            detail="Time window or permission changed. No further tests.",
                        )
                    self.records.record(self.view)
                self.deadline = self.cancel = None

    def _wait_for_slot(self, delay, cancel, item, stamp, plan, profile):
        # Check the boot clock as well as UTC. A sleeping host cannot replay
        # missed jobs or squeeze another run into the end of a window.
        target = clock() + delay
        due = time.time() + delay
        while not cancel.is_set():
            remaining = target - clock()
            if (
                not self.registry._current(item, stamp)
                or abs(due - time.time() - remaining) > 5
                or time.time() > due + 5
                or clock() > target + 5
            ):
                return False
            if remaining <= 0:
                return (
                    plan["start_at"] <= time.time() + 0.5
                    and time.time() + _IDLE + PROFILES[profile][3] + 2 <= plan["end_at"]
                )
            cancel.wait(min(remaining, 2))
        return False

    def _one(self, item, stamp, grant, threads, profile, cancel, plan):
        status, detail = (
            "failed",
            "Check the connection, permit and worker sensors before retrying.",
        )
        algorithm, metric, low, timeout = PROFILES[profile]
        sensor, ceiling = ("peak_gpu_c", 78) if profile == "gpu-copy" else ("peak_cpu_c", 75)
        started = False
        row = None
        try:
            if not self._idle(item, stamp, grant, threads, cancel):
                status, detail = (
                    "interrupted",
                    "Check GPU load, temperature and available memory."
                    if profile == "gpu-copy"
                    else "This job needs a cool idle CPU, enough RAM and valid sensors.",
                )
                return
            if plan and time.time() + timeout + 2 > plan["end_at"]:
                status, detail = "interrupted", "There is no time for another complete test."
                return
            with self.lock:
                if cancel.is_set() or self.closed:
                    return
                self.deadline = clock() + timeout
                deadline = self.deadline
                self.view.update(state="running", detail="Starting the isolated test.")
                self.records.record(self.view)
            packet = dict(
                type="offline_trial",
                trial=secrets.token_hex(16),
                token=grant["token"],
                threads=threads,
                profile=profile,
                issued=time.time_ns() // 1_000_000,
            )
            while clock() < deadline + 4:
                if plan and time.time() >= plan["end_at"]:
                    cancel.set()
                # A pause changes the enrollment stamp. Only a stop for the old
                # job may still go out, never a new start or a lease extension.
                # Serialize file checks with pause/resume, without holding the
                # registry lock during any network access.
                with self.registry.lock:
                    if cancel.is_set():
                        if not started:
                            return
                        current, revision, token = compute_nodes._load(self.home, item["id"])
                        if (
                            dict(current, enabled=True) != item
                            or revision[1:] != stamp[1:]
                            or token != grant["token"]
                        ):
                            raise ValueError
                        action = "cancel"
                    else:
                        if (
                            not self.registry._current(item, stamp)
                            or _grant(self.home, item, stamp) != grant
                            or not compute_dedicated.allowed(
                                self.home, item["id"], threads, profile
                            )
                        ):
                            raise ValueError
                        action = "poll" if started else "start"
                        if cancel.is_set():
                            continue
                started = True
                reply, _, _ = compute_nodes.exchange(
                    self.home, item, dict(packet, action=action), threading.Event(), 5
                )
                if (
                    type(reply) is not dict
                    or set(reply) != {"state", "trial", "result"}
                    or reply["trial"] != packet["trial"]
                ):
                    raise ValueError
                state = reply["state"]
                if state != "completed" and reply["result"] is not None:
                    raise ValueError
                if state == "completed":
                    result = reply["result"]
                    if type(result) is not dict or set(result) != {
                        "threads",
                        sensor,
                        metric,
                        "elapsed_s",
                    }:
                        raise ValueError
                    row = dict(result, device=item["id"], algorithm=algorithm, at=int(time.time()))
                    if (
                        not _valid(row)
                        or row["threads"] != threads
                        or row[sensor] >= ceiling
                        or not low <= row["elapsed_s"] <= timeout
                    ):
                        raise ValueError
                    status, detail = (
                        "completed",
                        "Offline result saved. No pool connection or payout.",
                    )
                    return
                if state == "interrupted":
                    status, detail = (
                        "interrupted",
                        "Worker released the device. No automatic restart.",
                    )
                    return
                if state == "failed":
                    detail = (
                        "The worker could not complete this test. Check sensors and workload setup."
                    )
                    return
                if state not in ("starting", "running", "stopping"):
                    raise ValueError
                with self.lock:
                    if not cancel.is_set() and state == "running":
                        self.view.update(
                            detail="Running on the selected PC with network access blocked."
                        )
                if action == "cancel":
                    time.sleep(0.25)
                else:
                    cancel.wait(_POLL)
            raise ValueError
        except _ERRORS:
            if started:
                detail = f"Stop unconfirmed. The PC has a 15-second lease and a {timeout}-second time limit."
        finally:
            with self.lock:
                if cancel.is_set() and (not started or status in ("interrupted", "completed")):
                    status, detail = "stopped", "Test stopped."
                elif status == "completed":
                    try:
                        if self.closed or _grant(self.home, item, stamp) != grant:
                            raise ValueError
                        self.records.save(row, self._history)
                    except _ERRORS:
                        status, detail = (
                            "failed",
                            "Permission changed or the result could not be saved.",
                        )
                self.view.update(state=status, detail=detail)
                self.deadline = None
                self.records.record(self.view)
