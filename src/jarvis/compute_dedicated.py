"""Resource policy for operator-designated, single-purpose Compute workers."""

import hashlib
import json
import time
from pathlib import Path

from . import compute_nodes as nodes

SHARED = (2, 4, 6)
RANDOMX = (*SHARED, 8, 10, 12)


def binding(item, stamp, token):
    # The pause marker changes the directory stamp but does not rotate the registration.
    identity = [item["target"], item["id"], token, stamp[1:]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def target(root, name, *, releasing=False):
    """A role is scoped to the original registration, even while Compute is paused."""
    try:
        if not nodes.valid_name(name):
            return None
        folder = root / "dedicated"
        nodes.private(folder, True)
        path = folder / (f"{name}.releasing" if releasing else f"{name}.json")
        rev = nodes.private(path)
        doc = json.loads(path.read_bytes())
        item, stamp, token = nodes._load(root, name)
        if (
            doc
            == dict(binding=binding(item, stamp, token), expires=item["expires"], max_threads=12)
            and type(doc["expires"]) is int
            and type(doc["max_threads"]) is int
            and "randomx" in item["profiles"]
            and item["expires"] > time.time()
            and nodes.private(path) == rev
        ):
            return item["target"]
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        pass
    return None


def reservation_id(home, endpoint):
    """Match private hosts even when their AI and Compute names differ."""
    root = Path(home) / "compute-hub"
    folder = root / "dedicated"
    try:
        nodes.private(folder, True)
        # A CLI removal can lose its reply after the PC has already
        # changed. Keep the AI exclusion until the worker acknowledges it.
        for path in folder.glob("*.releasing"):
            host = target(root, path.stem, releasing=True)
            if host and host.split("@")[-1] == endpoint.split("@")[-1]:
                return path.stem
        for path in folder.glob("*.json"):
            host = target(root, path.stem)
            if host and host.split("@")[-1] == endpoint.split("@")[-1]:
                if host == endpoint and nodes.role_held(root, path.stem):
                    from .compute_roles import using_ai

                    if using_ai(root, path.stem, endpoint):
                        continue
                return path.stem
    except (OSError, ValueError):
        pass
    return None


def reserved(home, endpoint):
    return reservation_id(home, endpoint) is not None


def allowed(root, name, threads, profile="randomx"):
    if profile == "gpu-copy":
        return threads == 1
    if threads in SHARED:
        return True
    return profile == "randomx" and threads in RANDOMX and target(root, name) is not None


def capacity(root, name, threads, logical):
    if threads <= SHARED[-1]:
        return logical >= threads * 2
    return logical >= threads and allowed(root, name, threads)


def annotate(root, devices, trial, pool, rates):
    for device in devices:
        name = device["id"]
        if device["kind"] != "pc" or not target(root, name):
            continue
        device["dedicated"] = True
        count = (device.get("telemetry") or {}).get("threads") or 0
        choices = [n for n in RANDOMX if n <= count and (n > SHARED[-1] or n * 2 <= count)]
        if not choices:
            continue
        measured = {
            x["threads"]: x["hashes_per_second"]
            for x in rates
            if x["device"] == name and x["threads"] in choices
        }
        best = max(measured, key=measured.get) if measured else choices[-1]
        for row in (*trial["eligible"], *pool["eligible"]):
            if row["id"] == name:
                row.update(dedicated=True, max_threads=choices[-1], recommended_threads=best)
