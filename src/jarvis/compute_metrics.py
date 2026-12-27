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
_DRM = Path("/sys/class/drm")
_BLOCK = Path("/sys/block")
_SMI = "/usr/bin/nvidia-smi"
_MAX_GPUS = 16
_MAX_DRIVES = 16
_DRIVE = re.compile(r"(?:nvme\d{1,5}n\d{1,8}|(?:sd|vd|xvd)[a-z]{1,4}|mmcblk\d{1,4})")
_DRIVE_FIELDS = {"name", "kind", "size_mib", "read_mib_s", "write_mib_s", "read_mib", "write_mib"}
_DRM_FIELDS = {"vendor", "kind", "idle_pct"}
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
        or payload.keys() not in (_FIELDS, _FIELDS | {"drives"})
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
        if type(gpu) is not dict or gpu.keys() not in (
            _GPU_FIELDS,
            _GPU_EXTENDED,
            _GPU_FIELDS | _DRM_FIELDS,
            _GPU_FIELDS | _DRM_FIELDS | {"suspended"},
        ):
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
        if "vendor" in gpu:
            if (
                gpu["vendor"] not in ("Intel", "AMD", "Other")
                or gpu["kind"] not in ("integrated", "discrete", "unknown")
                or (gpu["kind"] == "integrated" and (total is not None or used is not None))
            ):
                raise ValueError("Invalid graphics adapter")
            result["gpus"][-1].update(
                vendor=gpu["vendor"], kind=gpu["kind"], idle_pct=_number(gpu["idle_pct"], 0, 100)
            )
            if "suspended" in gpu:
                if gpu["suspended"] is not True or any(
                    gpu[k] is not None for k in ("idle_pct", "gpu_pct", "gpu_c", "watts")
                ):
                    raise ValueError("Invalid suspended GPU sample")
                result["gpus"][-1]["suspended"] = True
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
    if "drives" in payload:
        drives = payload["drives"]
        if type(drives) is not list or len(drives) > _MAX_DRIVES:
            raise ValueError("Invalid drive list")
        result["drives"] = []
        names = set()
        for row in drives:
            if (
                type(row) is not dict
                or row.keys() != _DRIVE_FIELDS
                or type(row["name"]) is not str
                or not _DRIVE.fullmatch(row["name"])
                or row["name"] in names
                or row["kind"] not in ("NVMe", "SSD", "HDD", "Disk")
            ):
                raise ValueError("Invalid drive sample")
            names.add(row["name"])
            result["drives"].append(
                dict(
                    name=row["name"],
                    kind=row["kind"],
                    size_mib=_number(row["size_mib"], 1, 2**53, integer=True),
                    read_mib=_number(row["read_mib"], 0, 2**53),
                    write_mib=_number(row["write_mib"], 0, 2**53),
                    read_mib_s=_number(row["read_mib_s"], 0, 2**32),
                    write_mib_s=_number(row["write_mib_s"], 0, 2**32),
                )
            )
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


def _counter(path):
    raw = _read(path, 40)
    return int(raw) if re.fullmatch(r"\d{1,19}", raw) else None


def _block_counters(path):
    # Linux block stats count 512-byte sectors even on disks with 4K logical blocks.
    fields = _read(path / "stat", 768).split()
    if len(fields) < 11 or not all(re.fullmatch(r"\d{1,20}", fields[i]) for i in (2, 6)):
        return None
    return time.monotonic(), int(fields[2]), int(fields[6])


def _disk_start():
    # Top-level disks only. Exclude partitions, zram, loop, MD and device mapper
    # layers so the bytes passing through a stack aren't reported several times.
    disks = sorted(p for p in _BLOCK.glob("*") if _DRIVE.fullmatch(p.name))
    result = []
    for path in disks:
        sectors = _counter(path / "size")
        if sectors == 0:
            continue
        rotational = _read(path / "queue/rotational")
        kind = (
            "NVMe"
            if path.name.startswith("nvme")
            else (
                "HDD"
                if rotational == "1"
                else "SSD"
                if rotational == "0" and path.name.startswith("sd")
                else "Disk"
            )
        )
        size = sectors // 2048 if sectors else None
        result.append((path, kind, size or None, _block_counters(path)))
        if len(result) == _MAX_DRIVES:
            break
    return result


