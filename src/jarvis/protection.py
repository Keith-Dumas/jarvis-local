"""Read-only local monitoring, explicitly requested PC checks and private inventory."""

from __future__ import annotations

import copy
import secrets
import threading
import time
from collections import Counter, deque

from . import (
    defense_evidence,
    defense_link,
    defense_peers,
    defense_posture,
)
from . import (
    protection_store as store,
)

_BASE = "/api/defense/"
_INTERVAL = 60
_STALE = 90
_CACHE = 8
_SOURCES = ("host", "network", "ssh")
_LOGINS = ("ssh_follow", "ssh_join")
_ROUTES = {
    "protection": None,
    "alerts": None,
    "devices": None,
    "watch": {"enabled"},
    "seen": {"through"},
    "checklist": {"item", "checked"},
    "preview": {"csv"},
    "save": {"ticket", "confirmed"},
    "recognize": {"key", "revision", "known"},
    "peer": {"name", "revision"},
}


def _stamp():
    return time.monotonic(), time.time()


def _recent(stamp, seconds):
    # Monotonic time can exclude suspend on Linux. Check both clocks so sleep
    # or a clock adjustment cannot silently extend a reading or consent window.
    return (
        stamp is not None
        and 0 <= time.monotonic() - stamp[0] < seconds
        and 0 <= time.time() - stamp[1] < seconds
    )


def concerns(posture):
    rules = (
        ("ufw_off", posture.get("ufw_active") is False),
        ("apparmor_off", posture.get("apparmor_enabled") is False),
        ("restart", posture.get("reboot_required") is True),
        ("old_cache", (posture.get("apt_lists_age_days") or 0) > 7),
        ("disk", (posture.get("root_used_pct") or 0) >= 90),
        ("units", (posture.get("failed_units") or 0) > 0),
    )
    return [k for k, found in rules if found]


def summarize(rows):
    """Group events from one observable origin, without inferring a person."""
    if rows is None:
        return None
    grouped = {}
    for row in rows:
        tag = row["source"]
        group = grouped.setdefault(
            tag,
            dict(
                source=tag,
                scope=row.get("scope"),
                failed=0,
                accepted=0,
                first=row["time"],
                last=row["time"],
                followed=False,
            ),
        )
        group["last"] = row["time"]
        if tag and row["outcome"] == "accepted" and group["failed"]:
            group["followed"] = True
        group[row["outcome"]] += 1
    groups = sorted(
        grouped.values(), key=lambda g: (g["followed"], g["accepted"], g["last"]), reverse=True
    )
    return dict(
        groups=groups,
        rows=rows,
        failed=sum(r["failed"] for r in groups),
        accepted=sum(r["accepted"] for r in groups),
        followed=sum(r["followed"] for r in groups),
    )


def _login_changes(current, before, through=-1):
    """Report new sign-ins once, even when older failures fall out of the window."""
    failed = set()
    additions = set()
    counts = Counter()
    for row in current["rows"]:
        tag = row["source"]
        if row["outcome"] == "failed":
            if tag:
                failed.add(tag)
            continue
        k = (row["time"], tag)
        counts[k] += 1
        if row["time"] > through and counts[k] > before.get(k, 0):
            additions.add("ssh_follow" if tag in failed else "ssh_join")
    return counts, sorted(additions)


def evaluate(signals, link, posture, previous):
    active = concerns(posture)
    if signals is None:
        if previous is not None:
            active.append("ssh_blind")
    else:
        if signals["failed"] >= 5:
            active.append("ssh_burst")
        if signals["followed"]:
            active.append("ssh_follow")
        if signals["accepted"] and (
            not signals["followed"]
            or any(g["accepted"] and not g["followed"] for g in signals["groups"])
        ):
            active.append("ssh_join")
    if link.get("wifi_security") in ("open-or-wep", "wep"):
        active.append("weak_wifi")
    if link.get("link_changed"):
        active.append("link_change")
    if (link.get("errors") or 0) > 0:
        active.append("link_errors")
    if (link.get("drops") or 0) >= 25:
        active.append("link_drops")
    return active


