"""One preconfigured SSH worker. No addresses, paths or commands from chat or HTTP."""

import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

PORT = 55052
ENDPOINT = f"127.0.0.1:{PORT}"
_LIMITS = {
    "ram_available_mib": 1048576,
    "ram_total_mib": 1048576,
    "worker_mib": 1048576,
    "vram_used_mib": 1048576,
    "vram_total_mib": 1048576,
    "gpu_percent": 100,
    "cpu_percent": 12800,
}


def _private(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_size > 4096
    ):
        raise ValueError
    return path.read_text()


def _configured(settings):
    if settings.home != Path.home() / ".local/share/jarvis":
        return False
    try:
        config = _private(Path.home() / ".config/jarvis/nodes/legacy.conf")
        return (
            re.fullmatch(r"PORT=55052\nNODE=[a-z_][a-z0-9_-]{0,31}@[0-9.]{7,15}\n?", config)
            is not None
        )
    except (OSError, ValueError):
        return False


def _listener(pid):
    # Verify the owner without opening a competing connection to the one-client RPC server.
    if type(pid) is not int or pid <= 0 or os.readlink(f"/proc/{pid}/exe") != "/usr/bin/ssh":
        return False
    lines = subprocess.check_output(
        ["/usr/bin/ss", "-Hlnpt", f"sport = :{PORT}"],
        text=True,
        timeout=1,
        stderr=subprocess.DEVNULL,
    ).splitlines()
    return len(lines) == 1 and lines[0].split()[3] == ENDPOINT and f"pid={pid}," in lines[0]


def _metrics(data):
    gpu = data["gpu"]
    if not isinstance(gpu, str) or not re.fullmatch(r"[A-Za-z0-9 ()._+-]{1,80}", gpu):
        raise ValueError
    result = {"gpu": gpu}
    for key, limit in _LIMITS.items():
        value = data[key]
        if type(value) not in (int, float) or not 0 <= value <= limit:
            raise ValueError
        result[key] = value
    if (
        result["vram_used_mib"] > result["vram_total_mib"]
        or result["ram_available_mib"] > result["ram_total_mib"]
    ):
        raise ValueError
    return result


def status(settings):
    configured = _configured(settings)
    result = dict(configured=configured, online=False, worker=None, reason="")
    if not configured:
        return result
    try:
        path = Path(f"/run/user/{os.getuid()}/jarvis-legacy/status.json")
        data = json.loads(_private(path))
        age = time.monotonic() - data["time"]
        if not 0 <= age <= 15 or not _listener(data["pid"]):
            raise ValueError
        if data["worker"] is None:
            return dict(result, reason="SSH connected. Waiting for the GPU worker.")
        worker = _metrics(data["worker"])
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        return dict(result, reason="Waiting for the private SSH tunnel to reconnect.")
    return dict(result, online=True, worker=worker)


def snapshot(app):
    from . import coder

    data = status(app.agent.settings)
    current, reason = app.warm.compute_state()
    if reason and data["online"]:
        data["reason"] = reason
    installed = bool(coder.assets())
    return dict(
        data,
        active=current,
        installed=installed,
        download=None if installed else coder.download_status(),
    )


def split_args(args, *, layers=10, fractions="2,3,5"):
    # A fixed layout for each supported checkpoint. Never let auto-fit consume worker RAM.
    if "--spec-type" in args or "--lora" in args or args[args.index("--device") + 1] != "CUDA0":
        raise ValueError("Unsupported shared inference profile")
    result = list(args)
    pos = result.index("--device")
    result[pos : pos + 2] = ["--rpc", ENDPOINT, "--device", "RPC1,RPC0,CUDA0"]
    result[result.index("--fit") + 1] = "off"
    return [*result, "-ngl", str(layers), "-ts", fractions]


def connected(process):
    """A replacement SSH tunnel cannot resurrect an old runner's RPC socket."""
    try:
        connections = subprocess.check_output(
            ["/usr/bin/ss", "-Htnp", "state", "established", f"dst 127.0.0.1 dport = :{PORT}"],
            text=True,
            timeout=1,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return f"pid={process.pid}," in connections
