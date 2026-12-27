"""Add one independently hosted text model through a locally confirmed, pinned SSH kit."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

from . import agent_inventory, agent_nodes, compute_nodes, quick_pc

PROFILES = {
    key: agent_nodes.PROFILES[key]
    for key in (
        "cpu",
        "nine",
        "tiny2",
        "tiny4",
        "qwen4-35-iq3",
        "qwen4-35-iq4-cpu",
        "horizon",
        "horizon-heretic",
        "horizon7-heretic",
        "gemma12-heretic",
        "cascade30-heretic",
    )
}
_ASSETS = {
    "quick_ai.py": "quick_ai.py",
    "_identity.py": "quick_pc.py",
    "QUICK_AI.md": "QUICK_AI.md",
    **{
        name: "agents/" + name
        for name in (
            "worker.py",
            "prepare.py",
            "preflight.py",
            "jarvis-agent.service",
            "check_key.py",
        )
    },
}
_BUSY = threading.Lock()


def _available(monitor, name, target=None):
    team = monitor.team
    if not agent_nodes.valid_name(name) or not compute_nodes.valid_name(name):
        raise ValueError("Choose a distinct lowercase AI helper name.")
    if team.closed or monitor.closed.is_set():
        raise ValueError("JARVIS is closing.")
    known, issues = agent_inventory._discover(team.registry)
    if issues:
        raise ValueError("Check the existing AI registrations before adding a PC.")
    if name in known or len(known) >= agent_nodes.MAX_WORKERS:
        raise ValueError("This AI name is taken or your list of AI helpers is full.")
    if target is not None:
        if monitor.switching or team.running or agent_inventory.chat_reserved(team, name):
            raise ValueError("Finish the current team task or role change first.")
        if any(i["target"].split("@")[1] == target.split("@")[1] for i, _ in known.values()):
            raise ValueError("This host already has an AI registration.")
        agent_nodes._require_agent(team.registry.root, {"target": target})
        if any(i["target"] == target for i, _ in monitor.registry._snapshots()):
            raise ValueError("Use a separate account for AI and Compute.")


def _assets(monitor, name, profile):
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError("Choose a supported AI model profile.")
    team = monitor.team
    with team.lock, team.registry.lock:
        _available(monitor, name)
    return {dest: quick_pc.asset(source) for dest, source in _ASSETS.items()}


def repack(monitor, invite):
    files = _assets(monitor, invite["name"], invite["profile"])
    return dict(quick_pc.archive(invite, files), profile=invite["profile"])


def prepare(monitor, *, name, profile, label="", days=7, confirmed):
    """Create an offline helper kit. No private key or SSH target enters the ZIP."""
    if confirmed is not True:
        raise ValueError("Confirm the AI helper setup.")
    files = _assets(monitor, name, profile)
    invite = quick_pc.mint(
        monitor.team.registry.root.parent, "ai", name, label, days, confirmed, profile=profile
    )
    return dict(quick_pc.archive(invite, files), profile=profile)


def _check(monitor, receipt):
    """Called with local registration locks. A preview cannot launch a connection."""
    view, data, pending = quick_pc.pairing(monitor.team.registry.root.parent, "ai", receipt)
    profile = quick_pc._invite(pending, "ai")["profile"]
    if profile not in PROFILES:
        raise ValueError("Choose a supported AI profile.")
    _available(monitor, view["name"], view["target"])
    view["profile"] = profile
    return view, data["host_key"], pending


def preview(monitor, *, receipt):
    team = monitor.team
    with quick_pc._LOCK, monitor.lock, team.lock, team.registry.lock:
        return _check(monitor, receipt)[0]


def _publish(root, stage, name):
    """Install the exact probed key and registration, making the JSON visible last."""
    root.mkdir(mode=0o700, exist_ok=True)
    agent_nodes.private(root, folder=True)
    key = root / (name + ".key")
    record = root / (name + ".json")
    before = (stage / key.name).lstat()
    os.link(stage / key.name, key)
    try:
        (stage / key.name).unlink()
        os.link(stage / record.name, record)
    except BaseException:
        if os.path.samestat(before, key.lstat()):
            key.unlink()
        raise
    (stage / record.name).unlink()


def accept(monitor, *, receipt, revision, confirmed):
    """Verify just the approved worker, then enable a new, expiring AI registration."""
    if confirmed is not True or not isinstance(revision, str):
        raise ValueError("Compare the helper fingerprint and confirm pairing first.")
    if not _BUSY.acquire(blocking=False):
        raise ValueError("An AI helper check is already in progress.")
    team = monitor.team
    root = team.registry.root
    try:
        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            stage = Path(tmp)
            with quick_pc._LOCK, monitor.lock, team.lock, team.registry.lock:
                gate = team.remote_access()
                view, host_key, pending = _check(monitor, receipt)
                if view["revision"] != revision:
                    raise ValueError("Pairing changed. Check the fingerprint again.")
                name = view["name"]
                key = quick_pc._private_file(pending / "key")
                item = dict(
                    id=name,
                    label=view["label"],
                    target=view["target"],
                    host_key=host_key,
                    quick_key=hashlib.sha256(key).hexdigest(),
                    expires=view["expires"],
                    profile=view["profile"],
                    enabled=True,
                )
                quick_pc._save(stage / (name + ".key"), key)
                quick_pc._save(stage / (name + ".json"), json.dumps(item).encode())
                item, stamp = agent_nodes.load(stage, name, with_stamp=True)
            # A staging registry keeps the normal membership, pin, host route,
            # expiry and dedicated-mode checks without scheduling unverified PCs.
            trial = agent_nodes.Registry(SimpleNamespace(home=root.parent))
            trial.root = stage
            team.remote_access(gate)
            health = trial._health(item)
            if not health["online"]:
                raise ValueError(
                    "The AI helper did not confirm its model. Check SSH and the model service, then retry."
                )
            with quick_pc._LOCK, monitor.lock, team.lock, team.registry.lock:
                team.remote_access(gate)
                if (
                    _check(monitor, receipt) != (view, host_key, pending)
                    or agent_nodes._stamp(stage, name) != stamp
                ):
                    raise ValueError("Pairing changed. Check the fingerprint again.")
                _publish(root, stage, name)
                team.registry.cache.pop(name, None)
                message = "AI helper verified and enabled. Choose this PC for a chat or agent task."
                try:
                    quick_pc.retire(pending)
                except (OSError, ValueError):
                    message += " Check the remaining pairing folder before reusing the name."
            return dict(
                name=name,
                label=item["label"],
                profile=item["profile"],
                message=message,
            )
    except PermissionError:
        raise ValueError(
            "Check local permissions and resume remote access before pairing."
        ) from None
    except OSError:
        raise ValueError("Could not finish pairing. Check private AI registration files.") from None
    finally:
        _BUSY.release()


def registered(monitor):
    """Only quick enrollments can be retired here. Manual installations stay separate."""
    registry = monitor.team.registry
    with registry.lock:
        records, _ = agent_inventory._discover(registry)
    return [
        dict(
            name=name,
            label=item["label"],
            revision=revision,
            expires=item["expires"],
            enabled=agent_nodes.Registry._row(item)["enabled"],
        )
        for name, (item, revision) in records.items()
        if "host_key" in item
    ]


def forget(monitor, *, name, revision, confirmed):
    try:
        return _forget(monitor, name, revision, confirmed)
    except OSError:
        raise ValueError("Check the private AI helper files and refresh before retrying.") from None


def _forget(monitor, name, revision, confirmed):
    if confirmed is not True or not agent_nodes.valid_name(name) or type(revision) is not str:
        raise ValueError("Confirm removal of a paused AI helper.")
    team = monitor.team
    registry = team.registry
    with monitor.lock, team.lock, registry.lock:
        records, _ = agent_inventory._discover(registry)
        if (
            name not in records
            or revision != records[name][1]
            or "host_key" not in records[name][0]
        ):
            raise ValueError("AI helper changed. Refresh the list.")
        item = records[name][0]
        if (
            agent_nodes.Registry._row(item)["enabled"]
            or team.running
            or monitor.switching
            or agent_inventory.chat_reserved(team, name)
            or any(k[0] == name for k in registry.pending)
            or team.inventory.checking.locked()
        ):
            raise ValueError("Pause this helper and finish any pending tasks or checks first.")
        agent_nodes._require_agent(registry.root, item)
        # A role-granted PC also has a separate operator-managed credential.
        # Leave its AI registration intact until the role binding is retired.
        roles = monitor.home / "roles"
        if os.path.lexists(roles):
            compute_nodes.private(roles, True)
            for path in roles.glob("*.json"):
                if quick_pc._json(quick_pc._private_file(path)).get("agent") == name:
                    raise ValueError("Remove this AI helper's role binding first.")
        key = registry.root / (name + ".key")
        if (
            hashlib.sha256(quick_pc._private_file(key)).hexdigest() != item["quick_key"]
            or agent_nodes.revision(name, agent_nodes._stamp(registry.root, name)) != revision
        ):
            raise ValueError("AI helper changed. Refresh the list.")
        (registry.root / (name + ".json")).unlink()
        key.unlink()
        registry.cache.pop(name, None)
    return dict(
        name=name,
        label=item["label"],
        message="Forgot this AI helper. Run python3 -I quick_ai.py --remove on the helper to revoke its key.",
    )
