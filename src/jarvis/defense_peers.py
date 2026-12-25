"""On-demand aggregate readings from specifically enrolled private PCs."""

from __future__ import annotations

import subprocess

from . import agent_nodes, defense_posture
from .streaming import Cancelled

_UNAVAILABLE = (
    "PC check unavailable. Check the pairing and connection. Older workers "
    "need the optional Security Center update."
)


def snapshot(team):
    """Use only the local, bounded enrollment list. Never wake a worker."""
    rows = []
    for pc in team.inventory.snapshot()["pcs"]:
        row = {k: pc[k] for k in ("id", "label", "revision", "state", "expires_at")}
        if row["state"] == "enabled":
            if team.remote_paused:
                row["state"] = "remote_paused"
            elif team.closed or team.running:
                row["state"] = "busy"
        rows.append(row)
    return rows


def _current(team, name, revision):
    # Caller holds both scheduler and registry locks. Inventory enforces the
    # same size cap, file ownership, key stamp, expiry and idle requirement.
    item = team.inventory._current(name, revision)
    if not item["enabled"]:
        raise ValueError("This PC is paused. Enable it in Computers first.")
    agent_nodes._require_agent(team.registry.root, item)
    return item


def _validated(response, item):
    if (
        type(response) is not dict
        or type(response.get("version")) is not int
        or response["version"] != 1
    ):
        raise ValueError(_UNAVAILABLE)
    if response == {"version": 1, "protection": "disabled"}:
        raise ValueError("The optional Security Center helper is not installed on this PC.")
    if (
        set(response) != {"version", "profile", "expires", "posture"}
        or response["profile"] != item["profile"]
        or type(response["expires"]) is not int
        or response["expires"] != item["expires"]
    ):
        raise ValueError(_UNAVAILABLE)
    try:
        return defense_posture.validate(response["posture"])
    except (TypeError, ValueError, KeyError):
        raise ValueError(_UNAVAILABLE) from None


def check(team, name, revision):
    """Fetch one fixed read-only measurement on explicit browser selection."""
    if not agent_nodes.valid_name(name) or type(revision) is not str or len(revision) != 64:
        raise ValueError("Choose a registered PC and refresh the device list.")
    if not team.inventory.checking.acquire(blocking=False):
        raise ValueError("A PC check is already in progress.")
    try:
        with team.lock, team.registry.lock:
            access = team.remote_access()
            item = _current(team, name, revision)
        # No scheduler or registry lock is held over the network. A pause
        # permanently revokes this request, even if quickly resumed.
        try:
            result, _, _ = agent_nodes.exchange(
                team.registry.root, item, {"type": "protection"}, access, 9
            )
        except (Cancelled, OSError, ValueError, subprocess.SubprocessError, RecursionError):
            team.remote_access(access)
            raise ValueError(_UNAVAILABLE) from None
        with team.lock, team.registry.lock:
            team.remote_access(access)
            _current(team, name, revision)
            return _validated(result, item)
    finally:
        team.inventory.checking.release()
