"""Private read-only hardware keys. No job grants, shell or model access."""

import hashlib
import json
import re
import time
from pathlib import Path

from . import compute_metrics, compute_nodes, quick_pc

_INVALID = (OSError, ValueError, KeyError, TypeError, RecursionError)
_FIELDS = {"target", "pin", "source_key", "identity", "expires", "from_ip", "token", "binding"}


def binding(item, token):
    permit = dict(token=token, profiles=item["profiles"], expires=item["expires"])
    return hashlib.sha256(json.dumps(permit, sort_keys=True).encode()).hexdigest()


def folder(home, name):
    if not compute_nodes.valid_name(name):
        raise ValueError("Unknown PC.")
    return Path(home) / "monitor-hub" / name


def read(home, name):
    """Read the monitoring key independently so it can be revoked after PC removal."""
    base = folder(home, name)
    for directory in (base.parent.parent, base.parent, base):
        compute_nodes.private(directory, True)
    if base.resolve(strict=True) != base:
        raise ValueError("Unsafe monitor path.")
    data = quick_pc._json(quick_pc._private_file(base / "monitor.json"))
    if (
        set(data) != _FIELDS
        or type(data["expires"]) is not int
        or not 0 < data["expires"] < 4102444800
        or any(
            not isinstance(data[k], str) or not re.fullmatch("[0-9a-f]{64}", data[k])
            for k in ("binding", "token", "identity", "source_key")
        )
        or data["identity"] == data["source_key"]
        or data["identity"] != quick_pc._identity(base)
        or type(data["pin"]) is not str
    ):
        raise ValueError("Invalid monitor identity.")
    if data["from_ip"] is not None:
        compute_nodes.check_target("hub@" + data["from_ip"])
    quick_pc.pin_options(base / "known_hosts", data["target"], expected=data["pin"])
    return data


def _validated(home, item):
    name = item["id"]
    base = folder(home, name)
    ready = compute_nodes.private(base / "ready")
    data = read(home, name)
    current, stamp, token = compute_nodes._load(Path(home) / "compute-hub", name)
    if (
        compute_nodes.role_held(Path(home) / "compute-hub", name)
        or current != item
        or current.get("quick_key") != data["source_key"]
        or current.get("quick_pin") != data["pin"]
        or current["target"] != data["target"]
        or data["binding"] != binding(current, token)
        or data["expires"] <= time.time()
    ):
        raise ValueError("Monitoring permission changed.")
    route = compute_nodes.ssh_target(Path(home), data["target"])
    # Never expose the token, private route or source key in a cache revision.
    state = json.dumps([data, stamp, ready, route], sort_keys=True)
    revision = hashlib.sha256(state.encode()).hexdigest()
    return revision, data, route


def registration(home, item):
    """A finite authorization independent of job expiry, tied to the same paired PC."""
    try:
        revision, data, _ = _validated(home, item)
        return revision, data["expires"]
    except _INVALID:
        return None


def snapshot(home, item, revision, cancel, timeout=5):
    """Ask one pinned, restricted helper for hardware only and recheck after the reply."""
    try:
        current, data, route = _validated(home, item)
        if current != revision or not item["enabled"] or cancel.is_set():
            raise ValueError
        base = folder(home, item["id"])
        args = [
            *compute_nodes.SSH,
            *quick_pc.pin_options(base / "known_hosts", data["target"], expected=data["pin"]),
            "-oIdentitiesOnly=yes",
            "-oIdentityAgent=none",
            "-oControlPath=none",
            "-i",
            str(base / "key"),
            *route,
        ]
        request = json.dumps({"type": "telemetry", "token": data["token"]}).encode() + b"\n"
        raw = compute_nodes._wire(args, request, cancel, timeout, data["expires"])
        reply = quick_pc._json(raw)
        if (
            set(reply) != {"telemetry"}
            or cancel.is_set()
            or registration(home, item) != (revision, data["expires"])
        ):
            raise ValueError
        return compute_metrics.normalize(reply["telemetry"])
    except _INVALID:
        raise ValueError("Hardware monitoring unavailable.") from None
