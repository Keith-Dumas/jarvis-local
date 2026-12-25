"""Browser-only Security Center. The model receives counts and never chooses an action."""

from __future__ import annotations

import json
import os
import secrets
import stat
import threading
import time
from collections import deque
from pathlib import Path

from . import (
    agents,
    bounty_cases,
    defense_network,
    defense_signals,
    page_quality,
    protection_store,
    security_drills,
)

_BASE = "/api/defense"
_METRICS = ("ssh_failed", "ssh_accepted", "login_sessions", "tcp_current", "cpu_pct", "ram_pct")
_ISSUES = (
    "missing_alt",
    "missing_labels",
    "broken_links",
    "duplicate_ids",
    "missing_title",
    "missing_lang",
    "missing_h1",
    "missing_viewport",
    "missing_description",
    "heading_skips",
    "unclosed_tags",
)
_PROTECTION = {
    "pc": "Explain these host indicators. UFW status covers one firewall tool only.",
    "devices": "Discuss paired PC health and a manual router snapshot. Unrecognized entries can be legitimate or randomized addresses. Do not suggest probing them.",
    "network": "Interpret the local link. Rates are bytes per second. Wi-Fi shows a configured profile. The router checklist is self-reported. A route need not give internet access.",
    "alerts": "Prioritize local protection signals. A failed then accepted sign-in from the same address may be normal. Do not attribute it to a person.",
}
_SCENARIOS = {
    **_PROTECTION,
    "device": "Possible unexpected device activity.",
    "account": "An unexpected account sign-in or password change was noticed.",
    "files": "Files appear to be changing unexpectedly.",
    "control": "Someone may be remotely controlling this PC.",
}
# No generic command runner, shell, editable templates or AI-side dispatch.
_CONTROLS = {"ai.pause": True, "ai.resume": False, "network.off": False, "network.on": True}
_FIELDS = {
    "emergency": {"scenario"},
    "page": {"html"},
    "explain": {"sample"},
    "cancel": {"id"},
    "result": {"id"},
    "prepare": {"action"},
    "confirm": {"action", "ticket", "confirmed"},
}
_ACTIONS = {*_CONTROLS, "emergency", "page", "explain", "cancel", "assessment"}
_OUTCOMES = {
    "requested",
    "confirmed",
    "failed",
    "done",
    "running",
    "busy",
    "missing",
    "cancelled",
    "error",
    "pending",
}
_AI_RULES = (
    "You have no tools. Do not instruct use of commands, external tests, code execution or "
    "destructive changes. No speculative findings. Use plain language, at most 120 words."
)


def _counts(data, keys):
    return {k: v if type(v := data.get(k)) is int and 0 <= v < 2**63 else None for k in keys}


def _prompt(data, scenario):
    if scenario == "page":
        return (
            "Help improve accessibility and page quality. These are counts from one saved "
            "HTML document. Describe two priorities and a manual usability check. The "
            "checks are heuristic, not proof of compliance. " + _AI_RULES + "\n" + json.dumps(data)
        )
    return (
        "Help the operator respond defensively to a possible incident. "
        + _SCENARIOS[scenario]
        + " Start with the most urgent safe action. Explain observations separately from "
        "uncertainty. Suggest up to three practical steps. Do not claim an intrusion or "
        "declare the computer safe. Null means unavailable. SSH authentication events "
        "cover 15 minutes of readable logs. Sessions may include system logins. TCP counts "
        "include local and closing connections. Use a trusted separate device for account "
        "recovery. " + _AI_RULES + "\n" + json.dumps(data)
    )


class Activity:
    """Private, bounded audit of action names and outcomes. Never persist inputs or answers."""

    def __init__(self, home):
        self.root = Path(home).absolute() / "security"
        self.recent = deque(maxlen=12)
        self.lock = threading.Lock()
        self.writable = True

    def record(self, action, outcome):
        if action not in _ACTIONS or outcome not in _OUTCOMES:
            raise ValueError("Invalid audit entry")
        row = dict(time=int(time.time()), action=action, outcome=outcome)
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        with self.lock:
            self.recent.appendleft(row)
            try:
                with bounty_cases._directory(self.root, create=True) as folder:
                    protection_store._lock(folder)
                    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                    fd = os.open("actions.jsonl", flags, 0o600, dir_fd=folder)
                    with os.fdopen(fd, "ab", buffering=0) as stream:
                        info = os.fstat(fd)
                        if (
                            not stat.S_ISREG(info.st_mode)
                            or info.st_nlink != 1
                            or info.st_uid != os.getuid()
                            or stat.S_IMODE(info.st_mode) != 0o600
                        ):
                            raise OSError
                        if info.st_size + len(line) > 256 * 1024:
                            # Never overwrite an unrelated file, link or old backup.
                            raise OSError
                        if stream.write(line) != len(line):
                            raise OSError
                        os.fsync(fd)
                self.writable = True
            except (OSError, ValueError):
                self.writable = False
            return self.writable

    def snapshot(self):
        with self.lock:
            return dict(activity=list(self.recent), audit_available=self.writable)


