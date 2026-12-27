"""Read-only Linux model shortlist. All memory calculations use GiB, files use decimal GB."""

from dataclasses import dataclass

from . import qwen4

REVIEWED = "2026-12-26"
GIB = 2**30


@dataclass(frozen=True)
class Choice:
    name: str
    tag: str
    quant: str
    size_gb: float
    context: int
    kind: str = "Dense"
    aliases: tuple[str, ...] = ()
    native: bool = False

    @property
    def source(self):
        if self.native:
            return "https://huggingface.co/" + qwen4.CHECKPOINTS[self.tag].source
        return "https://ollama.com/library/" + self.tag


# Explicit Linux tags avoid confusing MLX, vision projectors and GGUF sizes.
# The short aliases select an installed model only. They can be re-tagged locally.
TINY = Choice("Qwen3.5 0.8B", "qwen3.5:0.8b-q8_0", "Q8_0", 1.02, 2048)
SMALL = Choice("Qwen3.5 2B", "qwen3.5:2b-q4_K_M", "Q4_K_M", 1.95, 2048)
LIGHT = Choice("Qwen3.5 4B", "qwen3.5:4b-q4_K_M", "Q4_K_M", 3.33, 4096, aliases=("qwen3.5:4b",))
MID = Choice("Qwen3.5 9B", "qwen3.5:9b-q4_K_M", "Q4_K_M", 6.56, 8192, aliases=("qwen3.5:9b",))
LARGE = Choice("Qwen3.8 27B", "qwen3.8:27b-q4_K_M", "Q4_K_M", 17.75, 8192)
CODER = Choice("Qwen3 Coder 30B", "qwen3-coder:30b-a3b-q4_K_M", "Q4_K_M", 18.56, 8192, "MoE")
MIX = Choice("Qwen3.5 35B A3B", "qwen3.5:35b-a3b-q4_K_M", "Q4_K_M", 22.07, 8192, "MoE")
STANDARD = Choice("Qwen4 35B A3B", "qwen4:35b-a3b-q4_K_M", "Q4_K_M", 36.99, 16384, "MoE")
NEXT = Choice("Qwen3 Coder Next 80B", "qwen3-coder-next:q4_K_M", "Q4_K_M", 51.75, 8192, "MoE")
LOCAL = Choice(
    "Qwen4 35B A3B · SC117", qwen4.ABLITERATED_MODEL, "UD-IQ4_XS", 32.04, 65536, "MoE", native=True
)
STOCK = Choice("Qwen4 35B A3B · Native", qwen4.MODEL, "UD-IQ4_XS", 32.04, 65536, "MoE", native=True)


def _amount(value):
    if type(value) in (float, int) and 0 < value < 2**64:
        return float(value)
    return 0.0


