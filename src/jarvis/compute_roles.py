"""Authenticated handoff of one enrolled desktop between Compute and its AI agent."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Event
from types import SimpleNamespace

from . import agent_inventory, agent_nodes, compute_dedicated
from . import compute_nodes as nodes
from .streaming import Cancelled

HEX = re.compile("[a-f0-9]{64}")
STALE = "The PC or its permissions changed. Refresh Compute before switching."
PENDING = "The PC has not confirmed the change. Both roles are paused. Retry the switch."
ERRORS = {
    "busy": "The PC is busy. Finish its work, then retry the switch.",
    "service": "The PC could not change its AI service. Check the service and retry.",
    "expired": "The switch permission expired. Renew both registrations before switching.",
    "permission": "The PC refused its role permission. Check the worker setup.",
    "stale": "The PC rejected an old request. Check both clocks and try again.",
}
INVALID = (ValueError, OSError, TypeError, KeyError, RecursionError, OverflowError)


def _digest(parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _private_doc(path):
    before = nodes.private(path)
    doc = json.loads(path.read_bytes())
    if type(doc) is not dict or before != nodes.private(path):
        raise ValueError(STALE)
    return doc, before


@dataclass(frozen=True)
class Pair:
    pc: dict
    agent: dict
    token: str
    binding: str
    mode: str
    revision: str
    agent_revision: str

    @property
    def expires(self):
        return min(self.agent["expires"], self.pc["expires"])


def _pair(root, name):
    """No network access. The grant belongs to one account and both original keys."""
    if not nodes.valid_name(name):
        raise ValueError(STALE)
    folder = root / "roles"
    nodes.private(folder, True)
    grant, grant_stamp = _private_doc(folder / (name + ".json"))
    pc, stamp, base = nodes._load(root, name)
    if (
        set(grant)
        != {"agent", "agent_key", "agent_expires", "binding", "expires", "profile", "token"}
        or not agent_nodes.valid_name(grant["agent"])
        or type(grant["token"]) is not str
        or not HEX.fullmatch(grant["token"])
        or grant["token"] == base
        or type(grant["agent_expires"]) is not int
        or type(grant["expires"]) is not int
        or grant["expires"] != min(grant["agent_expires"], pc["expires"])
        or grant["expires"] <= time.time()
        or compute_dedicated.target(root, name) != pc["target"]
        or grant["binding"] != compute_dedicated.binding(pc, stamp, base)
    ):
        raise ValueError(STALE)
    # An additional account on the same IP must not gain permission from
    # the paired agent's grant. Reject ambiguous registrations.
    agents = agent_nodes.Registry(SimpleNamespace(home=root.parent))
    matches = [
        (a, rev)
        for a, rev in agents._snapshots()
        if a["target"].split("@")[-1] == pc["target"].split("@")[-1]
    ]
    if len(matches) != 1:
        raise ValueError(STALE)
    agent, agent_stamp = matches[0]
    if (
        grant["agent"] != agent["id"]
        or grant["agent_key"] != list(agent_stamp[1])
        or agent["target"] != pc["target"]
        or grant["agent_expires"] != agent["expires"]
        or grant["profile"] != agent["profile"]
    ):
        raise ValueError(STALE)
    binding = _digest((grant["binding"], grant_stamp, agent_stamp[1]))
    mode, state_stamp = "compute", None
    if nodes.role_held(root, name):
        state, state_stamp = _private_doc(folder / (name + ".state"))
        if (
            set(state) != {"mode", "binding"}
            or state["binding"] != binding
            or state["mode"] not in ("pending", "ai")
        ):
            raise ValueError(STALE)
        mode = state["mode"]
    revision = _digest((binding, stamp, agent_stamp, mode, state_stamp))
    return Pair(
        pc,
        agent,
        grant["token"],
        binding,
        mode,
        revision,
        agent_nodes.revision(agent["id"], agent_stamp),
    )


def telemetry_pair(root, item):
    """Validate an AI hold separately from the capability to schedule work."""
    if item["enabled"] or not nodes.role_held(root, item["id"]):
        return None
    try:
        try:
            (root / "devices" / item["id"] / "paused").lstat()
        except FileNotFoundError:
            pass
        else:
            return None
        pair = _pair(root, item["id"])
        if pair.mode == "ai" and pair.agent["enabled"] and pair.pc == item:
            return pair
    except INVALID:
        pass
    return None


def using_ai(root, name, endpoint):
    try:
        pair = _pair(root, name)
        return pair.mode == "ai" and pair.pc["target"] == endpoint
    except INVALID:
        return False


def annotate_agents(monitor, agents):
    """Link an owner's AI roster to its validated role without probing a PC."""
    peers = {row["id"]: row for row in agents if row.get("kind") == "ssh"}
    if not peers or monitor is None:
        return
    try:
        nodes.private(monitor.home / "roles", True)
    except INVALID:
        return
    for pc, _ in monitor.registry._snapshots():
        try:
            pair = _pair(monitor.home, pc["id"])
        except INVALID:
            continue
        row = peers.get(pair.agent["id"])
        if not row or row.get("revision") != pair.agent_revision:
            continue
        if pair.mode == "ai" and not row.get("dedicated"):
            row.update(compute_id=pc["id"], switch_expires=pair.expires)
        elif row.get("dedicated") and row.get("compute_id") == pc["id"]:
            row["switch_expires"] = pair.expires


