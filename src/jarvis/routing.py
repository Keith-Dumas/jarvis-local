from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from . import qwen4
from .model_tiers import TIERS

MODELS = ("qwen3.5:4b", "qwen3.5:9b", "qwen3-coder:30b", "qwen3:30b")
QWEN_POLICIES = {"qwen4": qwen4.MODEL, "qwen4_abliterated": qwen4.ABLITERATED_MODEL}
MODEL_POLICIES = {
    "qwen4": "Qwen 4",
    "qwen4_abliterated": "Qwen 4 · Less restrictive",
    "classic": "Classic",
    "adaptive": "Adaptive",
    "fast": "Fast",
    "balanced": "Balanced",
    "heavy": "Heavy",
}


def minimum_memory_gib(model):
    if qwen4.canonical_model(model):
        return qwen4.MIN_RAM_GIB
    for profile in TIERS.values():
        if model in {profile["model"], profile["base"]}:
            return profile["minimum_ram_gib"]
    # Existing conservative floors for unmeasured legacy model routes.
    return 22 if ":30b" in model else 9 if ":9b" in model else 5


def available_memory_gib() -> float:
    try:
        match = re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())
        return int(match[1]) / 1024**2 if match else 0
    except OSError:
        return 0


def installed_name(model: str, installed: list[str]) -> str | None:
    canonical = model if ":" in model else model + ":latest"
    return next((name for name in installed if name == canonical or name == model), None)


@dataclass(frozen=True)
class Route:
    model: str
    requested: str
    reason: str
    fallback: bool = False
    policy: str = "classic"
    available_memory_gib: float | None = None
    minimum_memory_gib: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class ModelRouter:
    def choose(
        self,
        prompt: str,
        installed: list[str],
        default: str,
        override: str | None = None,
        auto: bool = True,
        memory_gib: float | None = None,
        previous: str = "",
        policy: str = "classic",
    ) -> Route:
        if policy not in MODEL_POLICIES:
            raise ValueError("Invalid model preference")
        memory = available_memory_gib() if memory_gib is None else memory_gib
        qwen_preferred = auto and policy in QWEN_POLICIES and not override
        if override or not auto or qwen_preferred:
            requested = QWEN_POLICIES[policy] if qwen_preferred else override or default
            selected = installed_name(requested, installed)
            if not selected:
                if qwen4.canonical_model(requested):
                    raise ValueError(
                        "The optional Qwen 4 GGUF download and local runner must finish installation first"
                    )
                raise ValueError(
                    f"Model {requested!r} is not installed. Run: ollama pull {requested}"
                )
            # Guard new aliases/Q8 profiles; retain legacy manual override behavior.
            guarded = (
                bool(qwen4.canonical_model(selected))
                or selected in {p["model"] for p in TIERS.values()}
                or selected
                in {
                    TIERS["balanced"]["base"],
                    TIERS["heavy"]["base"],
                }
            )
            floor = minimum_memory_gib(selected)
            if guarded and memory < floor:
                raise ValueError(
                    f"{selected} needs at least {floor} GiB available RAM for its profile; "
                    f"{memory:.1f} GiB is available. Choose a smaller model or free RAM."
                )
            return Route(
                selected,
                requested,
                f"{MODEL_POLICIES[policy]} is your default model"
                if qwen_preferred
                else "Manual model selection",
                False,
                policy,
                memory,
                floor if guarded else None,
            )
        # Short follow-ups inherit topic hints from the preceding user turn.
        followup = policy == "classic" or re.fullmatch(
            r"\s*(continue|go on|keep going|tell me more|more|why|how|yes|no|okay|ok|what next)[.!?]*\s*",
            prompt.lower(),
        )
        text = prompt.lower() + (" " + previous.lower() if len(prompt) < 100 and followup else "")
        if (
            re.search(
                r"\b(code|coding|python|javascript|typescript|debug|bug|traceback|refactor|pytest|sql|implement|function)\b",
                text,
            )
            or "```" in text
        ):
            requested, reason = MODELS[2], "Programming task"
        elif (
            re.search(
                r"\b(prove|proof|reasoning|tradeoffs|trade-offs|architecture|analyze|analyse|in depth|step by step|compare)\b",
                text,
            )
            or len(prompt) > 1800
        ):
            requested, reason = MODELS[3], "Detailed analysis or reasoning"
        elif len(prompt) < 100 and re.search(
            r"\b(hi|hello|hey|thanks|time|date|list|quick)\b", text
        ):
            requested, reason = MODELS[0], "Brief request"
        else:
            requested, reason = default, "General conversation"
        if policy in TIERS:
            requested = TIERS[policy]["model"]
            reason = MODEL_POLICIES[policy] + " profile preference"
        elif policy == "adaptive":
            if requested == MODELS[0] and reason == "Brief request":
                requested = TIERS["fast"]["model"]
            elif requested == MODELS[3] and reason == "Detailed analysis or reasoning":
                requested = TIERS["heavy"]["model"]
            elif reason != "Programming task":
                requested = TIERS["balanced"]["model"]
            reason = "Adaptive · " + reason
        if policy == "classic":
            candidates = [requested, default, MODELS[0], MODELS[1]]
        else:
            # Never escalate a fixed smaller profile to a larger model.
            level = (
                policy
                if policy in TIERS
                else (
                    "fast"
                    if requested == TIERS["fast"]["model"]
                    else "balanced"
                    if requested in {TIERS["balanced"]["model"], MODELS[2]}
                    else "heavy"
                )
            )
            order = ["fast", "balanced", "heavy"]
            tiers = list(reversed(order[: order.index(level) + 1]))
            candidates = [requested]
            for tier in tiers:
                candidates.extend([TIERS[tier]["model"], TIERS[tier]["base"]])
                if tier == "balanced":
                    candidates.append(MODELS[1])
            candidates.append(MODELS[0])
        candidates = list(dict.fromkeys(candidates))
        for candidate in candidates:
            name = installed_name(candidate, installed)
            if not name:
                continue
            # Conservative operational floors, not measured model RAM requirements.
            floor = minimum_memory_gib(name)
            if memory < floor:
                continue
            fallback = candidate != requested
            if fallback:
                reason += f"; preferred model unavailable or below RAM headroom threshold ({memory:.1f} GiB available)"
            return Route(name, requested, reason, fallback, policy, memory, floor)
        raise ValueError(
            "No installed route has enough available RAM. Close other model workloads or choose an installed model manually."
        )