class Center:
    def __init__(self, app):
        self.app = app
        self.drills = security_drills.Drills(app.team)
        self.log = Activity(app.agent.settings.home)
        self.sample_lock = threading.Lock()
        self.ai_lock = threading.Lock()
        self.control_lock = threading.Lock()
        self.cached = self.ticket = self.page = self.run = None
        self.sampled_at = 0.0
        self.isolated_here = False

    def snapshot(self):
        # Share a short-lived sample between the navigation click, AI and other tabs.
        with self.sample_lock:
            if not self.cached or time.monotonic() - self.sampled_at >= 3:
                before = self.cached["signals"] if self.cached else {}
                signals = _counts(defense_signals.collect(), _METRICS)
                changes = {
                    k: v - before[k]
                    for k, v in signals.items()
                    if v is not None and before.get(k) is not None and v != before[k]
                }
                self.cached = dict(
                    time=int(time.time()),
                    signals=signals,
                    changes=changes,
                    network=defense_network.status(),
                )
                self.sampled_at = time.monotonic()
            sample = self.cached
        team = self.app.team
        with team.lock:
            flags = dict(
                remote_paused=team.remote_paused,
                agent_running=bool(team.running),
                remote_running=bool(team.running and team.running.get("_remote")),
                chat_busy=bool(self.app.active or self.app.loading),
            )
        with self.app.approvals.lock:
            flags["approvals"] = len(self.app.approvals.pending)
        return dict(
            **sample,
            **flags,
            **self.log.snapshot(),
            isolated_here=self.isolated_here,
            installed=bool(agents.qwen4.assets(agents.MODEL)),
        )

    def analyze(self, html):
        data = _counts(page_quality.check(html), _ISSUES)
        sample = secrets.token_hex(16)
        with self.ai_lock:
            self.page = (sample, data, time.monotonic() + 600)
        self.log.record("page", "done")
        return dict(sample=sample, issues=data)

    def start(self, scenario, sample=None):
        team = self.app.team
        if type(scenario) is not str or scenario not in (*_SCENARIOS, "page"):
            raise ValueError("Select an available check.")
        snap = None if scenario == "page" or scenario in _PROTECTION else self.snapshot()
        with self.ai_lock:
            if scenario == "page":
                if not self.page or self.page[0] != sample or self.page[2] < time.monotonic():
                    raise ValueError("Run the page check again.")
                data = self.page[1]
                action = "explain"
            elif scenario in _PROTECTION:
                data = self.app.protection.advice(scenario)
                action = "emergency"
            else:
                data = {
                    **snap["signals"],
                    "remote_ai_paused": snap["remote_paused"],
                    "active_approvals": snap["approvals"],
                    "networking_enabled": snap["network"]["enabled"],
                }
                action = "emergency"
            # Only one JARVIS model lease. Repeated clicks attach to the active check.
            with team.lock:
                active = team.running
                prev = team.jobs.get(False)
                if self.run and active and active["id"] == self.run["id"]:
                    if (scenario, sample) == (self.run["scenario"], self.run["sample"]):
                        return dict(status="running", id=self.run["id"], snapshot=snap)
                busy = bool(active or self.app.active or self.app.loading)
                pending = prev and (
                    prev.get("review_packet")
                    or any(r["status"] == "pending" for r in team.requests.list(prev["id"]))
                )
            with self.app.approvals.lock:
                pending = bool(pending or self.app.approvals.pending)
            key = None
            if not agents.qwen4.assets(agents.MODEL):
                status = "missing"
            elif pending or busy:
                status = "pending" if pending else "busy"
            else:
                try:
                    key = team.start(
                        prompt=_prompt(data, scenario),
                        mode="solo",
                        agents=[],
                        allow_tools=False,
                        deadline_s=180,
                        checked_pcs={},
                    )["id"]
                    self.run = dict(id=key, scenario=scenario, sample=sample, finished=False)
                    status = "running"
                except (ValueError, RuntimeError, OSError):
                    status = (
                        "busy" if self.app.active or self.app.loading or team.running else "error"
                    )
            self.log.record(action, status)
            return dict(status=status, id=key, snapshot=snap)

    def job(self, key, cancel=False):
        with self.ai_lock:
            if not self.run or self.run["id"] != key or type(key) is not str:
                raise ValueError("This assessment is no longer current.")
            current = self.run
        if cancel:
            self.app.team.interrupt(key)
            self.log.record("cancel", "requested")
            return dict(ok=True)
        result = self.app.team.wait(key)
        state = result["status"]
        if state not in {"running", "done", "cancelled"}:
            state = "error"
        with self.ai_lock:
            if current is not self.run:
                raise ValueError("This assessment is no longer current.")
            if state != "running" and not current["finished"]:
                current["finished"] = True
                self.log.record("assessment", state)
        return dict(status=state, answer=result.get("answer", "")[:6000] if state == "done" else "")

    def _check(self, action):
        if type(action) is not str or action not in _CONTROLS:
            raise ValueError("Unknown protection control.")
        value = _CONTROLS[action]
        if action.startswith("ai."):
            if self.app.team.remote_paused == value:
                raise ValueError("The remote AI setting changed. Refresh Security.")
        else:
            network = defense_network.status()
            if not network["permitted"] or network["enabled"] is not (not value):
                raise ValueError(
                    "Network control unavailable or changed. Check the system settings."
                )
            if value and not self.isolated_here:
                raise ValueError("Use your computer’s network settings to reconnect.")
        return value

    def prepare(self, action):
        with self.control_lock:
            self._check(action)
            key = secrets.token_hex(24)
            self.ticket = (key, action, time.monotonic() + 45)
            return dict(ticket=key, action=action)

    def confirm(self, action, ticket, confirmed):
        with self.control_lock:
            prior, self.ticket = self.ticket, None
            if (
                confirmed is not True
                or not prior
                or type(ticket) is not str
                or not ticket.isascii()
                or not secrets.compare_digest(ticket, prior[0])
                or prior[1] != action
                or prior[2] <= time.monotonic()
            ):
                raise ValueError("Confirmation changed or expired. Choose the control again.")
            value = self._check(action)
            if not self.log.record(action, "confirmed"):
                raise ValueError("Cannot write the private audit log. Check the security folder.")
            try:
                if action.startswith("ai."):
                    change = self.app.team.pause_remote(value)
                else:
                    try:
                        network = defense_network.set_enabled(value)
                        self.isolated_here = not value
                        change = dict(network=network)
                    finally:
                        with self.sample_lock:
                            self.sampled_at = 0.0
            except (ValueError, RuntimeError, OSError):
                self.log.record(action, "failed")
                raise ValueError("Change not verified. Check the controls on this PC.") from None
            self.log.record(action, "done")
            return change


