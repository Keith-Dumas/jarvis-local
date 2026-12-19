"""Read-only Linux hardware telemetry. Also installed standalone on opted-in PCs."""

import csv
import math
import os
import re
import subprocess
import time
from pathlib import Path

_PROC = Path("/proc")
_HWMON = Path("/sys/class/hwmon")
_PCI = Path("/sys/bus/pci/devices")
_SMI = "/usr/bin/nvidia-smi"
_MAX_GPUS = 16
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 /@()+.,_\[\]-]{0,143}")
_FIELDS = {
    "cpu",
    "threads",
    "cpu_pct",
    "cpu_c",
    "ram_total_mib",
    "ram_available_mib",
    "gpus",
    "uptime_s",
}
_GPU_FIELDS = {"name", "vram_total_mib", "vram_used_mib", "gpu_pct", "gpu_c", "watts"}


_GPU_EXTENDED = _GPU_FIELDS | {"vram_free_mib", "compute_cap"}


def _number(value, low, high, *, integer=False):
    if value is None:
        return None
    if type(value) is int or (not integer and type(value) is float):
        if low <= value <= high:
            return value
    raise ValueError("Invalid compute reading")


def _name(value):
    if value is None:
        return None
    if type(value) is not str or not _NAME.fullmatch(value):
        raise ValueError("Invalid hardware label")
    return " ".join(value.split())


def _memory(total, observed):
    total = _number(total, 1, 2**32, integer=True)
    return total, _number(observed, 0, total or 2**32, integer=True)


def normalize(payload):
    """Validate both the local sample and untrusted remote JSON before use."""
    if (
        type(payload) is not dict
        or payload.keys() != _FIELDS
        or type(payload["gpus"]) is not list
        or len(payload["gpus"]) > _MAX_GPUS
    ):
        raise ValueError("Invalid hardware sample")
    total, available = _memory(payload["ram_total_mib"], payload["ram_available_mib"])
    result = dict(
        cpu=_name(payload["cpu"]),
        threads=_number(payload["threads"], 1, 65536, integer=True),
        cpu_pct=_number(payload["cpu_pct"], 0, 100),
        cpu_c=_number(payload["cpu_c"], -40, 200),
        ram_total_mib=total,
        ram_available_mib=available,
        uptime_s=_number(payload["uptime_s"], 0, 2**40, integer=True),
        gpus=[],
    )
    for gpu in payload["gpus"]:
        if type(gpu) is not dict or gpu.keys() not in (_GPU_FIELDS, _GPU_EXTENDED):
            raise ValueError("Invalid GPU sample")
        total, used = _memory(gpu["vram_total_mib"], gpu["vram_used_mib"])
        result["gpus"].append(
            dict(
                name=_name(gpu["name"]),
                vram_total_mib=total,
                vram_used_mib=used,
                gpu_pct=_number(gpu["gpu_pct"], 0, 100),
                gpu_c=_number(gpu["gpu_c"], -40, 200),
                watts=_number(gpu["watts"], 0, 5000),
            )
        )
        if "vram_free_mib" in gpu:
            free = _number(gpu["vram_free_mib"], 0, total or 2**32, integer=True)
            capability = gpu["compute_cap"]
            if capability is not None and (
                type(capability) is not str or not re.fullmatch(r"[1-9][0-9]?\.[0-9]", capability)
            ):
                raise ValueError("Invalid GPU capability")
            if free is not None and used is not None and total is not None and free + used > total:
                raise ValueError("Invalid GPU memory breakdown")
            result["gpus"][-1].update(vram_free_mib=free, compute_cap=capability)
    return result


def _read(path, size=256):
    try:
        with path.open("rb") as stream:
            return stream.read(size).decode("ascii", "replace").strip()
    except OSError:
        return ""


def _model(text):
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "model name":
            value = value.strip()
            return value if _NAME.fullmatch(value) else None
    return None


def _cpu_time():
    fields = _read(_PROC / "stat", 512).partition("\n")[0].split()
    if len(fields) >= 9 and fields[0] == "cpu" and all(s.isdecimal() for s in fields[1:9]):
        values = [int(s) for s in fields[1:9]]
        # guest and guest_nice are already included in user and nice.
        return sum(values), values[3] + values[4]
    return None


def _load(start, end):
    if start and end:
        elapsed, idle = end[0] - start[0], end[1] - start[1]
        if elapsed > 0 and 0 <= idle <= elapsed:
            return round(100 * (elapsed - idle) / elapsed, 1)
    return None


