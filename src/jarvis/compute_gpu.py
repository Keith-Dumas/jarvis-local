"""Read-only GPU planning. An offline sample never authorizes a mining job."""

import time

from . import compute_nodes as nodes
from . import compute_records as records

# These are JARVIS lab budgets, not guarantees of compatibility. Etchash grows
# with the chain. Its current dataset alone takes about 4480 MiB at epoch 432.
BUDGET = {"Quantus": 640, "Etchash": 5120}
SAMPLE_FIELDS = {"elapsed_s", "hashes_per_second", "min_free_mib", "peak_gpu_c"}


def valid_sample(sample, total):
    def within(key, low, high):
        return type(sample[key]) in (int, float) and low <= sample[key] <= high

    return (
        type(sample) is dict
        and set(sample) == SAMPLE_FIELDS
        and within("elapsed_s", 9.5, 15)
        and within("hashes_per_second", 1, 1e13)
        and type(sample["min_free_mib"]) is int
        and 256 <= sample["min_free_mib"] <= total
        and within("peak_gpu_c", 1, 77)
    )


def save(root, item, stamp, row, sample, *, wildrig=False):
    """Keep only the last local measurement per registration. No miner logs."""
    nodes.grant(root, item, stamp)
    if (
        "gpu-copy" not in item["profiles"]
        or item["id"] != row["id"]
        or row["profile"] != "Quantus"
        or row["state"] != "available"
        or not valid_sample(sample, row["total_mib"])
    ):
        raise ValueError("Invalid GPU sample or registration")
    doc = dict(
        at=int(time.time()),
        gpu=row["gpu"],
        total=row["total_mib"],
        registration=list(stamp[1]),
        sample=sample,
    )
    prefix = "wildrig-" if wildrig else "gpu-"
    records.write(root, prefix + item["id"] + ".json", [doc])


def _last(registry, row, *, wildrig=False):
    try:
        _, stamp = registry._read(row["id"], with_stamp=True)

        def match(doc):
            return (
                type(doc) is dict
                and set(doc) == {"at", "gpu", "total", "registration", "sample"}
                and type(doc["at"]) is int
                and 0 < doc["at"] <= time.time() + 60
                and doc["gpu"] == row["gpu"]
                and doc["total"] == row["total_mib"]
                and doc["registration"] == list(stamp[1])
                and valid_sample(doc["sample"], row["total_mib"])
            )

        prefix = "wildrig-" if wildrig else "gpu-"
        saved = records.read(registry.root, prefix + row["id"] + ".json", 1, match)
        if saved:
            return dict(saved[0]["sample"], at=saved[0]["at"])
    except (KeyError, OSError, ValueError, TypeError, RecursionError):
        pass
    return None


def single_nvidia(cards):
    """Return only an unambiguous NVIDIA sample. Older workers only queried nvidia-smi."""
    candidates = [card for card in cards if card.get("vendor", "NVIDIA") == "NVIDIA"]
    if len(candidates) != 1 or candidates[0].get("kind") == "integrated":
        return {}
    return candidates[0]


def readiness(device, profile, stopped=False):
    """Evaluate normalized hardware samples without waking a suspended GPU."""
    required = BUDGET[profile]
    readings = device.get("telemetry") or {}
    cards = readings.get("gpus", [])
    card = single_nvidia(cards)
    name = card.get("name")
    total = card.get("vram_total_mib")
    used = card.get("vram_used_mib")
    free = card.get("vram_free_mib")
    exact = free is not None
    if not exact and used is not None and total is not None:
        free = max(0, total - used)
    load = card.get("gpu_pct")
    temp = card.get("gpu_c")
    capability = card.get("compute_cap")

    def status(state, detail):
        return dict(
            id=device["id"],
            label=device["label"],
            gpu=name,
            profile=profile,
            state=state,
            detail=detail,
            total_mib=total,
            free_mib=free,
            exact=exact,
            required_mib=required,
            temperature=temp,
            load=load,
            capability=capability,
        )

    if device["state"] in ("disabled", "expired"):
        return status("paused", "The worker is paused or its registration has expired.")
    if device["state"] != "online":
        return status("offline", "No recent reading from this PC.")
    if not readings or not cards:
        return status("unknown", "This PC has no current GPU sensor readings.")
    if not card or name and not name.startswith("NVIDIA "):
        return status("unsupported", "This check supports one NVIDIA GPU per worker.")
    if not name or not total or free is None:
        return status("unknown", "Waiting for a GPU memory reading.")
    if profile == "Quantus" and capability and (capability != "6.1" or total != 6144):
        return status(
            "unsupported",
            "This offline CUDA test currently targets a 6 GiB Pascal GPU with compute capability 6.1.",
        )
    if capability and float(capability) < 6:
        return status("unsupported", "The test targets NVIDIA Pascal or newer GPUs.")
    if temp is not None and temp >= 65:
        return status("hot", "Wait for the GPU to cool below 65 °C.")
    if free < required:
        if total < required:
            return status("insufficient", "This card is smaller than the planning budget.")
        return status("insufficient", "Other workloads can hold video memory even at zero GPU use.")
    if not exact or not capability or temp is None or temp <= 0 or load is None or used is None:
        return status(
            "unknown",
            "Confirm driver free memory, CUDA capability, load and temperature before testing.",
        )
    if stopped or "gpu-copy" not in device["profiles"]:
        return status("paused", "Compute is stopped or this PC has no offline GPU test permission.")
    if device["busy"]:
        return status("busy", "Wait for the current Compute job to finish.")
    if load >= 20:
        return status("busy", "Wait for GPU load below 20%.")
    if profile == "Etchash":
        return status(
            "available",
            "Fits the planning budget. The growing dataset needs a fresh size check before use.",
        )
    return status(
        "available",
        "Enough headroom for a short offline CUDA test. Pool compatibility is unverified.",
    )


def snapshot(registry, devices, stopped):
    rows = []
    for device in devices:
        if device["kind"] != "pc":
            continue
        for profile in BUDGET:
            row = readiness(device, profile, stopped)
            if profile == "Quantus" and row["total_mib"]:
                row["sample"] = _last(registry, row)
                row["wildrig"] = _last(registry, row, wildrig=True)
            rows.append(row)
    return rows