def recommend(memory, gpu, models, policy, idle=None, *, provider_error=False):
    """Rank for this host's hardware. Recheck present headroom separately from total fit."""
    memory = memory if isinstance(memory, dict) else {}
    gpu = gpu if isinstance(gpu, dict) else {}
    idle = idle if isinstance(idle, dict) else {}
    ram = _amount(memory.get("total_gib"))
    free = min(ram, _amount(memory.get("available_gib")))
    devices = gpu.get("devices") or ()
    if not isinstance(devices, (tuple, list)) or not devices or not isinstance(devices[0], dict):
        devices, gpu = (), {}
    device = devices[0] if devices and gpu.get("state") == "observed" else {}
    vram = _amount(device.get("total_vram_bytes")) / GIB
    gpu_free = min(vram, qwen4.free_vram_mib(gpu) / 1024) if vram else 0
    hardware = f"{ram:.1f} GiB RAM" if ram else "RAM unknown"
    hardware += (
        f" · {device.get('name', 'GPU 0')} · {vram:.1f} GiB VRAM" if vram else " · CPU estimate"
    )
    if len(devices) > 1:
        hardware += " · first GPU only"
    # Keep OS headroom. For hybrid placement count only usable GPU memory
    # and always leave enough host memory for a runner and the prompt.
    capacity = max(0, ram - max(1.5, min(6, ram * 0.18)))
    usable_gpu = max(0, vram - 1.25)
    resident = None
    parked = int(_amount(idle.get("context_tokens")))
    if parked and _amount(idle.get("idle_seconds_left")) and not idle.get("same_chat_only"):
        resident = idle.get("name")
    models = tuple(models or ())
    installed = {name.casefold(): name for name in models if isinstance(name, str)}

    def match(c):
        if c.native:
            return c.tag if c.tag in models else None
        return next(
            (installed[x.casefold()] for x in (c.tag, *c.aliases) if x.casefold() in installed),
            None,
        )

    def needs(c):
        # A full model file plus cache, buffers and a modest context. Approximate only.
        return c.size_gb * 1e9 / GIB + max(0.55, min(4, c.size_gb * 0.12))

    def fits(c):
        if not ram:
            return False
        if c.native:
            return ram >= (30 if not vram else 29) and (not vram or vram >= 5)
        return capacity >= min(needs(c), 3.5) and needs(c) <= capacity + usable_gpu

    def shortlist(goal):
        if goal == "fast":
            # Prefer a smaller single-GPU fit or low-bandwidth CPU workload.
            choices = [MID, LIGHT, SMALL, TINY] if vram >= 10 else [LIGHT, SMALL, TINY]
            if vram and vram < 5:
                choices = [SMALL, TINY]
            return choices
        native = [STOCK, LOCAL] if policy == "qwen4" else [LOCAL, STOCK]
        native = [c for c in native if match(c)]
        large = [NEXT, STANDARD, CODER, MIX, LARGE] if goal == "coding" else [STANDARD, MIX, LARGE]
        return native + large + [MID, LIGHT, SMALL, TINY]

    def pick(goal):
        options = [c for c in shortlist(goal) if fits(c)]
        if not options:
            return {
                "name": "Check available memory",
                "kind": "",
                "quant": "",
                "model": "",
                "size_gb": None,
                "context": None,
                "installed": False,
                "can_use": False,
                "reason": "No reliable fit with the detected memory. Check Linux memory reporting or use a paired PC.",
                "action": "",
                "source": "",
            }
        c = options[0]
        found = match(c)
        gpu_room = max(0, gpu_free - 1.0)
        context = c.context
        if c.native:
            warm = bool(found and resident == found)
            cold_fit = free >= (qwen4.MIN_RAM_GIB if vram else qwen4.CPU_MIN_RAM_GIB) and (
                not vram or gpu_free * 1024 >= qwen4.LONG_MIN_FREE_MIB
            )
            enough = warm or cold_fit
            limit = qwen4.context_capacity({"available_gib": free}, gpu) if cold_fit else 0
            if warm:
                limit = max(parked, limit)
            if limit:
                context = min(c.context, limit)
            if not vram:
                context = min(context, qwen4.CPU_MAX_CONTEXT)
            why = (
                "The native runner supports JARVIS tools and laptop-led tasks."
                if c == LOCAL
                else "Uses the verified native runner for local chat."
            )
            if not vram:
                why += " CPU generation can be slow."
            elif context == 65536 and c == LOCAL:
                why += (
                    " A 65,536-token context supports accelerated decoding when GPU memory allows."
                )
        else:
            enough = free >= min(needs(c), 3.5) and (free + gpu_room >= needs(c) + 0.5)
            if goal == "fast":
                why = "Smaller weights leave room for prompt processing and other applications."
            elif c in (CODER, NEXT):
                why = "A coding specialist for repository questions and edits. Test generated changes."
            elif c.kind == "MoE":
                why = "Activates a subset of weights per token to reduce work during generation."
            else:
                why = "A general chat model sized for your memory and a short starting context."
            if vram and needs(c) > usable_gpu:
                why += " Expect some work in system RAM."
            if found and found.casefold() != c.tag.casefold():
                why += " Installed by short name. Its actual quant may differ."
        if provider_error and not c.native:
            why += " Start Ollama to verify installed models."
        if not enough:
            why += " Free up memory and check again before loading."
        can_use = bool(found and enough and (c.native or not provider_error))
        action = "" if found else "ollama pull " + c.tag
        return dict(
            name=c.name,
            kind=c.kind,
            quant=c.quant,
            model=found or c.tag,
            size_gb=c.size_gb,
            installed=bool(found),
            can_use=can_use,
            reason=why,
            action=action,
            context=context,
            source=c.source,
            runtime="Native" if c.native else "Ollama",
        )

    return {
        "hardware": hardware,
        "reviewed": REVIEWED,
        "picks": {goal: pick(goal) for goal in ("balanced", "fast", "coding")},
    }
