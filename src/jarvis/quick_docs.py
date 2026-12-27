"""A dedicated, host-pinned checker for one explicitly approved document at a time."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import compute_nodes, document_audit, quick_pc, utility_runner

_SAMPLE = b"Cedar\nBirch\nCedar\n"
_BUSY = threading.Lock()
_FILES = (
    "quick_docs.py",
    "QUICK_DOCS.md",
    "deploy/agents/check_key.py",
    "deploy/utilities/prepare.py",
    "deploy/utilities/worker.py",
)


def _hub_ip():
    """Read the primary LAN source from Linux locally. No probes or packets."""
    try:
        output = subprocess.run(
            ["/usr/sbin/ip", "-j", "-4", "route", "show", "default"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=4,
            check=True,
        )
        for row in sorted(json.loads(output.stdout), key=lambda r: int(r.get("metric", 0))):
            ip = row.get("prefsrc")
            if isinstance(ip, str):
                try:
                    compute_nodes.check_target(f"hub@{ip}")
                    return ip
                except ValueError:
                    continue
    except (OSError, TypeError, ValueError, AttributeError, subprocess.SubprocessError):
        pass
    raise ValueError("Connect this computer to a private LAN with a primary IPv4 address.")


def _checks(monitor):
    return monitor.team.app.utilities


def _available(monitor, name, target=None):
    checks = _checks(monitor)
    if not compute_nodes.valid_name(name):
        raise ValueError("Use a simple lowercase name for the document checker.")
    if checks.closed or monitor.closed.is_set() or monitor.team.closed:
        raise ValueError("Document checking is closing.")
    if target:
        if any(item["target"] == target for item in monitor.team.registry.registrations()) or any(
            item["target"] == target for item, _ in monitor.registry._snapshots()
        ):
            raise ValueError("Use a separate account for document checks.")
        if checks._route(dict(target=target)) is None:
            raise ValueError("Check the document permissions, Security and Compute settings.")
    devices = checks.root / "devices"
    if os.path.lexists(checks.root):
        compute_nodes.private(checks.root, True)
    if os.path.lexists(devices):
        compute_nodes.private(devices, True)
        if os.path.lexists(devices / name):
            raise ValueError("That document checker name is already in use.")
        count = 0
        for path in devices.iterdir():
            if not compute_nodes.valid_name(path.name):
                continue
            item, _, _ = checks._registration(path.name)
            if target and item["target"].split("@")[1] == target.split("@")[1]:
                raise ValueError("That PC is already registered for documents.")
            count += 1
        if count >= compute_nodes.MAX_WORKERS:
            raise ValueError("All eight document checker slots are in use.")


def _assets(monitor, name):
    _available(monitor, name)
    files = {f: quick_pc.asset(f.removeprefix("deploy/")) for f in _FILES}
    files.update(
        {
            "_identity.py": quick_pc.asset("quick_pc.py"),
            "enroll.py": quick_pc.asset("compute/enroll.py"),
            "src/jarvis/document_audit.py": Path(document_audit.__file__).read_bytes(),
        }
    )
    return files


def repack(monitor, invite):
    if _hub_ip() != invite["hub_ip"]:
        raise ValueError(
            "The laptop address changed. Reconnect to the original network or use a new kit."
        )
    return dict(quick_pc.archive(invite, _assets(monitor, invite["name"])), hub_ip=invite["hub_ip"])


def prepare(monitor, *, name, label="", days=7, confirmed):
    if confirmed is not True:
        raise ValueError("Confirm preparation of a document checker kit.")
    try:
        files = _assets(monitor, name)
        ip = _hub_ip()
        invite = quick_pc.mint(monitor.home.parent, "docs", name, label, days, confirmed, hub_ip=ip)
        return dict(quick_pc.archive(invite, files), hub_ip=ip)
    except OSError:
        raise ValueError("Check the private document worker directory and installation.") from None


def _review(monitor, receipt):
    public, data, pending = quick_pc.pairing(monitor.home.parent, "docs", receipt)
    _available(monitor, public["name"], public["target"])
    return public, data, pending


def preview(monitor, *, receipt):
    try:
        with quick_pc._LOCK, monitor.lock, monitor.team.lock, _checks(monitor).lock:
            return _review(monitor, receipt)[0]
    except OSError:
        raise ValueError("Check the local document registrations.") from None


def _verify(monitor, root, recipient, gate):
    """No file selector exists here. Send only the built-in three-line test."""
    checks = _checks(monitor)
    item, stamp, _ = recipient
    route = checks._route(item)
    deadline = time.monotonic() + 10

    def guard():
        gate.check()
        if (
            time.monotonic() >= deadline
            or checks.closed
            or route is None
            or time.time() >= item["expires"]
            or checks._route(item) != route
            or compute_nodes._stamp(root, item["id"]) != stamp
        ):
            raise ValueError("The document checker changed or access ended.")

    guard()
    try:
        result = utility_runner.run(
            root,
            _SAMPLE,
            "text",
            hashlib.sha256(_SAMPLE).hexdigest(),
            recipient,
            guard,
            expected_route=route,
        )
        if result != document_audit.inspect_text(_SAMPLE, "text"):
            raise ValueError
        guard()
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        raise ValueError(
            "Document check failed. Check both LAN addresses, SSH access and the helper key."
        ) from None


def accept(monitor, *, receipt, revision, confirmed):
    if confirmed is not True or not isinstance(revision, str):
        raise ValueError("Confirm the helper fingerprint and the fictional document check.")
    if not _BUSY.acquire(blocking=False):
        raise ValueError("A document checker is being verified.")
    try:
        checks = _checks(monitor)
        gate = quick_pc._Gate(monitor)
        gate.check()
        with tempfile.TemporaryDirectory(dir=checks.root.parent) as tmp:
            trial = Path(tmp)
            with quick_pc._LOCK, monitor.lock, monitor.team.lock, checks.lock:
                checks._idle()
                public, data, pending = _review(monitor, receipt)
                if public["revision"] != revision:
                    raise ValueError("Pairing changed. Preview the file again.")
                name = public["name"]
                path = quick_pc._stage(trial, public, data, pending, "document-audit")
                recipient = compute_nodes.read_registration(trial, name, (["document-audit"],))
            _verify(monitor, trial, recipient, gate)
            with quick_pc._LOCK, monitor.lock, monitor.team.lock, checks.lock:
                gate.check()
                checks._idle()
                if (
                    _review(monitor, receipt)[0] != public
                    or compute_nodes._stamp(trial, name) != recipient[1]
                ):
                    raise ValueError("Pairing changed. Preview the file again.")
                for folder in (checks.root, checks.root / "devices"):
                    folder.mkdir(mode=0o700, exist_ok=True)
                    compute_nodes.private(folder, True)
                path.rename(checks.root / "devices" / name)
                message = "Verified a fictional document. Choose this PC in Document checks."
                try:
                    quick_pc.retire(pending)
                except (OSError, ValueError):
                    message += " Check the old pairing folder before reusing the name."
                return dict(name=name, label=public["label"], message=message)
    except PermissionError:
        raise ValueError(
            "Check private permissions and resume remote access to verify this PC."
        ) from None
    except OSError:
        raise ValueError("Check the private document worker folder.") from None
    finally:
        _BUSY.release()


def registered(monitor):
    checks = _checks(monitor)
    rows = []
    with checks.lock:
        for item in checks._devices():
            if item["id"] == "local":
                continue
            try:
                rows.append(quick_pc._installed(checks.root, item["id"], "document-audit"))
            except (ValueError, TypeError, KeyError, RecursionError, OSError):
                continue
    return rows


def _change(monitor, name, revision, confirmed, action):
    if confirmed is not True or not compute_nodes.valid_name(name):
        raise ValueError("Confirm a specific document checker.")
    checks = _checks(monitor)
    try:
        with quick_pc._LOCK, monitor.lock, monitor.team.lock, checks.lock:
            checks._idle()
            current = quick_pc._installed(checks.root, name, "document-audit")
            if monitor.closed.is_set() or current["revision"] != revision:
                raise ValueError("Document checker changed. Refresh and check it again.")
            if checks.ticket and checks.ticket["info"]["device"] == name:
                checks.ticket = None
            if action == "forget":
                if current["enabled"]:
                    raise ValueError("Pause the checker before forgetting it.")
                quick_pc._remove_local(checks.root, name, "document-audit", current)
                message = (
                    "Forgot this checker. Run python3 -I quick_docs.py --remove on the helper."
                )
            else:
                marker = checks.root / "devices" / name / "paused"
                if current["expires"] <= time.time():
                    raise ValueError("This document checker expired.")
                if action == "enable":
                    marker.unlink()
                    message = "Document checker enabled. No document sent."
                else:
                    marker.touch(mode=0o600, exist_ok=False)
                    message = "Document checker paused."
            return dict(name=name, label=current["label"], message=message)
    except (OSError, KeyError, TypeError, RecursionError):
        raise ValueError("Check the private document registration.") from None


def enable(monitor, *, name, revision, enabled, confirmed):
    if type(enabled) is not bool:
        raise ValueError("Choose pause or resume.")
    return _change(monitor, name, revision, confirmed, "enable" if enabled else "pause")


def forget(monitor, *, name, revision, confirmed):
    return _change(monitor, name, revision, confirmed, "forget")
