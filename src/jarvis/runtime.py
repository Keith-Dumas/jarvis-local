"""Read-only, bounded observations of this local runtime; never load a model."""

from __future__ import annotations

import csv
import math
import re
import shutil
import subprocess
from pathlib import Path

from .database import utc_now

HARDWARE_BASELINE = None


def memory_snapshot():
    result = {
        "state": "unavailable",
        "total_gib": None,
        "available_gib": None,
        "total_bytes": None,
        "available_bytes": None,
    }
    try:
        text = Path("/proc/meminfo").read_text()
    except OSError:
        return result
    values = {
        key: int(value) * 1024
        for key, value in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)\s+kB\s*$", text, re.M)
    }
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    if total is not None and 0 < total < 2**63:
        result.update(total_bytes=total, total_gib=total / 1024**3)
    if total and available is not None and 0 <= available <= total < 2**63:
        result.update(
            state="observed", available_bytes=available, available_gib=available / 1024**3
        )
    return result


def public_provider_error(exc):
    # Engine errors may contain log fragments, paths or credentials. Resource
    # status conveys availability, never the raw engine response or traceback.
    if isinstance(exc, TimeoutError):
        return "Local model service did not answer before the status timeout."
    return "Local model service status is unavailable."


def _bytes(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def runner_snapshot(provider):
    result = {
        "state": "unavailable",
        "items": [],
        "error_code": "unavailable",
        "error": "Loaded model status is unavailable from this provider.",
        "observed_at": utc_now(),
    }
    observe = getattr(provider, "running_models", None)
    if not callable(observe):
        return result
    try:
        rows = observe(timeout=1)
        if not isinstance(rows, list) or len(rows) > 128:
            raise ValueError("Invalid runner inventory")
        items = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("name"), str)
                or not 1 <= len(row["name"]) <= 200
                or not row["name"].isprintable()
            ):
                raise ValueError("Invalid runner entry")
            expiry = row.get("expires_at")
            items.append(
                {
                    "name": row["name"],
                    "size_bytes": _bytes(row.get("size")),
                    "size_vram_bytes": _bytes(row.get("size_vram")),
                    "context_tokens": _bytes(row.get("context_length")),
                    "expires_at": expiry
                    if isinstance(expiry, str) and len(expiry) <= 100 and expiry.isprintable()
                    else None,
                    "state": "loaded",
                }
            )
        result.update(state="observed", items=items, error_code=None, error=None)
    except TimeoutError:
        result.update(error_code="timeout", error="Loaded model status request timed out.")
    except Exception:
        result.update(error_code="unavailable", error="Loaded model status could not be read.")
    return result


def gpu_snapshot():
    result = {
        "state": "unavailable",
        "devices": [],
        "error_code": "unavailable",
        "error": "NVIDIA memory status is unavailable.",
        "observed_at": utc_now(),
    }
    executable = shutil.which("nvidia-smi")
    if not executable:
        return result
    try:
        process = subprocess.run(
            [
                executable,
                "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if process.returncode or len(process.stdout) > 16384:
            raise ValueError("GPU status unavailable")
        devices = []
        rows = list(csv.reader(process.stdout.splitlines()))
        if not 1 <= len(rows) <= 8:
            raise ValueError("Invalid GPU inventory")
        for row in rows:
            if len(row) != 3 or not row[0].strip() or len(row[0]) > 200 or not row[0].isprintable():
                raise ValueError("Invalid GPU entry")

            def allocation(raw):
                try:
                    value = float(raw.strip())
                except ValueError:
                    return None
                return int(value * 1024**2) if math.isfinite(value) and 0 <= value < 2**40 else None

            total, used = allocation(row[1]), allocation(row[2])
            if total is None or total == 0 or (used is not None and used > total):
                raise ValueError("Invalid GPU allocation")
            devices.append(
                {"name": row[0].strip(), "total_vram_bytes": total, "used_vram_bytes": used}
            )
        result.update(state="observed", devices=devices, error_code=None, error=None)
    except subprocess.TimeoutExpired:
        result.update(error_code="timeout", error="NVIDIA memory status request timed out.")
    except Exception:
        pass
    return result


def iphone_usb_snapshot(root=Path("/sys/bus/usb/devices")):
    """Report USB link rates without pairing, querying phone data or collecting IDs."""
    rates = []
    try:
        devices = list(root.iterdir())
    except OSError:
        return {"state": "unavailable", "links_mbps": []}
    for port in devices:
        if not re.fullmatch(r"[0-9]+-[0-9.]+", port.name):
            continue
        try:
            if (port / "idVendor").read_text().strip().lower() != "05ac":
                continue
            if (port / "product").read_text().strip() != "iPhone":
                continue
        except (OSError, UnicodeError):
            continue
        try:
            speed = int((port / "speed").read_text().strip())
        except (ValueError, OSError):
            speed = None
        rates.append(speed if speed in (12, 480, 5000, 10000, 20000) else None)
    return {"state": "observed", "links_mbps": rates}


def snapshot(app):
    from .health import snapshot as health_snapshot
    from .model_controls import snapshot as model_snapshot

    gpu = gpu_snapshot()
    models = model_snapshot(app.agent, gpu=gpu)
    with app.lock:
        active = app.jobs.get(app.active) if app.active else None
        waiting = getattr(active, "waiting", None)
        service = {
            "active_chat": active is not None,
            "active_conversation_id": active.conversation_id if active else None,
            "waiting": dict(waiting) if waiting else None,
            "worker_running": bool(app.background.thread and app.background.thread.is_alive()),
        }
    return {
        "observed_at": utc_now(),
        "hardware_baseline": HARDWARE_BASELINE,
        "iphone_usb": iphone_usb_snapshot(),
        "memory": models["memory"],
        "gpu": gpu,
        "runners": runner_snapshot(app.agent.ollama),
        "idle_qwen4": app.warm.snapshot() if hasattr(app, "warm") else None,
        "models": models,
        "service": service,
        "health": health_snapshot(app),
        "limits": {"readiness_wait_seconds": 25},
    }
