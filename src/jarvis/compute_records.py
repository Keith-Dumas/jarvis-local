"""Bounded local Compute activity and sample history shared by all enrolled workers."""

import json
import os
import tempfile
import threading
import time

from . import compute_dedicated, compute_nodes

STATES = {
    "scheduled",
    "queued",
    "running",
    "cooldown",
    "completed",
    "stopped",
    "interrupted",
    "failed",
}


def write(home, name, rows):
    compute_nodes.private(home, True)
    with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as f:
        json.dump(rows, f, allow_nan=False, separators=(",", ":"))
    os.replace(f.name, home / name)


def read(home, name, limit, validate):
    try:
        compute_nodes.private(home, True)
        path = home / name
        compute_nodes.private(path)
        rows = json.loads(path.read_bytes())
        if type(rows) is list and len(rows) <= limit and all(validate(x) for x in rows):
            return rows
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        pass
    return []


def _event(row):
    return (
        type(row) is dict
        and set(row) == {"device", "at", "state", "profile", "threads"}
        and compute_nodes.valid_name(row["device"])
        and type(row["at"]) is int
        and 0 < row["at"] <= time.time() + 60
        and row["state"] in STATES
        and row["profile"] in ("compression", "randomx", "gpu-copy")
        and type(row["threads"]) is int
        and (
            row["threads"] in (1, 2, 4, 6)
            or row["profile"] == "randomx"
            and row["threads"] in compute_dedicated.RANDOMX
        )
    )


class Records:
    def __init__(self, home):
        self.home = home
        self.lock = threading.Lock()
        self.problem = False

    def events(self):
        return read(self.home, "activity.json", 48, _event)

    def record(self, view):
        event = {k: view[k] for k in ("device", "profile", "threads", "state")}
        event["at"] = int(time.time())
        with self.lock:
            try:
                write(self.home, "activity.json", [event, *self.events()][:48])
            except (OSError, ValueError):
                self.problem = True

    def rates(self, history):
        from .compute_trials import _valid

        def valid(row):
            return (
                _valid(row)
                and row["algorithm"] == "RandomX (rx/0)"
                and row["threads"] in compute_dedicated.RANDOMX
            )

        cached = read(self.home, "rates.json", 24, valid)
        rows = sorted(
            (x for x in [*history, *cached] if valid(x)), key=lambda x: x["at"], reverse=True
        )
        recent = {}
        for row in rows:
            recent.setdefault((row["device"], row["threads"]), row)
        return list(recent.values())[:24]

    def save(self, row, load):
        # Two PCs completing together must never replace each other's results.
        from .compute_trials import _save

        with self.lock:
            history = [row, *load()]
            _save(self.home, history)
            try:
                write(self.home, "rates.json", self.rates(history))
            except (OSError, ValueError):
                self.problem = True