def _disks(start):
    rows = []
    for path, kind, size, first in start:
        last = _block_counters(path)
        row = dict(name=path.name, kind=kind, size_mib=size)
        for index, key in enumerate(("read_mib", "write_mib"), start=1):
            row[key] = round(last[index] / 2048, 4) if last and last[index] < 2**64 else None
            rate = None
            if first and last and last[0] > first[0] and last[index] >= first[index]:
                speed = (last[index] - first[index]) / 2048 / (last[0] - first[0])
                if speed <= 2**32:
                    rate = round(speed, 3)
            row[key + "_s"] = rate
        rows.append(row)
    return rows


def _idle_counter(card):
    # On i915 even an RC6 read can resume a runtime-suspended PCI device.
    # Check on both sides of the sample and leave a sleeping adapter alone.
    if _read(card / "device/power/runtime_status") not in ("", "active"):
        return None
    for sensor in ("gt/gt0/rc6_residency_ms", "power/rc6_residency_ms"):
        path = card / sensor
        value = _counter(path)
        if value is not None:
            if _read(path.parent / "rc6_enable") == "0":
                return None
            return time.monotonic(), value
    return None


def _idle_pct(first, last):
    if not first or not last:
        return None
    elapsed = (last[0] - first[0]) * 1000
    delta = last[1] - first[1]
    # Clocks have different granularities. Ignore resets or implausible jumps.
    if elapsed < 50 or not 0 <= delta <= elapsed * 1.05 + 2:
        return None
    return round(min(100, 100 * delta / elapsed), 1)


def _drm_start():
    cards = []
    for card in sorted(_DRM.glob("card*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        device = card / "device"
        vendor = {"0x8086": "Intel", "0x1002": "AMD"}.get(_read(device / "vendor"))
        if not vendor:
            continue  # nvidia-smi owns NVIDIA inventory, including hybrid PCs.
        ident = _read(device / "device")
        slot = _read(device / "uevent", 1024)
        shared = vendor == "Intel" and (
            re.search(r"^PCI_SLOT_NAME=\w{4}:00:02\.0$", slot, re.M) is not None
            or ident in ("0x46a6", "0x5912")
        )
        label = None
        if vendor == "Intel":
            label = {"0x46a6": "Intel Iris Xe Graphics", "0x5912": "Intel HD Graphics 630"}.get(
                ident
            )
        elif _read(device / "power/runtime_status") in ("", "active"):
            # Linux amdgpu exposes a marketing name on some kernels.
            product = _read(device / "product_name")
            if _NAME.fullmatch(product):
                label = product
        name = label or (vendor + (" integrated graphics" if shared else " graphics"))
        row = _gpu_row([name, *([""] * 6)])
        row.update(vendor=vendor, kind="integrated" if shared else "unknown", idle_pct=None)
        idle = _idle_counter(card) if vendor == "Intel" else None
        cards.append((card, row, idle))
        if len(cards) == _MAX_GPUS:
            break
    return cards


def _graphics(start):
    for card, row, idle in start:
        device = card / "device"
        status = _read(device / "power/runtime_status")
        if status == "suspended":
            row["suspended"] = True
        elif status in ("", "active"):
            if idle:
                row["idle_pct"] = _idle_pct(idle, _idle_counter(card))
            row["gpu_pct"] = _value(_read(device / "gpu_busy_percent"), 0, 100)
            for sensor in sorted((device / "hwmon").glob("hwmon*/temp1_input")):
                value = _value(_read(sensor), -40000, 200000)
                if value is not None:
                    row["gpu_c"] = value / 1000
                    break
        yield row


def snapshot():
    """Take one bounded sample. Missing sensors and unsupported fields stay unknown."""
    disks = _disk_start()
    adapters = _drm_start()
    start = _cpu_time()
    deadline = time.monotonic() + 0.20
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
    if start or disks or adapters:
        time.sleep(max(0, deadline - time.monotonic()))
    gpus = (gpus + list(_graphics(adapters)))[:_MAX_GPUS]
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
            drives=_disks(disks),
        )
    )