def _mark(root, pair, mode):
    """Persist first. A lost SSH reply must not reactivate either scheduler."""
    folder = root / "roles"
    path = folder / (pair.pc["id"] + ".state")
    nodes.private(folder, True)
    if mode == "compute":
        path.unlink()
    else:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            tmp_path = os.path.join(tmp, "role")
            with open(tmp_path, "x") as out:
                os.fchmod(out.fileno(), 0o600)
                json.dump({"mode": mode, "binding": pair.binding}, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp_path, path)
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _interlock(root):
    # Share the setup lock with dedicated mode and the GPU permission installer.
    path = root / "dedicated"
    nodes.private(path, True)
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def annotate(monitor, devices):
    for row in devices:
        if row["kind"] != "pc":
            continue
        name = row["id"]
        held = nodes.role_held(monitor.home, name)
        if not row.get("dedicated") and not held:
            continue
        try:
            pair = _pair(monitor.home, name)
        except INVALID:
            if held:
                row["role_error"] = "Role locked. Renew or repair the paired registrations."
            continue
        mode = pair.mode
        row["dedicated"] = mode != "ai"
        row["switch_role"] = dict(
            agent=pair.agent["id"],
            model=agent_nodes.PROFILES[pair.agent["profile"]],
            mode=mode,
            expires=pair.expires,
            ready=mode == "ai" and pair.agent["enabled"],
            revision=pair.revision,
            busy=monitor.switching == name or row["busy"],
            detail=PENDING if mode == "pending" else "",
        )


def _current(monitor, name, expected):
    pair = _pair(monitor.home, name)
    if (
        pair.revision != expected
        or monitor.closed.is_set()
        or monitor.team.closed
        or name not in {i["id"] for i, _ in monitor.registry._snapshots()}
    ):
        raise ValueError(STALE)
    return pair


def _prepare(monitor, name, revision, role, access):
    team = monitor.team
    with monitor.lock, team.lock, team.registry.lock:
        if role == "ai":
            team.remote_access(access)
        pair = _current(monitor, name, revision)
        job = monitor.workers.get(name)
        if (
            monitor.switching
            or team.running
            or agent_inventory.power_busy(team)
            or agent_inventory.chat_reserved(team, pair.agent["id"])
            or monitor.pool.active_device() == name
            or (job and job.active_device())
        ):
            raise ValueError("Finish the active agent task or stop this PC’s Compute job first.")
        if role == "compute" and pair.mode == "compute":
            raise ValueError("This PC is already in Compute mode.")
        _mark(monitor.home, pair, "pending")
        # Changing the registration revision also invalidates old task previews.
        if pair.agent["enabled"]:
            agent_nodes.save(team.registry.root, dict(pair.agent, enabled=False))
        team.registry.cache.pop(pair.agent["id"], None)
        monitor.cache.pop(name, None)
        pending = _pair(monitor.home, name)
        if pending.mode != "pending" or pending.binding != pair.binding:
            raise ValueError(STALE)
        monitor.switching = name
        return pending


