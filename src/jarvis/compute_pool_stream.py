"""Bounded, single-use session transport over an enrolled Compute-only SSH key."""

import json
import os
import secrets
import selectors
import subprocess
import time
from pathlib import Path

from . import compute_dual
from . import compute_nodes as nodes

MESSAGES = {
    "invalid": "The worker declined this request. Check its clock and CPU size.",
    "permit": "The worker permission expired or changed.",
    "replay": "The worker declined a repeated request.",
    "binary": "The worker could not verify the CPU program.",
    "busy": "Another workload is using this PC.",
    "temperature": "The temperature reading is missing or too high.",
    "memory": "The PC needs more available memory.",
    "load": "Other work needs the CPU.",
    "lease": "The worker stopped receiving heartbeats.",
    "disconnect": "The worker lost contact with the hub.",
    "stop": "Stopped by the operator.",
    "protocol": "The worker rejected a control message.",
    "tls": "The pool certificate check failed. Verify the provider before another attempt.",
    "login": "Pool login failed. Check support for the selected coin and verify the receiving address.",
    "connection": "The worker could not maintain a pool connection.",
    "stale": "Pool jobs or CPU readings stalled.",
    "runtime": "The CPU process could not continue.",
    "unit": "The worker could not verify the supervised session.",
}

CLOCK = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)


def now():
    return time.clock_gettime(CLOCK)


def unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def decode(line, trial, check, *, gpu=False):
    if not 0 < len(line) <= 1024:
        raise ValueError
    row = json.loads(line, object_pairs_hook=unique)
    fields = {"trial", "state", "reason", "accepted", "rejected", "hashes_per_second"}
    if gpu:
        if check:
            raise ValueError
        fields.add("gpu")
    if (
        type(row) is not dict
        or set(row) != fields
        or row["trial"] != trial
        or type(row["state"]) is not str
        or row["state"]
        not in (
            ("checked", "failed", "interrupted")
            if check
            else ("starting", "running", "failed", "completed", "stopped", "interrupted")
        )
        or type(row["reason"]) is not str
        or row["reason"]
        and row["reason"] not in MESSAGES
        or any(
            type(row[k]) is not int or not 0 <= row[k] <= 10**9 for k in ("accepted", "rejected")
        )
    ):
        raise ValueError
    rate = row["hashes_per_second"]
    if check and (rate is not None or row["accepted"] or row["rejected"]):
        raise ValueError
    if rate is not None and (type(rate) not in (float, int) or not 0 < rate < 1e8):
        raise ValueError
    if bool(row["reason"]) != (row["state"] in ("failed", "interrupted", "stopped")):
        raise ValueError
    if gpu:
        compute_dual.validate(row["gpu"], terminal=row["state"] not in ("starting", "running"))
    return row


def _send(pipe, row):
    payload = json.dumps(row, allow_nan=False).encode() + b"\n"
    if len(payload) > 1024 or os.write(pipe.fileno(), payload) != len(payload):
        raise ValueError


def stream(root, item, packet, allowed, progress):
    """Never retry a launch, even on a missing acknowledgment. Stop renewing on failure."""
    name = item["id"]
    check = packet["action"] == "check"
    gpu = "gpu_token" in packet
    if gpu and (check or packet["coin"] != "POL" or packet["minutes"] != 15):
        raise ValueError
    trial = secrets.token_hex(16)
    args = [
        *nodes.SSH,
        "-oIdentitiesOnly=yes",
        "-oIdentityAgent=none",
        "-i",
        str(root / "devices" / name / "key"),
        *nodes.ssh_target(root.parent, item["target"]),
    ]
    with subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=0,
        stderr=subprocess.DEVNULL,
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    ) as proc:
        try:
            os.set_blocking(proc.stdin.fileno(), False)
            if not allowed():
                raise ValueError
            _send(
                proc.stdin,
                dict(packet, type="pool_session", trial=trial, issued=time.time_ns() // 1_000_000),
            )
            start = now()
            pulse = start + 4
            timeout = start + 12
            end = start + packet["minutes"] * 60 + 5
            previous = start
            stopping = False
            data = b""
            with selectors.DefaultSelector() as poll:
                poll.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    tick = now()
                    if tick >= timeout or tick - previous > 10:
                        raise TimeoutError
                    previous = tick
                    if not stopping and (tick >= end or not allowed()):
                        if check:
                            raise ValueError
                        _send(proc.stdin, dict(action="stop", trial=trial))
                        stopping = True
                        timeout = tick + 6
                    elif not check and not stopping and tick >= pulse:
                        _send(proc.stdin, dict(action="pulse", trial=trial))
                        pulse = tick + 4
                    if not poll.select(0.25):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 4096)
                    if not chunk:
                        raise ConnectionError
                    data += chunk
                    while b"\n" in data:
                        line, data = data.split(b"\n", 1)
                        row = decode(line, trial, check, gpu=gpu)
                        if row["state"] not in ("starting", "running"):
                            return row
                        if not stopping:
                            progress(row)
                            timeout = now() + 10
                    if len(data) > 1024:
                        raise ValueError
        finally:
            if proc.poll() is None:
                proc.kill()
