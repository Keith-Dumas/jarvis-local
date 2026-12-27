"""Saved chat preferences, token budgets and read-only model availability."""

from dataclasses import replace
from threading import Lock
from time import monotonic

from . import model_advisor, qwen4
from .model_tiers import TIERS
from .ollama import OllamaClient
from .routing import MODEL_POLICIES, QWEN_POLICIES, installed_name
from .runtime import gpu_snapshot, memory_snapshot, public_provider_error

CONTEXT_TOKEN_MIN = 1024
CONTEXT_TOKEN_MAX = 131072
RESPONSE_TOKEN_MIN = 128
RESPONSE_TOKEN_MAX = 32768

TOKEN_RECOMMENDATIONS = (
    {
        "id": "entry",
        "label": "Entry-level · up to 8 GiB RAM",
        "context_tokens": 4096,
        "response_tokens": 512,
    },
    {
        "id": "everyday",
        "label": "Everyday · 8–16 GiB RAM",
        "context_tokens": 8192,
        "response_tokens": 1024,
    },
    {
        "id": "roomy",
        "label": "Roomy · 16–32 GiB RAM",
        "context_tokens": 16384,
        "response_tokens": 2048,
    },
    {
        "id": "high-memory",
        "label": "High-memory · 32+ GiB RAM",
        "context_tokens": 32768,
        "response_tokens": 4096,
    },
)


def read_policy(db):
    with db.connect() as connection:
        row = connection.execute(
            "SELECT value FROM app_settings WHERE name='chat_model_policy'"
        ).fetchone()
    return row[0] if row and row[0] in MODEL_POLICIES else "classic"


def save_policy(db, policy):
    if not isinstance(policy, str) or policy not in MODEL_POLICIES:
        raise ValueError("Choose a model policy listed in Settings")
    with db.connect() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO app_settings (name,value) VALUES ('chat_model_policy',?)",
            (policy,),
        )


def validate_token_budget(context_tokens, response_tokens, *, native=False):
    ceiling = qwen4.MAX_CONTEXT if native else CONTEXT_TOKEN_MAX
    reply_max = qwen4.QWEN_REPLY_MAX if native else RESPONSE_TOKEN_MAX
    if type(context_tokens) is not int or not CONTEXT_TOKEN_MIN <= context_tokens <= ceiling:
        raise ValueError(f"Context tokens must be an integer from {CONTEXT_TOKEN_MIN} to {ceiling}")
    if type(response_tokens) is not int or not RESPONSE_TOKEN_MIN <= response_tokens <= reply_max:
        raise ValueError(
            f"Response tokens must be an integer from {RESPONSE_TOKEN_MIN} to {reply_max}"
        )
    if response_tokens >= context_tokens:
        raise ValueError("Response tokens must be lower than context tokens")
    return {"context_tokens": context_tokens, "response_tokens": response_tokens}


def _budget_values(db):
    with db.connect() as connection:
        return dict(
            connection.execute(
                "SELECT name,value FROM app_settings WHERE name IN "
                "('context_tokens','response_tokens','qwen4_context_tokens','qwen4_response_tokens')"
            )
        )


def read_token_budget(db, context_default, response_default, *, native=False):
    return _resolve_budget(_budget_values(db), context_default, response_default, native=native)


def _resolve_budget(values, context_default, response_default, *, native=False):
    if native and "qwen4_context_tokens" in values and "qwen4_response_tokens" in values:
        try:
            return validate_token_budget(
                int(values["qwen4_context_tokens"]),
                int(values["qwen4_response_tokens"]),
                native=True,
            )
        except ValueError:
            pass  # An invalid override falls back to the shared allocation.
    try:
        context_tokens = int(values.get("context_tokens", context_default))
        response_tokens = int(values.get("response_tokens", response_default))
        return validate_token_budget(context_tokens, response_tokens)
    except (TypeError, ValueError):
        if not values:
            raise
        # Keep Settings reachable if an older or interrupted installation saved bad values.
        return validate_token_budget(context_default, response_default)