class Protection:
    def __init__(self, app):
        self.app = app
        self.store = store.Store(app.agent.settings.home)
        self.lock = threading.RLock()
        self.collecting = threading.Lock()
        self.condition = threading.Condition(self.lock)
        self.thread = None
        self.closed = False
        self.link = defense_link.Link()
        self.key = secrets.token_bytes(32)
        self.last = None
        self.at = None
        self.preview = None
        self.peers = {}
        self.rejections = deque(maxlen=5)
        self.fault = False
        self.epoch = 0
        self.started = _stamp()
        self.logins = None

    def start(self):
        with self.lock:
            if not self.store.data["watch"] or self.closed or self.store.error:
                return
            if self.thread is None:
                self.thread = threading.Thread(
                    target=self._run, daemon=True, name="jarvis-local-protection"
                )
                self.thread.start()
            self.condition.notify_all()

    def stop(self):
        with self.lock:
            self.closed = True
            self.condition.notify_all()
        if self.thread:
            self.thread.join(timeout=5)

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(
                    lambda: self.closed or (self.store.data["watch"] and not self.store.error)
                )
                if self.closed:
                    return
                epoch = self.epoch
                started = time.monotonic()
            try:
                self.sample(background=True)
            except Exception:
                # A failed check must never take down chat, hide stale readings or leak logs.
                with self.lock:
                    self._failed(epoch)
            with self.condition:
                self.condition.wait_for(
                    lambda: self.closed or self.epoch != epoch or self.store.error,
                    timeout=max(1, _INTERVAL - (time.monotonic() - started)),
                )

    def _failed(self, epoch):
        # Keep the last good observations for the operator, but exclude them from advice.
        if self.closed or epoch != self.epoch:
            return
        self.at = _stamp()
        self.fault = True
        state = self.store.data
        if self.store.error or not state["watch"] or "sample_error" in state["raised"]:
            return
        new = dict(state, raised=[*state["raised"], "sample_error"])
        store.add_event(new, "sample_error")
        try:
            self.store.commit(new)
        except ValueError:
            # The store latches its own error and blocks further writes.
            pass

    def _summary(self):
        state = self.store.data
        watch = state["watch"] and not self.store.error and not self.closed
        stale = watch and not _recent(self.at or self.started, _STALE)
        fault = self.closed or self.fault or stale
        return dict(
            watch=watch,
            storage_error=self.store.error,
            fault=fault,
            unavailable=list(_SOURCES) if fault or not self.last else self.last["unavailable"],
            seq=state["seq"],
            unread=sum(e["id"] > state["seen"] for e in state["events"]),
            last=self.last["time"] if self.last else None,
        )

    def rejected(self):
        # Never retain a key, origin, address, request body or URL. No writes
        # or collection on the rejection path, even under a sustained burst.
        with self.lock:
            if self.store.data["watch"] and not self.store.error and not self.closed:
                self.rejections.append(_stamp())

    def summary(self):
        with self.lock:
            return self._summary()

    def _record_logins(self, state, stamp, ssh):
        # Bridge short outages in memory without persisting event identities.
        if self.logins is not None and not _recent(self.logins[0], 900):
            self.logins = (stamp, {})
        if ssh is None:
            return
        through = -1
        if self.logins is None and any(code in self.store.data["raised"] for code in _LOGINS):
            # Across a restart, session tags rotate. A sign-in recorded strictly
            # after the previous alert is new even when its category is unchanged.
            through = next((e["time"] for e in state["events"] if e["code"] in _LOGINS), -1)
            if through > stamp[1]:
                through = -1  # wall clock rollback
        counts, additions = _login_changes(ssh, self.logins[1] if self.logins else {}, through)
        self.logins = stamp, counts
        for code in additions:
            store.add_event(state, code)

    def sample(self, background=False):
        with self.collecting:
            with self.lock:
                if self.closed or (
                    background and (not self.store.data["watch"] or self.store.error)
                ):
                    return
                if _recent(self.at, _CACHE):
                    return
                epoch = self.epoch
                link_sampler = self.link
            try:
                host = defense_posture.validate(defense_posture.collect())
                link = link_sampler.sample()
                ssh = summarize(defense_evidence.collect(self.key))
                unavailable = []
                if all(v is None for v in host.values()):
                    unavailable.append("host")
                if link.get("default_route") is None:
                    unavailable.append("network")
                if ssh is None:
                    unavailable.append("ssh")
                if len(unavailable) == len(_SOURCES):
                    raise ValueError("No current protection readings.")
            except Exception:
                with self.lock:
                    self._failed(epoch)
                return
            stamp = _stamp()
            with self.lock:
                if self.closed or self.epoch != epoch or (background and self.store.error):
                    return
                previous = self.last and self.last["ssh"]
                active = evaluate(ssh, link, host, previous)
                if len(self.rejections) == self.rejections.maxlen and _recent(
                    self.rejections[0], 900
                ):
                    active.append("jarvis_denied")
                if (
                    ssh is None
                    and self.last
                    and "ssh_blind" in self.last["active"]
                    and "ssh_blind" not in active
                ):
                    active.append("ssh_blind")
                self.last = dict(
                    time=int(stamp[1]),
                    host=host,
                    link=link,
                    ssh=ssh,
                    active=active,
                    unavailable=unavailable,
                )
                self.at = stamp
                self.fault = False
                state = self.store.data
                if not state["watch"] or self.store.error:
                    return
                # Only replace alerts and raised categories. Leave the potentially large
                # router inventory untouched, especially on unchanged one-minute ticks.
                new = dict(state, raised=active)
                for code in active:
                    if code not in _LOGINS and code not in state["raised"]:
                        store.add_event(new, code)
                self._record_logins(new, stamp, ssh)
                if new != state:
                    try:
                        self.store.commit(new)
                    except ValueError:
                        self.fault = True

    def status(self):
        self.sample()
        with self.lock:
            state = self.store.data
            summary = self._summary()
            reading = self.last or dict(time=None, host={}, link={}, ssh=None, active=[])
            return dict(
                reading,
                **summary,
                active=["sample_error"] if summary["fault"] else reading["active"],
                events=state["events"],
                checklist=state["checklist"],
                seen=state["seen"],
                imported=state["imported"],
                unknown=sum(d["listed"] and not d["known"] for d in state["devices"]),
            )

    def inventory(self):
        rows = defense_peers.snapshot(self.app.team)
        with self.lock:
            if self.store.error:
                raise ValueError(
                    "Private protection storage is unavailable. Check the security folder."
                )
            s = self.store.data
            return dict(
                peers=rows, devices=s["devices"], imported=s["imported"], revision=s["revision"]
            )

    def manual(self, op, data):
        with self.lock:
            state = copy.deepcopy(self.store.data)
            if op == "watch":
                if type(data["enabled"]) is not bool:
                    raise ValueError("Choose a monitoring setting.")
                state["watch"] = data["enabled"]
                if state["watch"] != self.store.data["watch"]:
                    state["raised"] = []
            elif op == "seen":
                through = data["through"]
                if type(through) is not int or not 0 <= through <= state["seq"]:
                    raise ValueError("Refresh alerts first.")
                state["seen"] = max(through, state["seen"])
            elif op == "checklist":
                key = data["item"]
                if key not in store.STEPS or type(data["checked"]) is not bool:
                    raise ValueError("Select an existing router check.")
                if data["checked"]:
                    state["checklist"][key] = int(time.time())
                else:
                    state["checklist"].pop(key, None)
            elif op == "recognize":
                store.recognize(state, **data)
            elif op == "save":
                approved, self.preview = self.preview, None
                if (
                    not approved
                    or data["confirmed"] is not True
                    or type(data["ticket"]) is not str
                    or not data["ticket"].isascii()
                    or not secrets.compare_digest(data["ticket"], approved[0])
                    or not _recent(approved[1], 180)
                ):
                    raise ValueError("Preview the device list again before saving.")
                result = approved[2]
                store.revise(state, result["revision"])
                state["devices"] = result["devices"]
                state["imported"] = int(time.time())
                if result["added"]:
                    store.add_event(state, "new_devices")
            else:
                raise ValueError("Unsupported protection action.")
            was_watching = self.store.data["watch"]
            self.store.commit(state)
            if op == "watch":
                if state["watch"] != was_watching:
                    self.epoch += 1
                    self.started = _stamp()
                    self.rejections.clear()
                    self.link = defense_link.Link()
                    self.last = None
                    self.at = None
                    self.logins = None
                self.start()
                self.condition.notify_all()
            return self._summary()

    def prepare(self, raw):
        with self.lock:
            if self.store.error:
                raise ValueError("Protection storage unavailable.")
            self.preview = None
            result = store.preview(self.store.data, raw)
            ticket = secrets.token_hex(24)
            self.preview = (ticket, _stamp(), result)
            return dict(**result, ticket=ticket)

    def peer(self, name, revision):
        with self.lock:
            prior = self.peers.get(name) if type(name) is str else None
        try:
            data = defense_peers.check(self.app.team, name, revision)
        except (OSError, ValueError):
            # A failed refresh must not leave a reassuring stale check in the model's
            # evidence. Never remove a different registration or a newer success.
            if prior and prior[0] == revision:
                with self.lock:
                    if self.peers.get(name) is prior:
                        self.peers.pop(name)
            raise
        stamp = _stamp()
        with self.lock:
            old = self.peers.get(name)
            if len(self.peers) >= 12 and old is None:
                self.peers.pop(next(iter(self.peers)))
            self.peers[name] = (revision, stamp, data)
            risk = concerns(data)
            if (
                risk
                and (not old or old[0] != revision or concerns(old[2]) != risk)
                and not self.store.error
            ):
                state = copy.deepcopy(self.store.data)
                store.add_event(state, "peer_attention")
                self.store.commit(state)
        return dict(posture=data, time=int(stamp[1]))

    def tool_read(self, name):
        """No control operations, peer requests, session tags, labels or raw journal rows."""
        if name not in ("security_host", "security_network", "security_alerts", "security_devices"):
            raise ValueError("Unknown security report")
        with self.lock:
            if self.closed:
                raise ValueError("Security Center is unavailable.")
            if name == "security_devices" and self.store.error:
                raise ValueError("The local device inventory is unavailable.")
        if name == "security_devices":
            data = self.advice("devices")
            checks = data.pop("recent_PC_checks")
            return dict(
                **data,
                recent_PC_checks=len(checks),
                checked_PCs_with_flags=sum(bool(concerns(row)) for row in checks),
                checked_PCs_with_unknowns=sum(None in row.values() for row in checks),
            )
        report = self.status()
        if report["fault"] or not report["time"]:
            raise ValueError("Fresh protection readings are unavailable.")
        base = dict(sample_unix_s=report["time"])
        if name == "security_host":
            return dict(**base, **defense_posture.validate(report["host"]))
        if name == "security_network":
            return dict(
                **base,
                **report["link"],
                operator_router_checks=None
                if report["storage_error"]
                else len(report["checklist"]),
            )
        ssh = report["ssh"]
        return dict(
            **base,
            monitoring=report["watch"],
            storage_available=not report["storage_error"],
            unread_alerts=None if report["storage_error"] else report["unread"],
            active_checks=list(report["active"]),
            unavailable=report["unavailable"],
            ssh_last_15_min=None
            if ssh is None
            else {
                "accepted": ssh["accepted"],
                "failed": ssh["failed"],
                "sources_with_failure_then_success": ssh["followed"],
            },
        )

    def advice(self, area):
        if area == "devices":
            rosters = defense_peers.snapshot(self.app.team)
            with self.lock:
                if self.store.error:
                    raise ValueError("The local device inventory is unavailable.")
                devices = self.store.data["devices"]
                checks = []
                for row in rosters:
                    if row["state"] != "enabled":
                        continue
                    prior = self.peers.get(row["id"])
                    if prior and prior[0] == row["revision"] and _recent(prior[1], 300):
                        checks.append(prior[2])
                return dict(
                    paired_PCs=len(rosters),
                    recent_PC_checks=checks,
                    router_snapshot_saved=bool(self.store.data["imported"]),
                    listed_devices=sum(d["listed"] for d in devices),
                    unrecognized=sum(d["listed"] and not d["known"] for d in devices),
                )
        report = self.status()
        if report["fault"] or not report["time"]:
            raise ValueError("Fresh protection readings are unavailable.")
        ssh = report["ssh"]
        activity = {
            k: ssh[k] if ssh is not None else None for k in ("accepted", "failed", "followed")
        }
        if area == "network":
            return {
                **report["link"],
                "operator_router_checks": None
                if report["storage_error"]
                else len(report["checklist"]),
            }
        data = dict(host=report["host"], ssh_last_15_min=activity)
        if area == "alerts":
            data.update(
                active_checks=report["active"],
                unavailable=report["unavailable"],
                unrecognized_entries=None if report["storage_error"] else report["unknown"],
            )
        return data


def route(handler, method, path):
    if not path.startswith(_BASE) or path[len(_BASE) :] not in _ROUTES:
        return False
    if handler.agent_client or "?" in handler.path:
        raise PermissionError("Use the local Security screen.")
    op = path[len(_BASE) :]
    expected = _ROUTES[op]
    guard = handler.server.app.protection
    if method == "GET" and expected is None:
        if op == "devices":
            result = guard.inventory()
        elif op == "alerts":
            result = guard.summary()
        else:
            result = guard.status()
    elif method == "POST" and expected is not None:
        data = handler._body(maximum=1600000 if op == "preview" else 1024)
        handler._keys(data, expected, expected)
        if op == "preview":
            result = guard.prepare(data["csv"])
        elif op == "peer":
            result = guard.peer(**data)
        else:
            result = guard.manual(op, data)
            if op in ("save", "recognize"):
                result = guard.inventory()
    else:
        raise ValueError("Unsupported protection operation.")
    handler._json(result)
    return True
