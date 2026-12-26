"""Optional on-demand Linux file cache for the two verified SC117 profiles.

Only touches the public embedding shard of an already running offline model.
No pinning, prompt storage, privilege changes or cache eviction. Once per
file revision per login. A timer can retry if no slot is running yet.
"""

import os
import stat
import sys
import time
from pathlib import Path

MIB = 1024**2
SIZE = 11520258240
CHUNK = 4 * MIB
PROFILES = {
    "laptop": (
        "jarvis-qwen4/models/UD-IQ4_XS-abliterated/Qwen4-35B-A3B-abliterated-UD-IQ4_XS",
        11000,
        8192,
    ),
    "worker1": ("jarvis-agent/models/qwen4-35-iq3", 2048, 3584),
}


def capacity(profile, *, available, primary, swap, pressure):
    """Leave space for Linux, other applications, loaded weights and long prompts."""
    _, limit, reserve = PROFILES[profile]
    if swap > 0 or pressure >= 0.5:
        return 0
    return min(limit, max(0, available - primary - reserve)) // 64 * 64


def budget(profile, primary):
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, val = line.split(":", 1)
        info[key] = int(val.strip().split()[0]) // 1024
    pressure = float(Path("/proc/pressure/memory").read_text().split()[1].split("=")[1])
    return capacity(
        profile,
        available=info["MemAvailable"],
        primary=primary,
        swap=info["SwapTotal"] - info["SwapFree"],
        pressure=pressure,
    )


def running(model):
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (
                proc.stat().st_uid != os.getuid()
                or (proc / "comm").read_bytes() != b"llama-server\n"
            ):
                continue
            args = (proc / "cmdline").read_bytes().split(b"\0")
            if (
                b"--offline" in args
                and b"-m" in args
                and args[args.index(b"-m") + 1] == os.fsencode(model)
            ):
                return proc
        except (OSError, IndexError):
            continue
    return None


def identity(info):
    return f"{info.st_dev} {info.st_ino} {info.st_size} {info.st_mtime_ns}"


def warm(profile):
    stem = Path.home() / ".local/share" / PROFILES[profile][0]
    model = Path(str(stem) + "-00001-of-00002.gguf")
    weights = Path(str(stem) + "-00002-of-00002.gguf")
    proc = running(model)
    if proc is None:
        return 0
    root = Path(os.environ["XDG_RUNTIME_DIR"])
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        return 0
    marker = root / ("jarvis-warm-" + profile)
    with os.fdopen(
        os.open(weights, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
    ) as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != SIZE or info.st_uid != os.getuid():
            return 0
        header = f.read(192)
        if not header.startswith(b"GGUF\x03") or b"per_layer_token_embd.weight" not in header:
            return 0
        key = identity(info)
        if marker.exists() and marker.read_text().strip() == key:
            return 0
        primary = (model.stat().st_size + MIB - 1) // MIB
        size = min(SIZE, budget(profile, primary) * MIB)
        if size < 256 * MIB:
            return 0
        # Scattered lookups were denser in the upper half of this tensor on
        # both installed models. Prioritize that region on smaller machines.
        offset = max(0, (SIZE - size) // 4096 * 4096)
        done = 0
        buffer = bytearray(CHUNK)
        while offset < SIZE:
            if done % (64 * MIB) == 0:
                if (
                    not proc.exists()
                    or budget(profile, primary) * MIB < size
                    or identity(os.fstat(f.fileno())) != key
                ):
                    return done // MIB
            read = os.preadv(f.fileno(), [buffer], offset)
            if read != min(CHUNK, SIZE - offset):
                return done // MIB
            done += read
            offset += read
            # Bound background IO even when the SSD and page cache are fast.
            time.sleep(0.008)
        with os.fdopen(
            os.open(marker, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_TRUNC, 0o600), "w"
        ) as out:
            out.write(key)
        return done // MIB


if __name__ == "__main__":
    try:
        print("Embedding cache pass, MiB", warm(sys.argv[1]))
    except (OSError, KeyError, ValueError, IndexError):
        sys.exit(1)
