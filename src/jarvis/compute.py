"""Independent, on-demand Compute workspace for the authenticated local operator."""

import os
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import (
    build_remote,
    compute_dedicated,
    compute_gpu,
    compute_metrics,
    compute_nodes,
    compute_roles,
    monitor_nodes,
    web_search,
)
from .compute_market import Market
from .compute_pool import Pool
from .compute_records import Records
from .compute_spare import Spare
from .compute_trials import Trials
from .streaming import Cancelled

_SAMPLE_TTL = 8
_FAILURES = (
    ValueError,
    TypeError,
    KeyError,
    OSError,
    OverflowError,
    RecursionError,
    subprocess.SubprocessError,
    Cancelled,
)


def _probe(root, item, cancel, role_token=None, monitor_revision=None):
    try:
        if item is None:
            sample = compute_metrics.snapshot()
        elif monitor_revision is not None:
            sample = monitor_nodes.snapshot(root.parent, item, monitor_revision, cancel)
        else:
            request = (
                {"type": "ai_telemetry", "token": role_token}
                if role_token
                else {"type": "telemetry"}
            )
            response, _, _ = compute_nodes.exchange(root, item, request, cancel, 5)
            if type(response) is not dict or set(response) != {"telemetry"}:
                return "unsupported", None
            sample = response["telemetry"]
        return "online", compute_metrics.normalize(sample)
    except _FAILURES:
        return ("offline" if item else "unavailable"), None


def _drive_interval(sample, previous, elapsed):
    """Count bursts between refreshes, without keeping a history on disk."""
    if not sample or not previous or not 2 <= elapsed <= 45:
        return
    uptime, prior = sample["uptime_s"], previous["uptime_s"]
    if uptime is None or prior is None or uptime <= prior or abs(uptime - prior - elapsed) > 2:
        return
    last = {d["name"]: d for d in previous.get("drives", [])}
    for drive in sample.get("drives", []):
        old = last.get(drive["name"])
        if not old or any(old[k] != drive[k] for k in ("kind", "size_mib")):
            continue
        totals = ("read_mib", "write_mib")
        if any(old[k] is None or drive[k] is None or drive[k] < old[k] for k in totals):
            continue
        for key in totals:
            rate = (drive[key] - old[key]) / elapsed
            if rate <= 2**32:
                drive[key + "_s"] = round(rate, 3)


