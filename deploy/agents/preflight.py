"""Read Linux resource counters only. No network, inference, writes or subprocesses."""

import json
import os
import platform
import shutil
from pathlib import Path

FEATURES = {"sse4_2", "avx", "avx2", "bmi2", "f16c", "fma"}


def read(path):
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def graphics(pci):
    """PCI display controllers are clues only. Never initialize a driver."""
    for device in sorted(pci.glob("*")):
        if not read(device / "class").startswith("0x03"):
            continue
        try:
            driver = (device / "driver").readlink().name
        except OSError:
            driver = None
        yield {
            "vendor": read(device / "vendor"),
            "device": read(device / "device"),
            "driver": driver,
        }


def report(root, home, machine, threads):
    proc = root / "proc"
    cpu = [line.partition(":") for line in read(proc / "cpuinfo").splitlines()]
    flags = [set(v.split()) for k, _, v in cpu if k.strip() == "flags"]
    shared = set.intersection(*flags) if flags else set()
    model = next((v.strip() for k, _, v in cpu if k.strip() == "model name"), None)
    memory = {}
    for line in read(proc / "meminfo").splitlines():
        name, _, value = line.partition(":")
        fields = value.split()
        if len(fields) == 2 and fields[0].isdigit() and fields[1] == "kB":
            memory[name] = int(fields[0]) // 1024
    location = home / ".local/share/jarvis-agent"
    while location != home and not location.exists():
        location = location.parent
    try:
        free = shutil.disk_usage(location).free // (1024**2)
    except OSError:
        free = None
    issues = []
    if machine != "x86_64" or not FEATURES <= shared:
        issues.append("Check CPU compatibility before building the x86-64 runtime.")
    if threads < 3:
        issues.append("Review CPU quota and load before using this profile.")
    if memory.get("MemAvailable", 0) < 12288:
        issues.append("Confirm at least 12 GiB available RAM before the first 9B trial.")
    if not free or free < 12288:
        issues.append("Confirm 12 GiB free for one model and the runtime, plus any build space.")
    return {
        "architecture": machine,
        "cpu": model,
        "available_threads": threads,
        "common_features": sorted(FEATURES & shared),
        "missing_or_unknown": sorted(FEATURES - shared),
        "total_mib": memory.get("MemTotal"),
        "available_mib": memory.get("MemAvailable"),
        "swap_free_mib": memory.get("SwapFree"),
        "install_space_free_mib": free,
        "pci_display_controllers": list(graphics(root / "sys/bus/pci/devices")),
        "profile": "cpu",
        "review": issues,
    }


if __name__ == "__main__":
    data = report(Path("/"), Path.home(), platform.machine(), len(os.sched_getaffinity(0)))
    print(json.dumps(data, indent=2))
    raise SystemExit(1 if data["review"] else 0)