def route(handler, method, path):
    if path != _BASE and not path.startswith(_BASE + "/"):
        return False
    if handler.agent_client or "?" in handler.path:
        raise PermissionError("Use the local Security screen.")
    if security_drills.route(handler, method, path):
        return True
    app = handler.server.app
    center = app.defense
    if method == "GET" and path == _BASE:
        handler._json(center.snapshot())
    elif method == "GET" and path == _BASE + "/archive":
        store = bounty_cases.Cases(app.agent.settings.home)
        items = store.list() if store.root.is_dir() else []
        handler._json(
            {"reports": [{k: row[k] for k in ("title", "updated", "status")} for row in items]}
        )
    elif method == "POST" and path[len(_BASE) + 1 :] in _FIELDS:
        op = path[len(_BASE) + 1 :]
        data = handler._body(maximum=3200000 if op == "page" else 512)
        handler._keys(data, _FIELDS[op], _FIELDS[op])
        if op == "emergency":
            if data["scenario"] == "page":
                raise ValueError("Choose a device check.")
            result = center.start(data["scenario"])
        elif op == "explain":
            result = center.start("page", data["sample"])
        elif op == "page":
            result = center.analyze(data["html"])
        elif op == "prepare":
            result = center.prepare(**data)
        elif op == "confirm":
            result = center.confirm(**data)
        else:
            result = center.job(data["id"], cancel=op == "cancel")
        handler._json(result)
    else:
        raise ValueError("Unknown Security operation.")
    return True
