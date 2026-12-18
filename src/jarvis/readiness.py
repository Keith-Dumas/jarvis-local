"""Bounded, read-only observation before a guarded model request.

Ollama can report completion before the previous runner's RAM has been released.
Readiness never unloads a model, retries inference, or replays a tool action.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic

from .routing import ModelRouter
from .runtime import memory_snapshot, runner_snapshot
from .streaming import Cancelled

WAIT_SECONDS = 25
POLL_SECONDS = 0.25
GIB = 1024**3


def choose_route(provider, cancel: Event, emit, **selection):
    """Return the current guarded route, briefly observing a feasible recovery.

    A wait needs both a feasible physical-RAM ceiling and an observed loaded
    runner allocation expiring within the wait window that could account for
    the missing CPU RAM. An installed model, free VRAM, an unknown expiry or a
    long-lived runner is not that evidence.
    """
    if cancel.is_set():
        raise Cancelled("Turn cancelled")
    router = ModelRouter()
    initial, error = None, None
    try:
        initial = router.choose(**selection)
    except ValueError as exc:
        error = exc
        # Invalid selection, missing models and malformed policies cannot recover
        # through observing RAM. Keep their original errors and fast behavior.
        if "available RAM" not in str(exc):
            raise
    if initial is not None and not initial.fallback:
        return initial, None

    memory = memory_snapshot()
    if memory["state"] != "observed":
        return _unavailable(initial, error, "Available RAM is unknown; readiness was not checked")
    total = memory["total_gib"]
    available = memory["available_gib"]
    try:
        feasible = router.choose(**selection, memory_gib=total)
    except ValueError:
        # In particular, a 36 GiB profile cannot become safe on a 32 GB laptop.
        if error is not None:
            raise error
        return initial, None
    if initial is not None and feasible.model == initial.model:
        return initial, None
    floor = feasible.minimum_memory_gib
    if floor is None:
        if error is not None:
            raise error
        return initial, None
    # The brief observation itself may already have caught the release.
    if available >= floor:
        return router.choose(**selection, memory_gib=available), None

    runners = runner_snapshot(provider)
    if runners["state"] != "observed":
        return _unavailable(
            initial, error, "Ollama runner state is unknown; readiness did not wait"
        )
    deadline = datetime.now(timezone.utc) + timedelta(seconds=WAIT_SECONDS)
    allocated, unknown_expiry = 0, False
    for item in runners["items"]:
        if item.get("size_bytes") is None or item.get("size_vram_bytes") is None:
            continue
        try:
            expiry = datetime.fromisoformat(item.get("expires_at") or "")
            if expiry.tzinfo is None:
                raise ValueError("Expiration timezone is unknown")
        except (TypeError, ValueError):
            unknown_expiry = True
            continue
        if expiry <= deadline:
            allocated += max(0, item["size_bytes"] - item["size_vram_bytes"]) / GIB
    if allocated < floor - available:
        if any(
            item.get("size_bytes") is None or item.get("size_vram_bytes") is None
            for item in runners["items"]
        ):
            return _unavailable(
                initial, error, "Ollama runner RAM allocation is unknown; readiness did not wait"
            )
        if unknown_expiry:
            return _unavailable(
                initial, error, "Ollama runner release time is unknown; readiness did not wait"
            )
        if error is not None:
            raise error
        return initial, None

    start = monotonic()
    reason = (
        f"Waiting up to {WAIT_SECONDS} seconds for {feasible.model}: "
        f"{floor} GiB available RAM required, {available:.1f} GiB observed. "
        "Ollama reports loaded CPU RAM expiring within the wait window that could cover the gap; "
        "JARVIS is only observing, not unloading models."
    )

    def status(state, detail):
        data = {
            "state": state,
            "reason": detail,
            "elapsed_seconds": round(min(WAIT_SECONDS, max(0, monotonic() - start)), 1),
            "timeout_seconds": WAIT_SECONDS,
            "requested_model": feasible.model,
        }
        emit({"type": "waiting", "phase": "model_readiness", **data})
        return data

    status("waiting", reason)
    while True:
        remaining = WAIT_SECONDS - (monotonic() - start)
        if remaining <= 0:
            break
        if cancel.wait(min(POLL_SECONDS, remaining)):
            raise Cancelled("Turn cancelled while waiting for model resources")
        memory = memory_snapshot()
        if memory["state"] != "observed":
            detail = "Available RAM became unknown while waiting; no model request was sent"
            status("unavailable", detail)
            raise ValueError(detail)
        available = memory["available_gib"]
        if available >= floor:
            if cancel.is_set():
                raise Cancelled("Turn cancelled while waiting for model resources")
            route = router.choose(**selection, memory_gib=available)
            detail = "RAM headroom is ready after a read-only resource wait"
            outcome = status("ready", detail)
            return replace(route, reason=route.reason + "; " + detail), outcome

    if cancel.is_set():
        raise Cancelled("Turn cancelled while waiting for model resources")
    # Use the latest observed RAM for the original policy. Auto can safely choose
    # a smaller route; manual selection retains its own guarded error.
    detail = (
        f"Readiness timed out after {WAIT_SECONDS} seconds; RAM headroom is still below {floor} GiB"
    )
    outcome = status("timed_out", detail)
    try:
        route = router.choose(**selection, memory_gib=available)
    except ValueError as exc:
        raise ValueError(detail + ". " + str(exc)) from exc
    return replace(route, reason=route.reason + "; " + detail), outcome


def _unavailable(initial, error, detail):
    if error is not None:
        raise ValueError(str(error) + ". " + detail) from error
    return replace(initial, reason=initial.reason + "; " + detail), None
