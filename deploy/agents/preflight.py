"""Read Linux resource counters only. No network, inference, writes or subprocesses."""

import argparse
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path

FEATURES = {"sse4_2", "avx", "avx2", "bmi2", "f16c", "fma"}
# Advisory trial headroom in GiB, including room for the OS and a prebuilt runtime.
SMALL_CPU = {
    "tiny2": 4,
    "tiny4": 6,
    "horizon": 9,
    "horizon-heretic": 9,
    "horizon7-heretic": 13,
    "gemma12-heretic": 13,
    "cascade30-heretic": 29,
    "qwen4-35-iq4-cpu": 28,
}
PROFILES = ("cpu", "nine", "qwen4-35-iq3", "documents", *SMALL_CPU)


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


def memory_modules(root):
    """Installed modules only, without part numbers, serial numbers or machine IDs."""
    modules = {}
    for line in read(root / "run/udev/data/+dmi:id").splitlines():
        match = re.fullmatch(
            r"E:MEMORY_DEVICE_([0-9]{1,3})_(SIZE|CONFIGURED_SPEED_MTS|SPEED_MTS)=([0-9]{1,15})",
            line,
        )
        if match:
            slot, field, raw = match.groups()
            modules.setdefault(int(slot), {})[field] = int(raw)
    return [
        {
            "slot_index": index,
            "size_mib": row["SIZE"] // (1024**2),
            "configured_mt_s": row.get("CONFIGURED_SPEED_MTS") or None,
            "reported_mt_s": row.get("SPEED_MTS") or None,
        }
        for index, row in sorted(modules.items())
        if row.get("SIZE", 0) >= 1024**2
    ]


def service_memory(root):
    """Read the current user's and system worker unit counters if visible."""
    uid = os.getuid()
    base = root / "sys/fs/cgroup"
    user = base / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice"
    results = []

    def amount(path):
        raw = read(path)
        if raw == "max":
            return "max"
        if re.fullmatch(r"[0-9]{1,20}", raw):
            return int(raw) // 2**20
        return None

    system = base / "system.slice"
    for scope, group in (
        ("user", user / "jarvis-agent.service"),
        ("system", system / "jarvis-agent.service"),
        ("OptiPlex system", system / "jarvis-optiplex.service"),
    ):
        if group.is_symlink() or not group.is_dir():
            continue
        events = read(group / "memory.events").splitlines()
        kills = next(
            (int(row.split()[1]) for row in events if re.fullmatch(r"oom_kill [0-9]{1,20}", row)),
            None,
        )
        results.append(
            {
                "scope": scope,
                "current_mib": amount(group / "memory.current"),
                "peak_mib": amount(group / "memory.peak"),
                "high_mib": amount(group / "memory.high"),
                "max_mib": amount(group / "memory.max"),
                "swap_max_mib": amount(group / "memory.swap.max"),
                "oom_kills": kills,
            }
        )
    return results


def review_limits(units, total):
    issues = []
    for unit in units:
        prefix = f"Existing {unit['scope']} AI service"
        limit = unit["max_mib"]
        if limit is None:
            issues.append(f"{prefix} has an unreadable memory cap. Check it before a new trial.")
        elif limit == "max" or (total and limit >= total):
            issues.append(
                f"{prefix} has no hard limit below usable RAM. Leave space for the OS "
                "and review any AI/Compute role binding before changing the service."
            )
        if unit["oom_kills"]:
            issues.append(f"{prefix} has recorded an out-of-memory kill. Review the load first.")
    return issues


def report(root, home, machine, threads, profile="cpu"):
    if profile not in PROFILES:
        raise ValueError("Unknown worker profile")
    documents = profile == "documents"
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
    location = home / ".local/share" / ("jarvis-utilities" if documents else "jarvis-agent")
    while location != home and not location.exists():
        location = location.parent
    try:
        free = shutil.disk_usage(location).free // (1024**2)
    except OSError:
        free = None
    services = [] if documents else service_memory(root)
    issues = review_limits(services, memory.get("MemTotal"))
    displays = list(graphics(root / "sys/bus/pci/devices"))
    if documents:
        if sys.version_info < (3, 11):
            issues.append("Document checks require Python 3.11 or later.")
        if memory.get("MemAvailable", 0) < 512:
            issues.append("Free at least 512 MiB for a document check and system headroom.")
        if not free or free < 16:
            issues.append("Check space for the Python worker and its registration.")
    if profile in ("nine", "qwen4-35-iq3") and not any(d["driver"] == "nvidia" for d in displays):
        issues.append("Confirm the NVIDIA driver and available VRAM before using the GPU profile.")
    if not documents and (machine != "x86_64" or not FEATURES <= shared):
        issues.append("Check CPU compatibility before building the x86-64 runtime.")
    if not documents and threads < (4 if profile in SMALL_CPU else 3):
        issues.append("Review CPU quota and load before using this profile.")
    if not documents:
        gib = 21 if profile == "qwen4-35-iq3" else SMALL_CPU.get(profile, 12)
        if memory.get("MemAvailable", 0) < gib * 1024:
            issues.append(f"Confirm at least {gib} GiB available RAM before the first trial.")
        disk_gib = {"qwen4-35-iq3": 30, "qwen4-35-iq4-cpu": 33}.get(profile, gib)
        if not free or free < disk_gib * 1024:
            issues.append(
                f"Confirm {disk_gib} GiB free for one model and the runtime, plus any build space."
            )
    return {
        "architecture": machine,
        "cpu": model,
        "available_threads": threads,
        "common_features": sorted(FEATURES & shared),
        "missing_or_unknown": [] if documents else sorted(FEATURES - shared),
        "memory_modules": memory_modules(root),
        "active_worker_limits": services,
        "total_mib": memory.get("MemTotal"),
        "available_mib": memory.get("MemAvailable"),
        "swap_free_mib": memory.get("SwapFree"),
        "install_space_free_mib": free,
        "pci_display_controllers": displays,
        "profile": profile,
        "review": issues,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="cpu")
    data = report(
        Path("/"),
        Path.home(),
        platform.machine(),
        len(os.sched_getaffinity(0)),
        parser.parse_args().profile,
    )
    print(json.dumps(data, indent=2))
    raise SystemExit(1 if data["review"] else 0)