@dataclass(frozen=True)
class _LoadGate:
    """The SSH role command must stop on shutdown or a revoked AI lease."""

    closed: Event
    access: Event

    def is_set(self):
        return self.closed.is_set() or self.access.is_set()


def _change_service(monitor, pair, role, *, access=None):
    nonce = secrets.token_hex(16)
    request = dict(
        type="role_switch",
        role=role,
        token=pair.token,
        nonce=nonce,
        issued=time.time_ns() // 1000000,
    )
    cancel = monitor.closed
    if access is not None:
        monitor.team.remote_access(access)
        cancel = _LoadGate(monitor.closed, access)
    try:
        result, _, _ = nodes.exchange(monitor.home, pair.pc, request, cancel, 35)
    except (*INVALID, Cancelled, subprocess.SubprocessError):
        if access is not None:
            monitor.team.remote_access(access)
        raise ValueError(PENDING) from None
    if result != {"role": role, "nonce": nonce}:
        code = result.get("role_error") if isinstance(result, dict) else None
        raise ValueError(ERRORS.get(code, PENDING) if isinstance(code, str) else PENDING)


def _verify_model(monitor, pair, access):
    # The systemd start acknowledges process creation, not loaded weights.
    # Use the existing restricted AI bridge, which validates model and expiry.
    deadline = time.monotonic() + 45
    name = pair.pc["id"]
    team = monitor.team
    while not monitor.closed.is_set() and time.monotonic() < deadline:
        _current(monitor, name, pair.revision)
        team.remote_access(access)
        result = team.registry._health(dict(pair.agent, enabled=True))
        with team.lock, team.registry.lock:
            team.remote_access(access)
            if result["online"]:
                _current(monitor, name, pair.revision)
                agent_nodes.save(team.registry.root, dict(pair.agent, enabled=True))
                team.registry.cache.pop(pair.agent["id"], None)
                return
        monitor.closed.wait(1)
    raise ValueError(
        "The AI service started but its model is not ready. Retry AI or return to Compute."
    )


def switch(monitor, *, device, role, revision, confirmed):
    if (
        not nodes.valid_name(device)
        or role not in ("ai", "compute")
        or type(revision) is not str
        or not HEX.fullmatch(revision)
        or confirmed is not True
        or monitor.team is None
    ):
        raise ValueError("Confirm the role change for one registered PC.")
    # An explicit unload remains available during a remote-AI pause. Starting
    # or retrying a model must use the very same lease through publication.
    access = monitor.team.remote_access() if role == "ai" else None
    try:
        with _interlock(monitor.home):
            pair = _prepare(monitor, device, revision, role, access)
            try:
                _change_service(monitor, pair, role, access=access)
                with monitor.lock, monitor.team.lock:
                    if role == "ai":
                        monitor.team.remote_access(access)
                    _current(monitor, device, pair.revision)
                    _mark(monitor.home, pair, role)
                    monitor.cache.pop(device, None)
                    if role == "ai":
                        selected = _pair(monitor.home, device)
                if role == "ai":
                    _verify_model(monitor, selected, access)
            finally:
                with monitor.lock:
                    monitor.switching = None
    except BlockingIOError:
        raise ValueError("Another role change is in progress. Refresh Compute.") from None
    except PermissionError:
        if access is not None:
            monitor.team.remote_access(access)
        raise ValueError(STALE) from None
    except (OSError, TypeError, RecursionError, OverflowError, KeyError, json.JSONDecodeError):
        raise ValueError(STALE) from None
