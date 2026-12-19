"""One-shot operator installer for a synthetic benchmark. No service or miner is retained."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import select
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FILES = {
    "quantus-miner": (9559232, "659a0821b6d54840f7a96473c182f0aef6eadf37b18b8c6e6a3fc183c392296e"),
    "libnvrtc.so.12.9.86": (
        106237008,
        "c3430e8b6b0d8d3a74f5f839118a85e13e3ad6e4d6203ea1b6a27a0c0b4fe10a",
    ),
    "libnvrtc-builtins.so.12.9.86": (
        7202760,
        "6507cf33450cfb22970c2c1e7aa8e7c0a33e39d864720277b05f61a92791e2e8",
    ),
}
WILDRIG = (46896328, "c5028b7fb1159c06d8e795c87d0b0cfe56f3f5cac9d031473627668f192ae104")


ERRORS = {
    "staging",
    "busy",
    "interrupted",
    "isolation",
    "gpu_sensor",
    "gpu_unsupported",
    "gpu_busy",
    "gpu_memory",
    "gpu_temperature",
    "nvrtc",
    "cuda",
    "gpu_inactive",
    "output_limit",
    "invalid_result",
    "timeout",
    "benchmark_failed",
}


def verify(path, folder=False):
    st = path.lstat()
    if (
        not (stat.S_ISDIR if folder else stat.S_ISREG)(st.st_mode)
        or st.st_uid != os.getuid()
        or stat.S_IMODE(st.st_mode) != (0o700 if folder else 0o600)
        or (not folder and (st.st_nlink != 1 or st.st_size > 4096))
    ):
        raise ValueError


def allowed(root, token):
    try:
        path = root / "permit.json"
        verify(path)
        doc = json.loads(path.read_bytes())
        return (
            type(doc) is dict
            and set(doc) == {"token", "expires", "profiles"}
            and type(doc["expires"]) is int
            and doc["expires"] > time.time() + 36
            and type(doc["token"]) is str
            and type(token) is str
            and re.fullmatch("[a-f0-9]{64}", doc["token"]) is not None
            and secrets.compare_digest(doc["token"], token)
            and doc["profiles"]
            in (["compression", "gpu-copy"], ["compression", "randomx", "gpu-copy"])
        )
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return False


def receive(source, path, size, expected):
    acc = hashlib.sha256()
    with path.open("xb") as fp:
        while size > 0:
            chunk = source.read(min(2**20, size))
            if not chunk:
                raise ValueError
            acc.update(chunk)
            fp.write(chunk)
            size -= len(chunk)
    if acc.hexdigest() != expected:
        raise ValueError
    path.chmod(0o500 if path.name in ("quantus-miner", "wildrig-ng") else 0o400)


def stage_runtime(source, stage, header):
    # Legacy payloads have no runtime field. Never accept a name or path from the sender.
    wildrig = "runtime" in header
    fields = {"token", "length", "digest"}
    if wildrig:
        fields.add("runtime")
        if header["runtime"] != "wildrig-ng":
            raise ValueError
    if set(header) != fields:
        raise ValueError
    if type(header["length"]) is not int or not 1 <= header["length"] <= 65536:
        raise ValueError
    receive(source, stage / "gpu_benchmark.py", header["length"], header["digest"])
    if wildrig:
        receive(source, stage / "wildrig-ng", *WILDRIG)
        return
    for name, (size, digest) in FILES.items():
        receive(source, stage / name, size, digest)
    for name in ("libnvrtc.so.12", "libnvrtc.so"):
        (stage / name).symlink_to("libnvrtc.so.12.9.86")
    for name in ("libnvrtc-builtins.so.12.9", "libnvrtc-builtins.so"):
        (stage / name).symlink_to("libnvrtc-builtins.so.12.9.86")


def unit(stage, name):
    options = [
        "NoNewPrivileges=yes",
        "PrivateTmp=yes",
        "ProtectSystem=strict",
        "ProtectHome=tmpfs",
        "BindReadOnlyPaths=" + str(stage),
        "InaccessiblePaths=-/run/user/%U",
        # CUDA initialization needs a local Unix listener and Tokio needs
        # a socketpair. Isolate the abstract namespace and deny network address
        # families, inbound accepts, outbound connections and io_uring.
        "PrivateNetwork=yes",
        "SystemCallArchitectures=native",
        "SystemCallFilter=~connect accept accept4 io_uring_setup "
        "io_uring_enter io_uring_register @mount @reboot @swap @module @raw-io @debug",
        "SystemCallErrorNumber=EPERM",
        "RestrictAddressFamilies=AF_UNIX",
        "LimitCORE=0",
        "MemoryMax=2048M",
        "MemorySwapMax=0",
        "TasksMax=64",
        "Nice=15",
        "CPUQuota=200%",
        "RuntimeMaxSec=32",
        "TimeoutStopSec=2",
        "Restart=no",
        "KillMode=control-group",
        "UMask=0077",
    ]
    return [
        "/usr/bin/systemd-run",
        "--user",
        "--quiet",
        "--collect",
        "--wait",
        "--pipe",
        "--unit=" + name,
        *(arg for opt in options for arg in ("-p", opt)),
        "/usr/bin/python3",
        "-I",
        str(stage / "gpu_benchmark.py"),
    ]


def run(root, token, stage, source):
    name = "jarvis-compute-gpu-check-" + secrets.token_hex(12)
    with subprocess.Popen(
        unit(stage, name),
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as child:
        try:
            deadline = time.monotonic() + 36
            while child.poll() is None:
                if (
                    not allowed(root, token)
                    or time.monotonic() >= deadline
                    or select.select([source], [], [], 0.2)[0]
                ):
                    return {"error": "interrupted"}
            raw = child.stdout.read(513)
            if not raw:
                return {"error": "isolation"}
            if len(raw) > 512:
                raise ValueError
            result = json.loads(raw)
            if type(result) is not dict:
                return {"error": "invalid_result"}
            if child.returncode or "error" in result:
                if (
                    set(result) == {"error"}
                    and type(result["error"]) is str
                    and result["error"] in ERRORS
                ):
                    return result
                return {"error": "isolation"}
            if set(result) != {
                "hashes_per_second",
                "peak_gpu_c",
                "elapsed_s",
                "min_free_mib",
            } or any(type(value) not in (int, float) for value in result.values()):
                return {"error": "invalid_result"}
            return result
        finally:
            if child.poll() is None:
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        ["/usr/bin/systemctl", "--user", "stop", name],
                        timeout=4,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                if child.poll() is None:
                    child.kill()


def main(source):
    root = Path.home() / ".local/share/jarvis-compute"
    folder = root / "run"
    if os.geteuid() == 0 or folder.resolve() != folder:
        raise ValueError
    verify(root, True)
    verify(folder, True)
    header = json.loads(source.readline(512))
    token = header["token"]
    if not allowed(root, token):
        raise ValueError
    with tempfile.TemporaryDirectory(dir=folder, prefix="cuda-") as temp:
        stage = Path(temp)
        stage_runtime(source, stage, header)
        path = folder / "trial.resource"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            verify(path)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"error": "busy"}
            if not allowed(root, token) or select.select([source], [], [], 0)[0]:
                return {"error": "interrupted"}
            return run(root, token, stage, source)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = main(sys.stdin.buffer)
    except Exception:
        result = {"error": "staging"}
    print(json.dumps(result, allow_nan=False), flush=True)
