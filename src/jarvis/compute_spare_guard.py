"""Fast, read-only host checks. The benchmark yields to JARVIS work."""

import fcntl
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

_SYS = Path("/sys")
_PROC = Path("/proc")
_POWER = "Connect AC power and wait for the battery to stop discharging."
_SENSORS = "Cannot verify laptop power, CPU temperature or memory."
_BUSY = "JARVIS is busy. Wait for chat, agents, imports and other jobs to finish."
_UNKNOWN = "Cannot verify that JARVIS is idle."


def _read(path, limit=256):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError
    return data.decode("ascii").strip()


def _cpu_list(path):
    cpus = set()
    for field in _read(path, 4096).split(","):
        if not re.fullmatch(r"[0-9]{1,4}(?:-[0-9]{1,4})?", field):
            raise ValueError
        lo, _, hi = field.partition("-")
        first, last = int(lo), int(hi or lo)
        if not first <= last < 4096:
            raise ValueError
        group = range(first, last + 1)
        if not cpus.isdisjoint(group):
            raise ValueError
        cpus.update(group)
    return cpus


def efficiency_cpus() -> tuple[int, ...]:
    """Require Intel's hybrid PMU masks and corroborate them with hardware limits."""
    try:
        with (_PROC / "cpuinfo").open("rb") as stream:
            if not re.search(rb"^vendor_id\s*:\s*GenuineIntel\s*$", stream.read(1024), re.M):
                return ()
        devices = _SYS / "devices"
        root = devices / "system/cpu"
        online = _cpu_list(root / "online")
        efficient = _cpu_list(devices / "cpu_atom/cpus") & online
        fast = _cpu_list(devices / "cpu_core/cpus") & online
        if not efficient or not fast or efficient & fast or efficient | fast != online:
            return ()

        def maximum(cpu):
            value = _read(root / f"cpu{cpu}/cpufreq/cpuinfo_max_freq")
            if not value.isdecimal() or not 0 < int(value) <= 10_000_000:
                raise ValueError
            return int(value)

        # Never infer the core class from CPU number, a power-saving governor,
        # turbo boost on one core, or the current process's restricted CPU set.
        if max(map(maximum, efficient)) >= min(map(maximum, fast)):
            return ()
        return tuple(sorted(efficient & os.sched_getaffinity(0))[:8])
    except (AttributeError, OSError, ValueError):
        return ()


def _plugged_in():
    mains = False
    for supply in (_SYS / "class/power_supply").iterdir():
        kind = _read(supply / "type")
        if kind == "Mains":
            online = _read(supply / "online")
            if online not in ("0", "1"):
                raise ValueError
            mains |= online == "1"
        elif kind == "Battery":
            scope = supply / "scope"
            if scope.exists() and _read(scope) == "Device":
                continue  # A wireless mouse is independent of the laptop's power.
            if _read(supply / "status") not in ("Charging", "Full", "Not charging"):
                return False
    return mains


def _temperature():
    readings = []
    for chip in (_SYS / "class/hwmon").iterdir():
        if _read(chip / "name") != "coretemp":
            continue
        sensors = list(chip.glob("temp[0-9]*_input"))
        if not sensors:
            raise ValueError
        for sensor in sensors:
            raw = _read(sensor)
            if not raw.isdecimal() or not 0 < int(raw) <= 150_000:
                raise ValueError
            readings.append(int(raw))
    return max(readings)


def _available_kib():
    with (_PROC / "meminfo").open("rb") as stream:
        entries = re.findall(rb"^MemAvailable:[ \t]+([0-9]+)[ \t]+kB$", stream.read(4096), re.M)
    if len(entries) != 1:
        raise ValueError
    return int(entries[0])


def _inference_busy(database):
    # Do not create the lock on a fresh installation or hold it across any
    # other check. Active model owners use LOCK_EX. An idle warm slot uses
    # a different lease and must never be signalled or evicted by Compute.
    try:
        fd = os.open(str(database) + ".agent.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def _busy(app):
    if (
        app.active is not None
        or app.loading is not None
        or app.team.running is not None
        or app.imports.progress
        or app.import_thread
        and app.import_thread.is_alive()
        or app.upload_lock.locked()
        or app.instagram_exports.job["status"] == "running"
        or app.learning.worker
        and app.learning.worker.is_alive()
        or app.learning.job
        and app.learning.job["state"] in ("queued", "running")
    ):
        return True
    database = Path(app.agent.settings.database)
    if _inference_busy(database):
        return True
    # A bounded, status-only query avoids decoding job contents and never
    # waits for a writer on the library's normal 30-second timeout.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        return (
            db.execute(
                "SELECT 1 FROM background_jobs WHERE status IN ('queued','running') LIMIT 1"
            ).fetchone()
            is not None
        )


def check(app, *, initial=False) -> str:
    """Return an empty string only while AC, thermal, memory and AI checks pass."""
    try:
        if not _plugged_in():
            return _POWER
        if _temperature() >= (65_000 if initial else 75_000):
            return "Wait for the CPU to cool below 65 °C." if initial else "CPU reached 75 °C."
        if _available_kib() < 10 * 1024**2:
            return "The laptop needs at least 10 GiB of available RAM."
    except (OSError, ValueError):
        return _SENSORS
    try:
        return _BUSY if _busy(app) else ""
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
        return _UNKNOWN