def save_token_budget(db, context_tokens, response_tokens, *, native=False):
    prefix = "qwen4_" if native else ""
    budget = validate_token_budget(context_tokens, response_tokens, native=native)
    with db.connect() as connection:
        connection.executemany(
            "INSERT INTO app_settings(name,value) VALUES (?,?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value",
            (
                (prefix + "context_tokens", str(context_tokens)),
                (prefix + "response_tokens", str(response_tokens)),
            ),
        )
    return budget


def context_characters(budget, defaults):
    context_tokens = budget["context_tokens"]
    response_tokens = budget["response_tokens"]
    default_context_tokens, default_context_chars = defaults
    return max(
        1,
        min(
            round(default_context_chars * context_tokens / max(1, default_context_tokens)),
            3 * (context_tokens - response_tokens),
        ),
    )


def prompt_limit(budget, defaults):
    # Bound the initial user message to leave room for the system, evidence
    # and at least one complete tool exchange. Older budgets keep their cap.
    chars = context_characters(budget, defaults)
    return min(
        budget["context_tokens"] if budget["context_tokens"] > qwen4.STANDARD_CONTEXT else 8000,
        chars // 2,
    )


def native_default(agent, policy):
    if agent.settings.auto_route:
        return policy in QWEN_POLICIES
    return bool(qwen4.canonical_model(agent.settings.chat_model))


def validate_think(think, agent, policy, model, budget):
    if type(think) is not bool:
        raise ValueError("Think must be true or false.")
    if not think:
        return
    native = qwen4.canonical_model(model) if model else native_default(agent, policy)
    if not native:
        raise ValueError("Select a local Qwen 4 model to use Think.")
    if budget["response_tokens"] < qwen4.MIN_REASONING_REPLY:
        raise ValueError(
            f"Set the Qwen reply limit to at least {qwen4.MIN_REASONING_REPLY} tokens to use Think."
        )


def token_limits():
    """One source for both the quick editor and the full settings screen."""
    return {
        "context_min": CONTEXT_TOKEN_MIN,
        "context_max": CONTEXT_TOKEN_MAX,
        "response_min": RESPONSE_TOKEN_MIN,
        "response_max": RESPONSE_TOKEN_MAX,
        "qwen4_response_max": qwen4.QWEN_REPLY_MAX,
        "qwen4_fit_above": qwen4.AUTO_FIT_ABOVE,
    }


def token_profiles(agent, policy):
    # Both profiles must reflect the same saved state even if another tab
    # changes the shared default during a status refresh.
    values = _budget_values(agent.database)
    shared = _resolve_budget(values, agent.token_budget_defaults[0], agent.response_default)
    native = _resolve_budget(
        values, shared["context_tokens"], shared["response_tokens"], native=True
    )
    return {
        "token_budget": shared,
        "qwen4_budget": native,
        "native_default": native_default(agent, policy),
        "prompt_limits": {
            "shared": prompt_limit(shared, agent.token_budget_defaults),
            "qwen4": prompt_limit(native, agent.token_budget_defaults),
        },
    }


def apply_token_budget(agent, budget, defaults):
    context_tokens = budget["context_tokens"]
    response_tokens = budget["response_tokens"]
    context_chars = context_characters(budget, defaults)
    agent.settings = replace(
        agent.settings,
        context_tokens=context_tokens,
        response_tokens=response_tokens,
        context_chars=context_chars,
    )
    if isinstance(agent.ollama, OllamaClient):
        agent.ollama.context_tokens = context_tokens
        agent.ollama.response_tokens = response_tokens


def _token_recommendation(memory_gib, vram_gib):
    if memory_gib is None:
        return None
    if memory_gib < 8:
        index = 0
    elif memory_gib < 16:
        index = 1
    elif memory_gib < 32:
        index = 2
    else:
        index = 3
    if vram_gib is not None and vram_gib < 8:
        index = min(index, 2)
    return TOKEN_RECOMMENDATIONS[index]["id"]


def _available(agent):
    provider = agent.ollama
    if isinstance(provider, OllamaClient):
        provider = provider.observer()
        provider.base_url = agent.settings.ollama_url.rstrip("/")
    try:
        return provider.models(), None
    except Exception as exc:
        native = qwen4.installed_models() if isinstance(provider, OllamaClient) else []
        return native, public_provider_error(exc)