class Monitor:
    def __init__(self, app):
        self.team = getattr(app, "team", None)
        self.switching = None
        self.registry = compute_nodes.Registry(app.agent.settings)
        self.home = self.registry.root
        self.market = Market(self.home)
        self.records = Records(self.home)
        self.workers = {}
        self.pool = Pool(self.registry)
        self.spare = Spare(app, self.home)
        # Last submitted job is retained for older single-worker clients.
        self.trials = Trials(None, self.registry, self.records)
        self.stop_path = self.home / "compute-stop"
        self.lock = threading.Lock()
        self.probe_lock = threading.Lock()
        self.closed = threading.Event()
        self.cache = {}
        self.stop_generation = 0
        self.latched = False
        self.build_checks = build_remote.Checks(self, app)

    def close(self):
        with self.lock:
            self.closed.set()
            self.pool.stop()
            jobs = list(self.workers.values())
            for job in jobs:
                job.stop()
        self.spare.close()
        self.pool.close()
        for job in jobs:
            job.close()

    def _stopped(self):
        if self.latched:
            return True
        try:
            self.stop_path.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def change(self, action, *, device=None, threads=None, profile=None, **plan):
        # This lock never spans SSH. A stop cannot race between preflight and queue.
        with self.lock:
            if self.closed.is_set():
                raise ValueError("Compute is closing")
            if action == "stop":
                self.stop_generation += 1
                self.latched = True
                self.spare.stop()
                self.pool.stop()
                for job in self.workers.values():
                    job.stop()
                try:
                    self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
                    compute_nodes.private(self.home, True)
                    self.stop_path.touch(mode=0o600, exist_ok=False)
                except FileExistsError:
                    pass
                except (OSError, ValueError):
                    raise ValueError(
                        "Stopped this session. Check permissions to save the stop."
                    ) from None
            elif action == "host-stop":
                self.spare.stop()
            elif action == "host-test":
                if self._stopped():
                    raise ValueError("Allow Compute before testing the laptop.")
                self.spare.test(threads)
            elif action == "reset":
                try:
                    compute_nodes.private(self.home, True)
                    compute_nodes.private(self.stop_path)
                    self.stop_path.unlink()
                except FileNotFoundError:
                    pass
                except (OSError, ValueError):
                    raise ValueError("Check the local Compute stop marker") from None
                self.latched = False
            elif action in ("pause-monitor", "resume-monitor"):
                if not compute_nodes.valid_name(device):
                    raise ValueError("Choose a monitored PC")
                self.registry.enable(device, action == "resume-monitor", monitoring_only=True)
            elif action in ("pause", "resume"):
                if not compute_nodes.valid_name(device):
                    raise ValueError("Choose a registered Compute device")
                if action == "pause":
                    self.pool.stop(device)
                if action == "pause" and device in self.workers:
                    self.workers[device].stop()
                self.registry.enable(device, action == "resume")
            elif action == "cancel-trial":
                if device is None:
                    active = [j for j in self.workers.values() if j.active_device()]
                    if len(active) > 1:
                        raise ValueError("Choose a specific PC to stop")
                    if active:
                        active[0].stop()
                elif compute_nodes.valid_name(device) and device in self.workers:
                    self.workers[device].stop()
                else:
                    raise ValueError("Unknown Compute job")
            elif action in ("queue", "schedule"):
                if self._stopped():
                    raise ValueError("Allow Compute before queuing a new job")
                if not compute_nodes.valid_name(device):
                    raise ValueError("Select a registered Compute device")
                if self.pool.active_device() == device:
                    raise ValueError("Stop pool mining on this PC before queuing a test.")
                worker = self.workers.get(device)
                if worker is None:
                    worker = Trials(None, self.registry, self.records)
                worker.queue(device, threads, profile, plan=plan if action == "schedule" else None)
                self.trials = worker
                self.workers[device] = worker
                # Bound completed rows if machines are removed and new ones enrolled.
                if len(self.workers) > compute_nodes.MAX_WORKERS:
                    known = {x["id"] for x, _ in self.registry._snapshots()}
                    self.workers = {
                        n: j for n, j in self.workers.items() if n in known or j.active_device()
                    }
            else:
                raise ValueError("Unknown Compute action")

    def pool_control(self, action, **args):
        with self.lock:
            if action == "stop":
                self.pool.stop()
            elif self.closed.is_set() or self._stopped():
                raise ValueError("Allow Compute before setting up a pool session.")
            else:
                if action == "host-review":
                    return self.spare.review(**args)
                if action == "host-start":
                    return self.spare.start(**args)
                busy = {job.active_device() for job in self.workers.values()}
                if action == "review":
                    return self.pool.review(busy, **args)
                if action != "start":
                    raise ValueError("Unknown pool action.")
                self.pool.start(busy, **args)
            return self.pool.snapshot()

    def _measurement(self, item, stamp, monitor=None):
        if not item:
            return stamp, self.closed, None, None
        if item["expires"] <= time.time():
            if not monitor or not item["enabled"] or self._stopped() or not self.team:
                return None
            try:
                lease = self.team.remote_access()
            except PermissionError:
                return None
            key = (stamp, "monitor", monitor[0], lease, self.stop_generation)
            return key, compute_roles._LoadGate(self.closed, lease), None, monitor[0]
        if item["enabled"]:
            return stamp, self.closed, None, None
        if not self.team or self._stopped():
            return None
        pair = compute_roles.telemetry_pair(self.home, item)
        if not pair:
            return None
        try:
            lease = self.team.remote_access()
        except PermissionError:
            return None
        # Never reuse an AI sample after a pause, role change or key rotation.
        key = (stamp, pair.revision, lease)
        return key, compute_roles._LoadGate(self.closed, lease), pair.token, None

    def _monitor(self, item):
        if item and "quick_pin" in item:
            return monitor_nodes.registration(self.home.parent, item)
        return None

    def _devices(self, refresh):
        # At most one batch of SSH probes, even with several browser tabs.
        # POST responses use only cached readings, so Stop never waits for SSH.
        registry = self.registry
        if refresh:
            self.probe_lock.acquire()
        try:
            snapshots = registry._snapshots()
            rows = [(None, None), *snapshots]
            cache = self.cache
            if refresh and not self.closed.is_set():
                updated = {}
                with ThreadPoolExecutor(max_workers=compute_nodes.MAX_WORKERS + 1) as pool:
                    live = {}
                    for item, stamp in rows:
                        name = item["id"] if item else "local"
                        measurement = self._measurement(item, stamp, self._monitor(item))
                        if not measurement:
                            continue
                        key, gate, token, revision = measurement
                        prior = cache.get(name)
                        if prior and prior[0] == key and time.monotonic() - prior[1] < _SAMPLE_TTL:
                            updated[name] = prior
                        else:
                            future = pool.submit(_probe, registry.root, item, gate, token, revision)
                            live[name] = (key, time.monotonic(), int(time.time()), future)
                    for name, (stamp, start, at, future) in live.items():
                        state, sample = future.result()
                        prior = cache.get(name)
                        if prior and prior[0] == stamp:
                            _drive_interval(sample, prior[4], start - prior[1])
                        updated[name] = (stamp, start, at, state, sample)
                self.cache = cache = updated
            with self.lock:
                busy = {x.active_device() for x in self.workers.values()}
            result = []
            for item, stamp in rows:
                name = item["id"] if item else "local"
                row = dict(
                    id=name,
                    label=item["label"] if item else "This laptop",
                    kind="pc" if item else "host",
                    busy=name in busy,
                    profiles=item["profiles"] if item else [],
                    expires=item["expires"] if item else None,
                    telemetry=None,
                    state="unavailable",
                    observed_at=None,
                )
                prior = cache.get(name)
                monitor = self._monitor(item)
                measurement = self._measurement(item, stamp, monitor)
                if monitor:
                    row["monitor_expires"] = monitor[1]
                if item and item["expires"] <= time.time():
                    row["state"] = "expired"
                    if monitor:
                        # Keep the Compute grant expired even when live readings are available.
                        row.update(
                            monitor_only=True,
                            profiles=[],
                            monitor_state="unavailable" if item["enabled"] else "disabled",
                        )
                        if (
                            prior
                            and measurement
                            and measurement[3] == monitor[0]
                            and prior[0] == measurement[0]
                            and not measurement[1].is_set()
                            and time.monotonic() - prior[1] < 20
                        ):
                            row.update(
                                monitor_state=prior[3],
                                telemetry=prior[4],
                                observed_at=prior[2] if prior[4] else None,
                            )
                elif (
                    prior
                    and measurement
                    and prior[0] == measurement[0]
                    and not measurement[1].is_set()
                    and time.monotonic() - prior[1] < 20
                    and (not item or registry._current(item, stamp))
                ):
                    row.update(
                        state=prior[3],
                        telemetry=prior[4],
                        observed_at=prior[2] if prior[4] else None,
                    )
                if item and not item["enabled"] and row["state"] != "expired":
                    # A readable AI device remains ineligible for every Compute job.
                    row["state"] = "disabled"
                result.append(row)
            return result
        finally:
            if refresh:
                self.probe_lock.release()

    def snapshot(self, *, refresh=True):
        devices = self._devices(refresh)
        with self.lock:
            jobs = [j.status() for j in self.workers.values()]
            active = {
                j["device"]
                for j in jobs
                if j["state"] in ("queued", "running", "scheduled", "stopping", "cooldown")
            }
            active.add(self.pool.active_device())
            if self.spare.busy():
                active.add("local")
            for device in devices:
                device["busy"] = device["id"] in active
            trial = self.trials.snapshot(devices)
            stopped = self._stopped()
            pool = self.pool.snapshot(devices)
            rates = self.records.rates(self.trials._history())
            compute_dedicated.annotate(self.home, devices, trial, pool, rates)
            compute_roles.annotate(self, devices)
            host = next((d["telemetry"] for d in devices if d["kind"] == "host"), None) or {}
            return dict(
                pool=pool,
                spare=self.spare.snapshot(host.get("gpus")),
                trial=trial,
                devices=devices,
                stopped=stopped,
                **({"remote_paused": True} if self.team and self.team.remote_paused else {}),
                gpu_prep=compute_gpu.snapshot(self.registry, devices, stopped),
                benchmark=self.trials.benchmark(),
                jobs=jobs,
                events=self.records.events(),
                log_error=self.records.problem,
                market=self.market.snapshot(),
                rates=rates,
                **({"research": _research(self)} if web_search.research_enabled() else {}),
                **(
                    {"build_check": {"blocked": self.build_checks.blocked()}}
                    if build_remote.enabled()
                    else {}
                ),
            )