def _temperature():
    readings = []
    for chip in _HWMON.glob("hwmon*"):
        if _read(chip / "name") not in ("k10temp", "coretemp", "zenpower"):
            continue
        for sensor in chip.glob("temp*_input"):
            raw = _read(sensor)
            if re.fullmatch(r"-?\d{1,7}", raw):
                value = int(raw) / 1000
                if -40 <= value <= 200:
                    readings.append(value)
    return max(readings, default=None)


def _value(text, low, high, cast=float):
    try:
        value = cast(text)
        if low <= value <= high:
            return value
    except (ValueError, OverflowError):
        pass
    return None


def _gpu_row(row):
    if len(row) not in (7, 9):
        raise ValueError("Invalid GPU output")
    name, total, used, load, temp, draw, maximum = (s.strip() for s in row[:7])
    total = _value(total, 1, 2**32, int)
    watts = _value(draw, 0, 5000)
    limit = _value(maximum, 1, 5000)
    # Some laptop GPUs report a spurious power spike on the first read after wake.
    if watts is not None and limit is not None and watts > 1.5 * limit:
        watts = None
    result = dict(
        name=name if _NAME.fullmatch(name) else None,
        vram_total_mib=total,
        vram_used_mib=_value(used, 0, total or 2**32, int),
        gpu_pct=_value(load, 0, 100),
        gpu_c=_value(temp, -40, 200),
        watts=watts,
    )
    if len(row) == 9:
        capability = row[8].strip()
        free = _value(row[7].strip(), 0, total or 2**32, int)
        if total is not None and free is not None and free + (result["vram_used_mib"] or 0) > total:
            free = None
        result.update(
            vram_free_mib=free,
            compute_cap=capability if re.fullmatch(r"[1-9][0-9]?\.[0-9]", capability) else None,
        )
    return result


def _gpus():
    try:
        # Asking nvidia-smi to enumerate a suspended PCI device can wake it
        # for multiple seconds. Use driver inventory only while suspended.
        cards = sorted((_PROC / "driver/nvidia/gpus").glob("*"))[:_MAX_GPUS]
        if any(
            _read(_PCI / c.name / "power/runtime_status") in ("suspended", "suspending", "resuming")
            for c in cards
        ):
            rows = []
            for card in cards:
                key, _, model = _read(card / "information").partition("\n")[0].partition(":")
                rows.append(_gpu_row([model if key == "Model" else "", *([""] * 6)]))
            return rows
        columns = "name,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw,power.max_limit"

        def query(fields):
            return subprocess.run(
                [_SMI, "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
                timeout=0.6,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            )

        try:
            report = query(columns + ",memory.free,compute_cap")
        except subprocess.CalledProcessError:
            # Backward compatibility with older NVIDIA utilities.
            report = query(columns)
        if len(report.stdout) > 32768:
            return []
        rows = list(csv.reader(report.stdout.decode("ascii", "replace").splitlines()))
        return [_gpu_row(row) for row in rows] if len(rows) <= _MAX_GPUS else []
    except (OSError, ValueError, csv.Error, subprocess.SubprocessError):
        return []


def snapshot():
    """Take one bounded sample. Missing sensors and unsupported fields stay unknown."""
    start = _cpu_time()
    deadline = time.monotonic() + 0.10
    cpu = _model(_read(_PROC / "cpuinfo", 4096))
    memory = {
        key: int(kb) // 1024
        for key, kb in re.findall(
            r"^(MemTotal|MemAvailable):\s+(\d{1,16}) kB$", _read(_PROC / "meminfo", 4096), re.M
        )
    }
    total = _value(memory.get("MemTotal", 0), 1, 2**32, int)
    uptime = _value(_read(_PROC / "uptime").partition(" ")[0], 0, 2**40)
    temperature = _temperature()
    gpus = _gpus()
    if start:
        time.sleep(max(0, deadline - time.monotonic()))
    return normalize(
        dict(
            cpu=cpu,
            threads=os.cpu_count(),
            cpu_pct=_load(start, _cpu_time()),
            cpu_c=temperature,
            ram_total_mib=total,
            ram_available_mib=_value(memory.get("MemAvailable", -1), 0, total or 2**32, int),
            uptime_s=math.floor(uptime) if uptime is not None else None,
            gpus=gpus,
        )
    )