class DisplayInventory:
    """One web app's short-lived observations, never input to inference or admission checks."""

    def __init__(self):
        self._models_lock = Lock()
        self._gpu_lock = Lock()
        self._provider = self._url = self._gpu = None
        self._names, self._error = (), None
        self._models_at = self._gpu_at = float("-inf")

    def models(self, agent, *, refresh=False):
        provider = agent.ollama
        if not isinstance(provider, OllamaClient):
            return _available(agent)
        url = agent.settings.ollama_url
        started = monotonic()
        # Concurrent callers share the answer, including concurrent manual refreshes.
        # Never acquire the chat or model lease locks during the network request.
        with self._models_lock:
            if (
                self._provider is not provider
                or self._url != url
                or (refresh and self._models_at < started)
                or monotonic() - self._models_at >= (0.5 if self._error else 2.0)
            ):
                names, error = _available(agent)
                self._provider, self._url = provider, url
                self._names = tuple(n for n in names if not qwen4.canonical_model(n))
                self._error = error
                self._models_at = monotonic()
                return list(names), error
            # The native installation can change independently of Ollama.
            names, error = self._names, self._error
        return [*names, *qwen4.installed_models()], error

    def gpu(self, *, refresh=False):
        started = monotonic()
        with self._gpu_lock:
            if (refresh and self._gpu_at < started) or monotonic() - self._gpu_at >= 1.0:
                self._gpu = gpu_snapshot()
                self._gpu_at = monotonic()
            return self._gpu


def snapshot(agent, *, gpu=None, inventory=None, refresh=False):
    installed, error = (
        inventory.models(agent, refresh=refresh) if inventory is not None else _available(agent)
    )
    memory = memory_snapshot()
    available = memory["available_gib"] or 0
    if gpu is None:
        gpu = inventory.gpu(refresh=refresh) if inventory is not None else gpu_snapshot()
    devices = [
        {
            "name": device["name"],
            "vram_gib": round(device["total_vram_bytes"] / 1024**3, 1),
        }
        for device in gpu["devices"]
    ]
    vram_gib = sum(device["vram_gib"] for device in devices) if devices else None
    profiles = []
    for tier, profile in TIERS.items():
        found = installed_name(profile["model"], installed)
        profiles.append(
            {
                "id": tier,
                **profile,
                "installed": bool(found),
                "ram_ready": available >= profile["minimum_ram_gib"],
                "capacity_feasible": memory["total_gib"] >= profile["minimum_ram_gib"]
                if memory["total_gib"] is not None
                else None,
            }
        )
    policy = read_policy(agent.database)
    budgets = token_profiles(agent, policy)
    context_estimate = qwen4.context_capacity(memory, gpu)
    # The parked runner already owns some of the GPU memory counted as used.
    # Credit only its actual window, never an unused part of the saved ceiling.
    # This display estimate does not change admission checks for a new load.
    idle = agent.warm.snapshot() if agent.warm else None
    if (
        idle
        and idle["idle_seconds_left"] > 0
        and idle["name"] in installed
        and qwen4.canonical_model(idle["name"])
    ):
        resident = min(idle["context_tokens"], budgets["qwen4_budget"]["context_tokens"])
        context_estimate = max(context_estimate, resident)
    return {
        "policy": policy,
        **budgets,
        "policies": MODEL_POLICIES,
        "profiles": profiles,
        "advisor": model_advisor.recommend(
            memory, gpu, installed, policy, idle, provider_error=bool(error)
        ),
        "models": installed,
        "available_memory_gib": round(available, 1),
        "total_memory_gib": memory["total_gib"],
        "memory": memory,
        "hardware": {
            "total_memory_gib": memory["total_gib"],
            "available_memory_gib": memory["available_gib"],
            "gpus": devices,
            "gpu_state": gpu["state"],
        },
        "qwen4_context_max": context_estimate,
        "qwen4_limit": qwen4.MAX_CONTEXT,
        "qwen4_windows": qwen4.LONG_WINDOWS,
        "token_limits": token_limits(),
        "token_recommendations": TOKEN_RECOMMENDATIONS,
        "recommended_tokens": _token_recommendation(memory["total_gib"], vram_gib),
        "context_tokens": budgets["token_budget"]["context_tokens"],
        "automatic_routing_enabled": agent.settings.auto_route,
        "ollama_error": error,
    }
