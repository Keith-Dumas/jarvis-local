"""Advisory, local-only token sizing. Never allocate a context to measure one."""

from __future__ import annotations

import math
import os
from pathlib import Path

from . import model_controls, ollama_capacity, qwen4
from .runtime import gpu_snapshot, memory_snapshot

GIB = 1 << 30


def _cgroup_available():
    """Account for a lower systemd/container hard limit, including parent slices."""
    try:
        line = next(
            x for x in Path("/proc/self/cgroup").read_text().splitlines() if x.startswith("0::/")
        )
        parts = line[4:].split("/")
        if ".." in parts or len(parts) > 32:
            return None
        current = Path("/sys/fs/cgroup")
        remaining = []
        for part in parts:
            current /= part
            if not (current / "memory.max").exists():
                continue
            limit = (current / "memory.max").read_text().strip()
            if limit.isdecimal():
                used = int((current / "memory.current").read_text())
                remaining.append(max(0, int(limit) - used))
        return min(remaining, default=None)
    except (OSError, StopIteration, ValueError):
        return None


def _kv_cost(meta):
    """Bytes per cached token for an FP16 key and value, one sequence."""
    layers, heads, kv = (meta.get(k) for k in ("block_count", "head_count", "kv_heads"))
    if not all(type(n) is int and 0 < n <= 65536 for n in (layers, heads, kv)) or kv > heads:
        return None
    width = meta.get("embedding_length")
    dim = width // heads if width and width % heads == 0 else None
    key = meta.get("key_length") or dim
    value = meta.get("value_length") or dim
    if not all(type(n) is int and 0 < n <= 65536 for n in (key, value)):
        return None
    # Only recognize the interval on known recurrent/attention hybrids.
    # Treat sliding-window layers as full attention for a conservative estimate.
    stride = meta.get("full_attention_interval")
    if meta.get("architecture") in {"qwen35", "qwen35moe", "qwen3next"} and stride:
        if not 1 <= stride <= layers:
            return None
        layers = math.ceil(layers / stride)
    return layers * kv * (key + value) * 2


def _hardware():
    ram = memory_snapshot()
    gpu = gpu_snapshot()
    available = ram.get("available_bytes")
    bound = _cgroup_available()
    if available is not None and bound is not None:
        available = min(bound, available)
    info = dict(
        threads=len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else os.cpu_count(),
        total_ram_bytes=ram["total_bytes"],
        available_ram_bytes=available,
        limited=bound is not None and available is not None and bound < ram["available_bytes"],
        gpus=[
            dict(
                name=device["name"],
                total_bytes=device["total_vram_bytes"],
                free_bytes=(
                    device["total_vram_bytes"] - device["used_vram_bytes"]
                    if device.get("used_vram_bytes") is not None
                    else None
                ),
            )
            for device in gpu["devices"]
        ],
        gpu_state=gpu.get("state"),
    )
    return info, gpu


def estimate(meta, hardware, gpu, *, native=False):
    """Keep RAM and VRAM separate. Report no estimate when evidence is incomplete."""
    raw_max = meta.get("context_length")
    app_max = qwen4.MAX_CONTEXT if native else model_controls.CONTEXT_TOKEN_MAX
    ceiling = min(raw_max, app_max) if raw_max else app_max
    free = hardware["available_ram_bytes"]
    loaded = meta.get("loaded_context")
    reason = None
    kv = None
    estimate = None
    reserve = 0
    if meta.get("embedding_only"):
        reason = "This model indexes text. Choose a chat model to size replies."
        loaded = None
    elif free is None or not hardware.get("total_ram_bytes"):
        reason = "Available system memory could not be measured."
    elif native:
        minimum = qwen4.MIN_RAM_GIB if gpu.get("state") == "observed" else qwen4.CPU_MIN_RAM_GIB
        if free < minimum * GIB:
            reason = f"A fresh native load needs at least {minimum} GiB of available RAM."
        else:
            estimate = min(ceiling, qwen4.context_capacity({"available_gib": free / GIB}, gpu))
    elif not raw_max:
        reason = "This model does not report a context limit."
    elif not (kv := _kv_cost(meta)):
        reason = "The model does not report enough attention dimensions for a memory estimate."
    else:
        # One local request. Reserve OS headroom plus runtime/scratch memory.
        # Never add VRAM to system memory, or count another device as local RAM.
        size = meta["size_bytes"]
        reserve = max(2 * GIB, hardware["total_ram_bytes"] // 8) + max(GIB, size // 10)
        available = max(0, free - size - reserve)
        tokens = min(ceiling, available // kv)
        if tokens >= model_controls.CONTEXT_TOKEN_MIN:
            estimate = 1 << (tokens.bit_length() - 1)
        else:
            reason = "Not enough free RAM for a conservative fresh load. A split across CPU and GPU may fit."
    # Loaded is a direct observation, not evidence that a full prompt has run.
    # Keep that value separate from the fresh-load estimate, even if it is larger.
    context = max(estimate or 0, min(loaded or 0, ceiling))
    proposal = None
    if context >= model_controls.CONTEXT_TOKEN_MIN:
        reply = min(model_controls.RESPONSE_TOKEN_MAX, context // 4)
        proposal = model_controls.validate_token_budget(context, reply, native=native)
    return dict(
        model=meta["name"],
        provider="native" if native else "ollama",
        scope="qwen4" if native else "shared",
        hardware=hardware,
        model_limit=raw_max,
        app_limit=app_max,
        fresh_context=estimate,
        loaded_context=loaded,
        proposal=proposal,
        reason=reason,
        size_bytes=meta["size_bytes"],
        quantization=meta["quantization"],
        cache_bytes_per_token=kv,
        reserve_bytes=reserve,
    )


def check(app, model):
    if not isinstance(model, str) or not model or len(model) > 200:
        raise ValueError("Select an installed local model.")
    native = qwen4.canonical_model(model)
    if native:
        if not qwen4.assets(native):
            raise ValueError("This native model is not installed.")
        idle = app.warm.snapshot() or {}
        checkpoint = qwen4.CHECKPOINTS[native]
        meta = dict(
            name=native,
            size_bytes=sum(size for size, _ in checkpoint.shards),
            context_length=qwen4.MAX_CONTEXT,
            quantization=qwen4.QUANT,
            loaded_context=idle.get("context_tokens") if idle.get("name") == native else None,
        )
    else:
        meta = ollama_capacity.inspect_model(app.agent, model)
    hardware, gpu = _hardware()
    return estimate(meta, hardware, gpu, native=bool(native))