def _research(monitor):
    return {
        "mode": web_search.research_mode(),
        "blocked": monitor._stopped() or bool(monitor.team and monitor.team.remote_paused),
    }


def _research_control(monitor, action):
    from . import research_node

    if not web_search.research_enabled() or action not in ("auto", "all", "local", "check"):
        raise ValueError("Choose a research setting.")
    state = _research(monitor)
    if action != "local" and state["blocked"]:
        raise PermissionError("Resume access before using the research PC.")
    if action == "check":
        if state["mode"] == "local":
            raise ValueError("Choose a remote research mode first.")
        return {**state, "online": research_node.health()}
    root = Path.home() / ".config/jarvis/research"
    try:
        parent = root.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077
        ):
            raise ValueError("Check research directory permissions.")
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write(action.encode("ascii"))
        try:
            os.replace(tmp.name, root / "mode")
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    except OSError:
        raise ValueError("Could not change the research preference.") from None
    return _research(monitor)


def route(handler, method, path):
    if path not in (
        "/api/compute",
        "/api/compute/market",
        "/api/compute/pool",
        "/api/compute/role",
        "/api/compute/research",
        "/api/compute/build-check",
    ):
        return False
    if "?" in handler.path:
        raise ValueError("Compute does not take URL parameters")
    monitor = handler.server.app.compute
    if path == "/api/compute/build-check":
        if method != "POST" or getattr(handler, "agent_client", False):
            raise PermissionError("Only the local operator can check projects.")
        handler._json(monitor.build_checks.handle(handler._body(maximum=16384)))
        return True
    if path == "/api/compute/research":
        if method != "POST" or getattr(handler, "agent_client", False):
            raise PermissionError("Only the local operator can manage public research.")
        body = handler._body(maximum=64)
        handler._keys(body, {"action"}, {"action"})
        handler._json(_research_control(monitor, body["action"]))
        return True
    if path == "/api/compute/role":
        if method == "GET" and not getattr(handler, "agent_client", False):
            handler._json(
                dict(
                    devices=monitor.snapshot(refresh=False)["devices"],
                    remote_paused=bool(monitor.team and monitor.team.remote_paused),
                )
            )
            return True
        if method != "POST" or getattr(handler, "agent_client", False):
            raise PermissionError("Only the local operator can switch this PC.")
        body = handler._body(maximum=320)
        fields = {"device", "role", "revision", "confirmed"}
        handler._keys(body, fields, fields)
        compute_roles.switch(monitor, **body)
        handler._json(monitor.snapshot(refresh=False))
        return True
    if path == "/api/compute/pool":
        if method != "POST":
            raise ValueError("Use Compute to review a session first.")
        body = handler._body(maximum=320)
        fields = {"action"}
        if body.get("action") == "review":
            fields.update(("device", "coin", "address", "threads", "minutes"))
            if "gpu" in body:
                if body["gpu"] is not True:
                    raise ValueError("Only include gpu when requesting a combined trial.")
                fields.add("gpu")
        elif body.get("action") == "host-review":
            fields.update(("address", "threads"))
        elif body.get("action") in ("start", "host-start"):
            fields.update(("ticket", "confirmed"))
        elif body.get("action") != "stop":
            raise ValueError("Unknown pool action.")
        if set(body) != fields:
            raise ValueError("Unexpected or missing pool fields.")
        handler._json(monitor.pool_control(**body))
        return True
    if path == "/api/compute/market":
        body = handler._body(maximum=64) if method == "POST" else None
        if body == {"action": "pool-rates"}:
            handler._json(monitor.market.pool_rates())
        elif body == {"action": "refresh"}:
            handler._json(monitor.market.refresh())
        else:
            raise ValueError("Choose Refresh rates")
        return True
    if method == "POST":
        body = handler._body(maximum=256)
        action = body.get("action")
        fields = {"action"}
        if action in ("queue", "schedule"):
            fields.update(("profile", "threads", "device"))
            if action == "schedule":
                fields.update(("runs", "start_at", "end_at", "cooldown"))
        elif action == "host-test":
            fields.add("threads")
        elif action == "cancel-trial" and "device" in body:
            if not compute_nodes.valid_name(body["device"]):
                raise ValueError("Choose a PC")
            fields.add("device")
        elif action in ("pause", "resume", "pause-monitor", "resume-monitor"):
            fields.add("device")
        handler._keys(body, fields, fields)
        monitor.change(**body)
    handler._json(monitor.snapshot(refresh=method == "GET"))
    return True
