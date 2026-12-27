"""One SSH forced command. No arguments, jobs, file access requests or stored samples."""

import hashlib
import hmac
import json
import os
import runpy
import signal
import stat
import sys
import time
from pathlib import Path


def private(path):
    st = path.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or st.st_uid != os.getuid()
        or st.st_mode & 0o7077
        or st.st_size > 65536
    ):
        raise ValueError
    return path.read_bytes()


def grant(root):
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o7077 or info.st_uid != os.getuid():
        raise ValueError
    permit = json.loads(private(root / "permit.json"))
    original = json.loads(private(root.parent / "jarvis-compute/permit.json"))
    pairing = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
    if (
        pairing != permit["binding"]
        or type(permit["expires"]) is not int
        or time.time() >= permit["expires"]
    ):
        raise ValueError
    return permit


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def sample(root, raw):
    if os.environ.get("SSH_ORIGINAL_COMMAND") or len(raw) > 256:
        raise ValueError
    permit = grant(root)
    request = json.loads(raw, object_pairs_hook=unique)
    if (
        type(request) is not dict
        or request.keys() != {"type", "token"}
        or request["type"] != "telemetry"
        or type(request["token"]) is not str
        or not hmac.compare_digest(
            hashlib.sha256(request["token"].encode()).hexdigest(), permit["token_hash"]
        )
    ):
        raise ValueError
    sensor = root / "compute_metrics.py"
    if hashlib.sha256(private(sensor)).hexdigest() != permit["sensor_hash"]:
        raise ValueError
    data = runpy.run_path(str(sensor))["snapshot"]()
    if permit != grant(root):
        raise ValueError
    return {"telemetry": data}


if __name__ == "__main__":
    signal.alarm(6)
    try:
        if len(sys.argv) != 1:
            raise ValueError
        answer = sample(Path(__file__).parent, sys.stdin.buffer.read(257))
        print(json.dumps(answer, allow_nan=False, separators=(",", ":")))
    except Exception:
        sys.exit(1)
