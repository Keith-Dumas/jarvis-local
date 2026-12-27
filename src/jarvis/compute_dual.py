"""Host-only permissions and public measurements for one optional GPU companion."""

import hashlib
import json
import re
import stat
import time

from . import compute_dedicated, compute_gpu
from . import compute_nodes as nodes

STATES = {
    "checking": "Checking GPU readiness.",
    "starting": "Waiting for the GPU pool.",
    "running": "GPU active. Check accepted shares for progress.",
    "completed": "GPU session finished. Check the pool for credit.",
    "stopped": "GPU stopped.",
}
REASONS = {
    "tls": "GPU pool certificate verification failed.",
    "temperature": "GPU temperature is outside the safe range.",
    "permit": "GPU permission changed or expired.",
    "sensor": "GPU readings are unavailable.",
    "connection": "The GPU pool connection was lost.",
    "protocol": "The GPU pool response was not recognized.",
    "login": "The GPU pool rejected the login.",
    "runtime": "The GPU process could not continue.",
    "load": "GPU load or available memory is outside the permitted range.",
    "binary": "The GPU program could not be verified.",
    "timeout": "The GPU worker timed out.",
    "stop": "GPU stopped by the operator.",
    "fee": "Unexpected GPU developer fee. The GPU stopped.",
    "unsupported": "This GPU or pool configuration is unsupported.",
}
TERMINAL = {"completed", "stopped", "failed"}
FIELDS = (
    "gpu",
    "gpu_state",
    "gpu_detail",
    "gpu_accepted",
    "gpu_rejected",
    "gpu_hashes_per_second",
    "gpu_temp_c",
)
_METRICS = ("accepted", "rejected", "hashes_per_second", "temp_c")


def _unique(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError
    return doc


def permission(root, credentials):
    """Bind the independent short trial grant to this exact device, role and pool key."""
    try:
        item, stamp, pool, _ = credentials
        name = item["id"]
        if "gpu-copy" not in item["profiles"]:
            raise ValueError
        folder = root / "dual"
        nodes.private(folder, True)
        path = folder / (name + ".json")
        revision = nodes.private(path)
        role = root / "dedicated" / (name + ".json")
        role_revision = nodes.private(role)
        if (
            stat.S_IMODE(path.lstat().st_mode) != 0o600
            or compute_dedicated.target(root, name) != item["target"]
        ):
            raise ValueError
        base = nodes.grant(root, item, stamp)["token"]
        grant = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if (
            type(grant) is not dict
            or set(grant) != {"binding", "expires", "token", "pool"}
            or type(grant["expires"]) is not int
            or not time.time() < grant["expires"] == pool["expires"]
            or grant["binding"] != compute_dedicated.binding(item, stamp, base)
            or grant["pool"] != hashlib.sha256(pool["token"].encode()).hexdigest()
            or type(grant["token"]) is not str
            or not re.fullmatch("[a-f0-9]{64}", grant["token"])
            or grant["token"] in (base, pool["token"])
            or nodes.private(path) != revision
            or nodes.private(role) != role_revision
        ):
            raise ValueError
        return grant["token"], revision, role_revision
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        raise ValueError(
            "A dedicated PC with a current CPU and GPU permission is required."
        ) from None


def readiness(telemetry):
    """Accept only a single compatible card with current, measured free memory."""
    card = compute_gpu.single_nvidia((telemetry or {}).get("gpus", []))
    name = card.get("name") or ""
    if (
        not name.startswith("NVIDIA ")
        or "GTX 1060" not in name
        or card.get("compute_cap") != "6.1"
        or card.get("vram_total_mib") != 6144
    ):
        return False, "Requires one NVIDIA GTX 1060 6 GiB with compute capability 6.1."
    if not 0 < (card.get("gpu_c") or 0) < 48:
        return False, "Wait for a GPU temperature reading below 48°C."
    if card.get("gpu_pct") is None or not 0 <= card["gpu_pct"] < 20:
        return False, "Wait for a GPU load reading below 20%."
    if (card.get("vram_free_mib") or 0) < 640:
        return False, "Requires at least 640 MiB of measured free GPU memory."
    return True, "Ready for a 15-minute POL trial with the CPU and GPU."


def _valid_metrics(row):
    rate, temp = row["hashes_per_second"], row["temp_c"]
    return (
        all(type(row[k]) is int and 0 <= row[k] <= 10**9 for k in ("accepted", "rejected"))
        and (rate is None or type(rate) in (int, float) and 0 < rate < 1e12)
        and (temp is None or type(temp) in (int, float) and 0 < temp <= 150)
    )


def validate(row, *, terminal=False):
    if (
        type(row) is not dict
        or set(row) != {"state", "reason", *_METRICS}
        or type(row["state"]) is not str
        or type(row["reason"]) is not str
        or row["state"] not in (*STATES, "failed")
        or terminal
        and row["state"] not in TERMINAL
        or row["reason"]
        and row["reason"] not in REASONS
        or row["state"] == "failed"
        and not row["reason"]
        or row["state"] == "stopped"
        and row["reason"] not in ("", "stop")
        or row["state"] not in ("failed", "stopped")
        and row["reason"]
        or not _valid_metrics(row)
    ):
        raise ValueError("Invalid GPU session response.")


def public(row):
    validate(row)
    state = row["state"]
    return {
        "gpu": True,
        "gpu_state": state,
        "gpu_detail": REASONS.get(row["reason"]) or STATES[state],
        **{"gpu_" + name: row[name] for name in _METRICS},
    }


def initial():
    return public(
        dict(
            state="checking", reason="", accepted=0, rejected=0, hashes_per_second=None, temp_c=None
        )
    )


def valid_receipt(doc):
    if doc["gpu"] is not True or doc["coin"] != "POL" or doc["minutes"] != 15:
        return False
    state, detail = doc["gpu_state"], doc["gpu_detail"]
    return (
        type(state) is str
        and state in TERMINAL
        and type(detail) is str
        and (
            state != "failed"
            and detail == STATES[state]
            or state == "stopped"
            and detail == REASONS["stop"]
            or state == "failed"
            and detail in REASONS.values()
        )
        and _valid_metrics({key: doc["gpu_" + key] for key in _METRICS})
    )
