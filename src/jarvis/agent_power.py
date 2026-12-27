"""Optional, owner-only power control for a single preinstalled system worker.

The service account and command vocabulary are fixed. A private, separate key
is provisioned out of band and bound to one existing expiring AI registration.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import agent_nodes, compute_nodes

INVALID = (ValueError, OSError, TypeError, KeyError, RecursionError)
FAILED = "The PC did not confirm the change. Check its connection and retry."


def _folder(root, name):
    if not agent_nodes.valid_name(name):
        raise ValueError("Invalid worker")
    return root.parent / "agent-power" / name


def binding(root, item):
    """Tie both identities to the profile, private target and original expiry."""
    name = item["id"]
    folder = _folder(root, name)
    agent_nodes.private(folder.parent, True)
    agent_nodes.private(folder, True)
    fields = {k: item[k] for k in ("id", "target", "profile", "expires")}
    for label, path in (("ai", root / (name + ".key")), ("control", folder / "control.key")):
        stamp = agent_nodes.private(path)
        with open(
            path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)
        ) as fp:
            fields[label] = hashlib.sha256(fp.read(8193)).hexdigest()
        if stamp != agent_nodes.private(path):
            raise ValueError("Registration changed")
    if fields["ai"] == fields["control"]:
        raise ValueError("Use a separate power key")
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def config(root, item):
    """Return None for a normal PC. A broken opt-in never permits a power call."""
    folder = _folder(root, item["id"])
    try:
        folder.parent.lstat()
        agent_nodes.private(folder.parent, True)
        folder.lstat()
    except FileNotFoundError:
        return None
    agent_nodes.private(folder, True)
    path = folder / "binding"
    stamp = agent_nodes.private(path)
    signed = path.read_text("ascii").strip()
    if item.get("host_key") or signed != binding(root, item) or stamp != agent_nodes.private(path):
        raise ValueError("Check the PC power setup.")
    if os.path.lexists(folder / "unconfirmed"):
        agent_nodes.private(folder / "unconfirmed")
    return folder


def stamp(folder):
    """Do not accept a reply from a replaced key, even with an identical binding."""
    return tuple(agent_nodes.private(folder / key) for key in ("binding", "control.key"))


def describe(root, item):
    try:
        folder = config(root, item)
        if folder:
            return dict(power="managed", stop_pending=(folder / "unconfirmed").exists())
    except INVALID:
        return dict(power="unavailable")
    return {}


def mark(folder, pending):
    path = folder / "unconfirmed"
    try:
        if pending:
            try:
                path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
            return agent_nodes.private(path)
        path.unlink(missing_ok=True)
    except OSError:
        raise ValueError("Check private permissions for the PC power controls.") from None


def send(root, item, action):
    if action not in ("start", "stop") or item["expires"] <= time.time():
        raise ValueError("Expired or invalid PC power request.")
    agent_nodes._require_agent(root, item)
    try:
        folder = config(root, item)
        if not folder:
            raise ValueError
        route = compute_nodes.ssh_target(root.parent, item["target"])
        addr = route[-1].split("@")[1]
        command = [
            *compute_nodes.SSH,
            "-oIdentitiesOnly=yes",
            "-oIdentityAgent=none",
            "-oControlMaster=no",
            "-oControlPath=none",
            "-i",
            str(folder / "control.key"),
            *route[:-1],
            "jarvis-power@" + addr,
            action,
        ]
        with subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
        ) as proc:
            try:
                proc.wait(timeout=25)
                expected = b"started\n" if action == "start" else b"stopped\n"
                if proc.returncode or proc.stdout.read(32) != expected:
                    raise ValueError
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (*INVALID, subprocess.SubprocessError):
        raise ValueError(FAILED) from None


def transition(inv, item, revision, action, folder, access, power_stamp):
    """Pause dispatch first. Only a fresh, matching AI health check can admit work."""
    name = item["id"]
    root = inv.registry.root
    starting = action == "enable"
    pending = None
    changed = "PC or service controls changed. Refresh and retry."

    def check_files():
        try:
            if config(root, item) != folder or stamp(folder) != power_stamp:
                raise ValueError
            if pending is not None and agent_nodes.private(folder / "unconfirmed") != pending:
                raise ValueError
        except INVALID:
            raise ValueError(changed) from None

    def current():
        nonlocal access
        if inv.remote_access is not None:
            access = inv.remote_access(access)
        if starting:
            latest = inv._current(name, revision)
        else:
            # A local pause rotates the AI revision. Validate that exact revision
            # without vetoing independent work that may have started elsewhere.
            latest, observed = inv.registry._read(name, with_stamp=True)
            if (
                inv.team.closed
                or latest["expires"] <= time.time()
                or agent_nodes.revision(name, observed) != revision
            ):
                raise ValueError(changed)
        if latest != item:
            raise ValueError(changed)
        check_files()
        agent_nodes._require_agent(root, latest)

    with inv.team.lock, inv.registry.lock:
        previous = inv._current(name, revision)
        if starting and previous["enabled"]:
            raise ValueError("Already enabled. Refresh the PC list.")
        if starting and inv.remote_access is not None:
            inv.remote_access(access)
        check_files()
        agent_nodes._require_agent(root, previous)
        pending = mark(folder, True)
        if not starting:
            inv._save(previous, False)
            item = dict(previous, enabled=False)
            latest, observed = inv.registry._read(name, with_stamp=True)
            if latest != item:
                raise ValueError(changed)
            revision = agent_nodes.revision(name, observed)
        current()
    send(root, item, "start" if starting else "stop")
    if not starting:
        with inv.team.lock, inv.registry.lock:
            current()
            mark(folder, False)
        return dict(
            ok=True,
            agent=name,
            enabled=False,
            online=False,
            capabilities=[],
            message="AI stopped. Server tools remain available.",
        )
    until = time.monotonic() + 75
    while True:
        with inv.team.lock, inv.registry.lock:
            current()
        row = inv.registry._health(dict(item, enabled=True))
        if row["online"]:
            with inv.team.lock, inv.registry.lock:
                current()
                inv._save(item, True)
                try:
                    mark(folder, False)
                except ValueError:
                    # Do not advertise a verified service if the outstanding
                    # operation could not be cleared from local state.
                    inv._save(dict(item, enabled=True), False)
                    raise
            return dict(
                ok=True,
                agent=name,
                enabled=True,
                online=True,
                capabilities=row["capabilities"],
                message="AI started and verified.",
            )
        if time.monotonic() >= until:
            raise ValueError("AI is still unavailable. Retry Start AI or choose Retry stop.")
        time.sleep(0.8)
