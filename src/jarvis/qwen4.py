"""On-demand text inference with the verified Qwen4 GGUF and a private llama.cpp socket."""

import http.client
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import warm_runner
from .runtime import gpu_snapshot, memory_snapshot
from .streaming import Cancelled, MessageAccumulator, StreamError

MODEL = "jarvis-qwen4:latest"
ABLITERATED_MODEL = "jarvis-qwen4-abliterated:latest"
REASONING_BUDGET = 320
HIGH_REASONING_BUDGET = 1024
# A coordinator can still require a full verification pass while the native
# model uses shorter reasoning on small, ordinary requests.
MIN_REASONING_REPLY = 2 * REASONING_BUDGET
MIN_NATIVE_REASONING_REPLY = 64
MIN_RAM_GIB = 20
MAX_CONTEXT = 1048576
QWEN_REPLY_MAX = 65536
AUTO_FIT_ABOVE = 32768
STANDARD_CONTEXT = 32768
LONG_WINDOWS = ((131072, 30), (262144, 32), (524288, 34), (MAX_CONTEXT, 38))
LONG_MIN_FREE_MIB = 5000
CPU_MAX_CONTEXT = 16384
CPU_MIN_RAM_GIB = 24
MTP_MAX_CONTEXT = 16384
MTP_MIN_FREE_MIB = 5600
LARGE_BATCH_MIN_RAM_GIB = 38
CPU_SCOPE = [
    "/usr/bin/systemd-run",
    "--user",
    "--scope",
    "--quiet",
    "--property=MemoryMax=23G",
    "--property=MemorySwapMax=0",
    "--property=CPUQuota=500%",
    "--",
]
QUANT = "UD-IQ4_XS"
REVISION = "85a51187d937d87d799be9a10fa30732ee31432c"
SHARDS = (
    (20516282464, "513d029c8c267ee07c9d6742dd9958629bb73d4046604524ce3a6734b813120c"),
    (11520258240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
)


@dataclass(frozen=True)
class Checkpoint:
    source: str
    revision: str
    folder: str
    stem: str
    shards: tuple[tuple[int, str], ...]


CHECKPOINTS = {
    MODEL: Checkpoint(
        "unsloth/Qwen4-35B-A3B-GGUF", REVISION, QUANT, f"Qwen4-35B-A3B-{QUANT}", SHARDS
    ),
    ABLITERATED_MODEL: Checkpoint(
        "SC117/Qwen4-35B-A3B-abliterated-UD-GGUF",
        "4506910f25535c114bb2139213518677e6c1335e",
        "UD-IQ4_XS-abliterated",
        f"Qwen4-35B-A3B-abliterated-{QUANT}",
        (
            (20516282464, "7cfc30e5159a67346061c2084cf4e65f068b2b0ad17c12f255903767acdf317f"),
            SHARDS[1],
        ),
    ),
}


def canonical_model(model):
    if isinstance(model, str):
        alias = model if ":" in model else model + ":latest"
        if alias in CHECKPOINTS:
            return alias
    return None


def installed_models():
    return [model for model in CHECKPOINTS if assets(model)]


def assets(model=MODEL):
    """Detect a completed checksum-verified installation without reading the weights."""
    checkpoint = CHECKPOINTS[model]
    home = Path(os.environ.get("JARVIS_QWEN4_HOME", "~/.local/share/jarvis-qwen4")).expanduser()
    runner = home / "runtime/llama-server"
    folder = home / "models" / checkpoint.folder
    marker = folder / "provenance.json"
    try:
        if not runner.is_file() or not os.access(runner, os.X_OK) or not marker.is_file():
            return None
        with marker.open("rb") as handle:
            manifest = json.loads(handle.read(8193)) if marker.stat().st_size <= 8192 else None
        if (
            not isinstance(manifest, dict)
            or manifest.get("source") != checkpoint.source
            or manifest.get("revision") != checkpoint.revision
            or manifest.get("quant") != QUANT
        ):
            return None
        files = manifest["verified_files"]
        if not isinstance(files, list) or len(files) != len(checkpoint.shards):
            return None
        by_name = {entry["rfilename"]: entry for entry in files}
        for index, (size, sha256) in enumerate(checkpoint.shards, start=1):
            shard = folder / f"{checkpoint.stem}-{index:05d}-of-00002.gguf"
            entry = by_name[f"{QUANT}/{shard.name}"]
            if (
                entry["lfs"]["sha256"] != sha256
                or entry["size"] != size
                or not shard.is_file()
                or shard.stat().st_size != size
            ):
                return None
            if index == 1:
                first = shard
        return runner, first
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        return None


def free_vram_mib(gpu):
    devices = gpu.get("devices", ())
    if gpu.get("state") != "observed" or not devices:
        return 0
    device = devices[0]
    used, total = device.get("used_vram_bytes"), device.get("total_vram_bytes")
    if type(used) is not int or type(total) is not int or not 0 <= used <= total:
        return 0
    return (total - used) // 2**20


def context_capacity(memory, gpu):
    """Conservative hardware recommendation for the local CUDA0 runner."""
    if gpu.get("state") != "observed":
        return CPU_MAX_CONTEXT
    if free_vram_mib(gpu) >= LONG_MIN_FREE_MIB:
        for window, minimum in reversed(LONG_WINDOWS):
            if (memory.get("available_gib") or 0) >= minimum:
                return window
    return STANDARD_CONTEXT


def _prompt_bound(request_bytes, message_count):
    return request_bytes + 1024 + message_count * 32


def request_window(ceiling, reply, request_bytes, message_count):
    """Size long-context sessions by the actual request, including tool schemas.

    UTF-8 bytes are a conservative estimate, not a tokenizer. Reserve space
    for the chat template and role boundaries. The runner checks exact fit.
    """
    if ceiling <= STANDARD_CONTEXT:
        return ceiling
    needed = _prompt_bound(request_bytes, message_count) + reply
    return min(ceiling, max(MTP_MAX_CONTEXT, 1 << (needed - 1).bit_length()))


class _ExpertCacheUnavailable(StreamError):
    """The optional placement failed during startup, before accepting a request."""


def _expert_cache_mib(gpu, memory):
    """Opt-in for the measured 6 GiB laptop. Leave space for the desktop and CUDA."""
    choice = os.environ.get("JARVIS_QWEN4_EXPERT_CACHE_MIB", "")
    if choice not in ("768", "1024") or (memory.get("available_gib") or 0) < 34:
        return 0
    free = free_vram_mib(gpu)
    # total minus used includes driver-reserved memory. Benchmarks on the
    # 4050 left about 440 MiB free with 1024, and 690 MiB with 768.
    if free < 5970 or "RTX 4050 Laptop" not in (gpu["devices"][0].get("name") or ""):
        return 0
    return 1024 if choice == "1024" and free >= 6070 else 768


def _resident_experts(cache, memory):
    # Keep about 17 GiB of expert weights in CUDA host buffers, leaving
    # the large embedding table mapped. Only for an opted-in AC host.
    return (
        cache == 1024
        and os.environ.get("JARVIS_QWEN4_RESIDENT_EXPERTS") == "1"
        and (memory.get("total_gib") or 0) >= 44
        and (memory.get("available_gib") or 0) >= 38
        and warm_runner.on_ac() is True
    )


def server_args(
    runner,
    model,
    address,
    context=8192,
    *,
    cpu=False,
    mtp=False,
    alias=MODEL,
    large_batch=False,
    expert_cache_mib=0,
    resident_experts=False,
):
    batch, micro_batch = "256", "128"
    # Only the 65,536-token SC117 slot has measurements for two-token
    # prediction. The same model checks the draft.
    tuned = not cpu and mtp and alias == ABLITERATED_MODEL and context == 65536
    # The measured 1 GiB cache benefits from more CPU threads for misses.
    threads = min(12, os.cpu_count() or 8) if tuned and expert_cache_mib == 1024 else 8
    device = [
        "--device",
        "CUDA0",
        "--fit",
        "on",
        "--fit-target",
        "750",
        "--no-warmup",
        "--threads-batch",
        str(min(threads if tuned else 12, os.cpu_count() or 8)),
    ]
    if cpu:
        batch, micro_batch = "128", "64"
        device = [
            "--device",
            "none",
            "--fit",
            "off",
            "--n-gpu-layers",
            "0",
            "--no-warmup",
            "--threads-batch",
            "4",
        ]
    elif mtp:
        # Expanded SC117 window measured with 5,600+ MiB free and Q8 KV.
        batch, micro_batch = ("1024", "512") if alias == ABLITERATED_MODEL else ("512", "256")
        device.extend(["--spec-type", "draft-mtp", "--spec-draft-n-max", "2" if tuned else "1"])
    if tuned and expert_cache_mib in (768, 1024):
        # Keep dense layers on CUDA and route misses to CPU. The expert
        # cache holds weights only. No prompts are shared between chats.
        device[device.index("--fit") + 1] = "off"
        device.extend(
            [
                "--gpu-layers",
                "all",
                "--cpu-moe",
                "--moe-cache-mib",
                str(expert_cache_mib),
                "--moe-cache-cpu-share",
                "1.0",
            ]
        )
    if not cpu and context == 65536:
        # A 32K reply reservation normally starts here. The small default
        # micro-batch made prompt prefill much slower even without draft-MTP.
        batch, micro_batch = "2048", "1024"
    elif not cpu and large_batch and alias == ABLITERATED_MODEL and context in (131072, 262144):
        # A 2,048 batch read the prompt faster but slowed replies at 131K. See the matched tests in PERFORMANCE.md.
        batch, micro_batch = "1024", "512"
    if not cpu and context > STANDARD_CONTEXT:
        # Verified on the two installed b12977 GGUF checkpoints. Keep the
        # short-context/MTP and CPU paths on their original cache format.
        device.extend(["--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--flash-attn", "on"])
    return [
        str(runner),
        "-m",
        str(model),
        "--alias",
        alias,
        "--host",
        str(address),
        "--offline",
        "--no-webui",
        "--no-agent",
        *device,
        "--load-mode",
        "none" if tuned and expert_cache_mib == 1024 and resident_experts else "mmap",
        "--lazy-mode",
        "on",
        "-c",
        str(context),
        "-np",
        "1",
        "-b",
        batch,
        "-ub",
        micro_batch,
        "-t",
        "4" if cpu else str(threads),
        "--cache-ram",
        "0",
        "--cache-prompt",
        "--reasoning",
        "auto",
        "--reasoning-format",
        "deepseek",
        "--reasoning-budget",
        str(REASONING_BUDGET),
    ]


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, address, timeout):
        super().__init__("localhost", timeout=timeout)
        self.address = str(address)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.address)


def _wait_ready(process, address, cancel, deadline):
    while time.monotonic() < deadline:
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        if process.poll() is not None:
            raise StreamError(
                "The Qwen 4 runner could not load. Check its installation and memory availability."
            )
        try:
            with closing(UnixHTTP(address, 1)) as client:
                client.request("GET", "/health")
                with client.getresponse() as response:
                    if response.status == 200:
                        return
        except (OSError, http.client.HTTPException):
            pass
        cancel.wait(0.1)
    raise StreamError("Qwen 4 took too long to load")


def _verify_adapter(address, path):
    """b12977 reports the registered file, ID and scale before the first prompt."""
    try:
        with closing(UnixHTTP(address, 5)) as client:
            client.request("GET", "/lora-adapters")
            with client.getresponse() as response:
                raw = response.read(4097)
                if response.status != 200 or len(raw) > 4096:
                    raise ValueError
        entries = json.loads(raw)
        if isinstance(entries, list) and len(entries) == 1:
            entry = entries[0]
            if (
                type(entry["id"]) is int
                and entry["id"] == 0
                and entry["path"] == str(path)
                and type(entry["scale"]) in (int, float)
                and entry["scale"] == 1
            ):
                return
    except (OSError, http.client.HTTPException, KeyError, ValueError, TypeError, RecursionError):
        pass
    raise StreamError("Qwen 4 could not verify the adapter. Select the base model in Learning.")


_RESPONSE_LIMIT = "Qwen 4 reached its response limit. Try a shorter request."


class ResponseTimeout(StreamError):
    """The model's own deadline elapsed. User cancellation is still Cancelled."""

    def __init__(self):
        super().__init__("Qwen 4 timed out while generating an answer")


class ContextLimit(StreamError):
    """The measured input and output cannot fit this runner's context."""


class ResponseLimit(StreamError):
    """Confirmed text-only token limit. The streamed text remains an incomplete draft."""

    def __init__(self, timings=None):
        super().__init__(_RESPONSE_LIMIT)
        self.timings = timings if isinstance(timings, dict) else None


def _read_events(response, allowed_tools=(), *, check_active=None, on_reasoning=None):
    # Hold calls until the provider confirms completion. Text and partial
    # arguments never become executable requests.
    pending = MessageAccumulator()
    reason = None
    final_timings = None
    while True:
        # A stop can arrive while the consumer displays the previous frame.
        # Check before blocking again, including between keepalives.
        if check_active is not None:
            check_active()
        line = response.readline(1048577)
        if not line or len(line) > 1048576:
            raise StreamError("Qwen 4 stream ended early or exceeded the record size limit")
        if not line.strip() or line.startswith(b":"):
            continue
        if not line.startswith(b"data:"):
            raise StreamError("Unexpected Qwen 4 stream record")
        raw = line[5:].strip()
        if raw == b"[DONE]":
            if reason is None:
                raise StreamError("Qwen 4 stream ended without a completed answer")
            # Only an intact, explicitly terminated text stream can supply a
            # limited worker draft. Never emit a successful completion for it.
            if reason == "length":
                raise ResponseLimit(final_timings)
            calls = pending.finish().get("tool_calls", [])
            if any(call["function"]["name"] not in allowed_tools for call in calls):
                raise StreamError("Qwen 4 requested a tool outside the active tool policy")
            chunk = {"message": {"tool_calls": calls} if calls else {}, "done": True}
            if final_timings is not None:
                chunk["timings"] = final_timings
            yield chunk
            return
        try:
            record = json.loads(raw)
            (choice,) = record["choices"]
            delta = choice["delta"]
            if not isinstance(delta, dict) or reason is not None:
                raise ValueError
            reason = choice.get("finish_reason")
            if delta.get("role", "assistant") != "assistant" or delta.get("refusal") not in (
                None,
                "",
            ):
                raise StreamError("Unexpected Qwen 4 response type")
            if delta.get("function_call") is not None:
                raise StreamError("Unexpected legacy Qwen 4 tool call")
            calls = delta.get("tool_calls")
            if calls is not None:
                if not isinstance(calls, list) or (calls and not allowed_tools):
                    raise StreamError("Unexpected Qwen 4 tool calls")
                for call in calls:
                    if (
                        not isinstance(call, dict)
                        or call.get("type", "function") != "function"
                        or type(call.get("index")) is not int
                        or not isinstance(call.get("function"), dict)
                        or "index" in call["function"]
                        or not isinstance(call["function"].get("arguments", ""), str)
                    ):
                        raise StreamError("Invalid Qwen 4 tool fragment")
                pending.add({"tool_calls": calls})
            if reason == "length" and (allowed_tools or pending.calls):
                raise StreamError(_RESPONSE_LIMIT)
            if reason not in (None, "stop", "tool_calls", "length"):
                raise StreamError("Qwen 4 did not finish its answer")
            stopped = reason is not None
            if stopped and (reason == "tool_calls") != bool(pending.calls):
                raise StreamError("Qwen 4 tool stream ended inconsistently")
            value = delta.get("content", "")
            # A reasoning-only frame may have null content. Preserve its
            # timing record without copying private reasoning into the reply.
            if value is None and (
                calls is not None
                or delta.get("role") == "assistant"
                or isinstance(delta.get("reasoning_content"), str)
            ):
                value = ""
            if not isinstance(value, str):
                raise ValueError
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise StreamError("Invalid Qwen 4 response") from exc
        # Only signal the transition. Never hand reasoning text to a listener.
        if (
            on_reasoning
            and isinstance(delta.get("reasoning_content"), str)
            and delta["reasoning_content"]
        ):
            on_reasoning()
            on_reasoning = None
        timings = record.get("timings")
        if stopped:
            final_timings = timings
        if value or (timings is not None and not stopped):
            chunk = {"message": {"role": "assistant", "content": value}, "done": False}
            if timings is not None and not stopped:
                chunk["timings"] = timings
            yield chunk


def _chat_messages(messages):
    """Adapt stored Ollama tool history to llama.cpp's chat-completions format."""
    result = []
    outstanding = []
    for pos, message in enumerate(messages):
        item = dict(message)
        if item["role"] != "tool":
            outstanding.clear()
        if item.get("tool_calls"):
            calls = []
            for index, call in enumerate(item["tool_calls"]):
                func = call["function"]
                call_id = f"call_{pos}_{index}"
                outstanding.append((func["name"], call_id))
                calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": func["name"],
                            "arguments": json.dumps(func["arguments"], ensure_ascii=False),
                        },
                    }
                )
            item["tool_calls"] = calls
        if "tool_name" in item:
            name = item["name"] = item.pop("tool_name")
            for i, (called, call_id) in enumerate(outstanding):
                if called == name:
                    item["tool_call_id"] = call_id
                    outstanding.pop(i)
                    break
        result.append(item)
    return result


# llama.cpp's compact tokenizer reply may contain a million token IDs. Check
# the entire JSON envelope before counting separators. Possessive repetition
# keeps the match stack bounded even on a long or truncated response.
_TOKEN_IDS = re.compile(rb'\{"tokens":\[(?:0|[1-9][0-9]{0,9}+)(?:,(?:0|[1-9][0-9]{0,9}+))*+\]\}')


def _token_count(raw):
    if _TOKEN_IDS.fullmatch(raw):
        return 1 + raw.count(b",")
    # Preserve compatibility with extra metadata or a different JSON layout.
    tokens = json.loads(raw)["tokens"]
    if isinstance(tokens, list) and tokens and all(type(t) is int for t in tokens):
        return len(tokens)
    return None


def _reasoning(request, effort, reply_limit):
    """Keep hidden work inside the reply cap, saving at least half for the answer."""
    if effort == "direct" or reply_limit < MIN_NATIVE_REASONING_REPLY:
        request.pop("reasoning_effort", None)
        request.pop("reasoning_budget_tokens", None)
        request["chat_template_kwargs"] = {"enable_thinking": False}
        return
    if effort not in ("low", "high"):
        raise StreamError("Choose Low or High reasoning.")
    # llama.cpp b12977 accepts a per-request override of --reasoning-budget.
    # Changing effort therefore leaves the resident model and its socket alone.
    budget = HIGH_REASONING_BUDGET if effort == "high" else REASONING_BUDGET
    request["reasoning_effort"] = effort
    request["reasoning_budget_tokens"] = min(budget, reply_limit // 2)


class ModelTurn:
    """Keep a private runner alive for the tool rounds of one inference turn."""

    def __init__(self, cancel, *, context, response_tokens, timeout, model=MODEL):
        self.cancel = cancel
        self.model = model
        self.context = context
        self._launch_capacity = context
        self.response_tokens = response_tokens
        self.fit_reply = False
        self.last_reply_limit = 0
        self.timeout = timeout
        self.deadline = None
        self.address = None
        self.reasoning_home = None
        self._legacy_tokenizer = None
        self.window = 0
        self.resources = ExitStack()
        self.pressure = threading.Event()
        self._runner_expired = False
        self.process = None
        self.progress = None
        self.adaptive_timeout = False
        self.adapter = None
        self.compute = "local"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.resources.close()

    @property
    def _auto_fit_chat(self):
        # Agents explicitly opt into a separate, text-only fitting policy.
        return not self.fit_reply and self.response_tokens > AUTO_FIT_ABOVE

    def _validate(self):
        if self.adapter and self.adapter.model != self.model:
            raise StreamError("The adapter belongs to another Qwen 4 checkpoint")
        if type(self.context) is not int or not 1 <= self.context <= MAX_CONTEXT:
            raise StreamError(
                f"Qwen 4 supports up to {MAX_CONTEXT:,} context tokens on this profile. "
                "Choose a smaller context in Settings → Tokens."
            )
        if type(self.response_tokens) is not int or not 1 <= self.response_tokens < self.context:
            raise StreamError(
                "Choose a positive reply limit below the context size in Settings → Tokens."
            )
        if self.response_tokens > QWEN_REPLY_MAX:
            raise StreamError(f"Qwen 4 supports up to {QWEN_REPLY_MAX:,} reply tokens.")

    @contextmanager
    def _runner(self, startup_deadline, *, fit=False, allow_expert_cache=True):
        self._validate()
        window = self.window or self.context
        installation = assets(self.model)
        if installation is None:
            raise StreamError("The verified local Qwen 4 model and runner are required")
        gpu = gpu_snapshot()
        memory = memory_snapshot()
        # Record headroom before loading weights. A warm runner's own VRAM
        # allocation would make a second hardware check misleading.
        self._launch_capacity = context_capacity(memory, gpu)
        # Manual preloads also reach this point before there is a chat payload.
        if fit or self._auto_fit_chat:
            self.window = window = min(window, self._launch_capacity)
        self.cpu = cpu = gpu["state"] != "observed"
        minimum_ram = CPU_MIN_RAM_GIB if cpu else MIN_RAM_GIB
        if window > STANDARD_CONTEXT and not cpu:
            minimum_ram = next(ram for ceiling, ram in LONG_WINDOWS if window <= ceiling)
            if free_vram_mib(gpu) < LONG_MIN_FREE_MIB:
                raise StreamError(
                    f"Long Qwen 4 requests need {LONG_MIN_FREE_MIB:,} MiB of free GPU memory. "
                    "Unload other models or shorten the chat."
                )
        if (memory["available_gib"] or 0) < minimum_ram:
            suffix = " in CPU mode while NVIDIA is unavailable" if cpu else ""
            raise StreamError(f"Qwen 4 needs at least {minimum_ram} GiB of available RAM{suffix}")
        if cpu and window > CPU_MAX_CONTEXT:
            raise StreamError(
                f"NVIDIA is unavailable. Choose at most {CPU_MAX_CONTEXT:,} context tokens "
                "in Settings → Tokens to use Qwen 4 in CPU mode."
            )
        # The draft head uses extra VRAM. Use the verified conventional path
        # for longer contexts or when another process occupies GPU memory.
        tested = window <= MTP_MAX_CONTEXT or window == 65536
        # Only the standard decoder is verified with locally converted LoRA weights.
        gpu_headroom = self.adapter is None and not cpu and free_vram_mib(gpu) >= MTP_MIN_FREE_MIB
        mtp = gpu_headroom and tested
        expert_cache = (
            _expert_cache_mib(gpu, memory)
            if allow_expert_cache and mtp and window == 65536 and self.model == ABLITERATED_MODEL
            else 0
        )
        large_batch = gpu_headroom and (memory["available_gib"] or 0) >= LARGE_BATCH_MIN_RAM_GIB
        with tempfile.TemporaryDirectory(prefix="jarvis-q4-", dir="/tmp") as folder:
            address = Path(folder) / "chat.sock"
            args = [
                "/usr/bin/setpriv",
                "--pdeathsig",
                "KILL",
                "--",
                *server_args(
                    *installation,
                    address,
                    window,
                    cpu=cpu,
                    mtp=mtp,
                    alias=self.model,
                    large_batch=large_batch,
                    expert_cache_mib=expert_cache,
                    resident_experts=_resident_experts(expert_cache, memory),
                ),
            ]
            if cpu:
                args = [*CPU_SCOPE, *args]
            else:
                # b12977 gates *erase* on an existing slot directory. Use an
                # empty, non-writable one in this runner's private directory.
                # Keep slot monitoring off. JARVIS never issues save/restore.
                slots = Path(folder) / "slots"
                slots.mkdir(mode=0o500)
                args.extend(["--no-slots", "--slot-save-path", str(slots)])
            if self.adapter:
                # Use only the bytes pinned during approval validation. The lab
                # path can be replaced or moved without changing this launch.
                adapter_path = Path(folder) / "adapter.gguf"
                with adapter_path.open("xb") as f:
                    os.fchmod(f.fileno(), 0o600)
                    f.write(self.adapter.data)
                args.extend(["--lora", str(adapter_path)])
            env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            if cpu:
                # systemd-run needs the logged-in user's bus, not the full process environment.
                for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
                    if key in os.environ:
                        env[key] = os.environ[key]
            self._check_runner_allowed()
            process = subprocess.Popen(
                args,
                cwd=folder,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                umask=0o077,
            )
            self.process = process
            finished = threading.Event()

            def interrupt():
                # Also stop the runner during a tool or approval wait.
                next_check = 0
                while not finished.wait(0.1):
                    if window > STANDARD_CONTEXT and time.monotonic() >= next_check:
                        next_check = time.monotonic() + 1
                        available = memory_snapshot().get("available_gib")
                        if available is not None and available < 6:
                            self.pressure.set()
                            process.kill()
                            return
                    deadline = self.deadline
                    if self.cancel.is_set() or (
                        deadline is not None and time.monotonic() >= deadline
                    ):
                        # The optional laptop draft may time out before the job.
                        # Invalidate the socket before kill, even if poll() races.
                        self._runner_expired = True
                        process.kill()
                        return

            watcher = threading.Thread(target=interrupt, daemon=True)
            try:
                watcher.start()
                try:
                    _wait_ready(
                        process, address, self.cancel, min(startup_deadline, time.monotonic() + 120)
                    )
                except Cancelled:
                    raise
                except StreamError as exc:
                    if not expert_cache or process.poll() is None:
                        raise
                    raise _ExpertCacheUnavailable(str(exc)) from exc
                if self.adapter:
                    _verify_adapter(address, adapter_path)
                    adapter_path.unlink()
                yield address
            finally:
                finished.set()
                if watcher.ident is not None:
                    watcher.join()
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def clear_prompt(self):
        """Keep weights only after the private, single-slot server confirms erasure."""
        try:
            with closing(UnixHTTP(self.address, 1)) as client:
                client.request(
                    "POST", "/slots/0?action=erase", b"{}", {"Content-Type": "application/json"}
                )
                with client.getresponse() as response:
                    if response.status != 200:
                        return False
                    raw = response.read(513)
            if len(raw) > 512:
                return False
            ack = json.loads(raw)
            return (
                isinstance(ack, dict)
                and set(ack) == {"id_slot", "n_erased"}
                and type(ack["id_slot"]) is int
                and ack["id_slot"] == 0
                and type(ack["n_erased"]) is int
                and ack["n_erased"] >= 0
            )
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            return False

    def _prompt_tokens(self, payload, *, legacy=False):
        """Measure the exact wire request without generating or executing tools."""
        count_path = "/v1/chat/completions/input_tokens"

        def post(path, body):
            self._check_runner_allowed()
            timeout = 15
            if self.deadline is not None:
                timeout = min(timeout, max(0.001, self.deadline - time.monotonic()))
            with closing(UnixHTTP(self.address, timeout)) as client:
                client.request(
                    "POST",
                    path,
                    body,
                    {"Content-Type": "application/json"},
                )
                with client.getresponse() as response:
                    if path == count_path and response.status in (404, 405, 501):
                        # Older servers only support the two-step API. Remember
                        # this per private socket, never across a runner change.
                        self._legacy_tokenizer = self.address
                        return None
                    limit = 512 if path == count_path else 12 * 2**20
                    raw = response.read(limit + 1)
                    if response.status != 200 or len(raw) > limit:
                        raise ValueError("Tokenizer unavailable")
                    return raw

        try:
            if not legacy and self.address != self._legacy_tokenizer:
                # b12977 renders the same tools, template and special tokens
                # internally. Only a count crosses back, even for a 1M window.
                raw = post(count_path, payload)
                if raw is not None:
                    fields = json.loads(raw, object_pairs_hook=tuple)
                    if not isinstance(fields, tuple) or len(fields) != 2:
                        return None
                    result = dict(fields)
                    count = result.get("input_tokens")
                    if result.get("object") != "response.input_tokens":
                        return None
                    return count if type(count) is int and count > 0 else None

            prompt = json.loads(post("/apply-template", payload))["prompt"]
            if not isinstance(prompt, str):
                return None
            body = json.dumps(
                {"content": prompt, "parse_special": True, "add_special": True},
                ensure_ascii=False,
            ).encode()
            del prompt
            return _token_count(post("/tokenize", body))
        except (
            OSError,
            http.client.HTTPException,
            KeyError,
            ValueError,
            TypeError,
            RecursionError,
        ):
            return None

    def _check_runner_allowed(self):
        if self.cancel.is_set():
            raise Cancelled("Turn cancelled")
        if self.pressure.is_set():
            raise StreamError(
                "Qwen 4 stopped to protect free RAM. Shorten the chat or close other apps."
            )
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise ResponseTimeout()

    def _grow(self, size, deadline, *, fit=False):
        self._check_runner_allowed()
        if (
            self.address is not None
            and size <= self.window
            and not self._runner_expired
            and (self.process is None or self.process.poll() is None)
        ):
            return
        # Only replay the messages, never the actions. Release the previous
        # model before allocating the next even when a tool returned a lot.
        self.resources.close()
        self.address = None
        # Closing the prior runner joins its pressure and cancellation watcher.
        self._check_runner_allowed()
        self._runner_expired = False
        self.window = size
        if self.progress:
            self.progress("loading", size)
            self._check_runner_allowed()
        try:
            self.address = self.resources.enter_context(self._runner(deadline, fit=fit))
        except _ExpertCacheUnavailable:
            # The failed process and its watcher have exited. Retry only
            # before sending any prompt, within the original time budget.
            self._check_runner_allowed()
            if time.monotonic() >= deadline:
                raise
            self.address = self.resources.enter_context(
                self._runner(deadline, fit=fit, allow_expert_cache=False)
            )

    def _fit_agent_payload(self, request, count, ceiling):
        """Keep the full task, reducing only this request's output allowance."""
        requested = min(request.get("max_tokens", self.response_tokens), self.response_tokens)
        if "reasoning_effort" in request:
            reserved = request.get("reasoning_budget_tokens", HIGH_REASONING_BUDGET)
            _reasoning(request, request["reasoning_effort"], min(requested, ceiling - count))
            if "reasoning_budget_tokens" in request:
                request["reasoning_budget_tokens"] = min(
                    reserved, request["reasoning_budget_tokens"]
                )
            # The budget alone affects sampling. Switching to direct output
            # changes the actual template, so only that path needs a recount.
            if "reasoning_effort" not in request:
                count = self._prompt_tokens(json.dumps(request, ensure_ascii=False).encode())
                if count is None:
                    raise StreamError("Qwen 4 could not verify the prompt size. Shorten the input.")
        if count >= ceiling:
            detail = " with available GPU memory and RAM" if ceiling < self.context else ""
            raise ContextLimit(
                f"The prompt leaves no room for a reply in {ceiling:,} tokens{detail}. "
                "Shorten the input."
            )
        request["max_tokens"] = min(requested, ceiling - count)
        return json.dumps(request, ensure_ascii=False).encode(), count

    def _prepare_window(self, request, size, deadline, *, payload=None):
        """Fit long chat replies or opted-in text-only drafts without pruning input."""
        reply = min(self.response_tokens, request.get("max_tokens", self.response_tokens))
        messages = len(request["messages"])
        needed = request_window(self.context, reply, size, messages)
        fit = self._auto_fit_chat or (self.fit_reply and "tools" not in request)
        if self.context <= STANDARD_CONTEXT and not fit:
            self._grow(needed, deadline)
            return payload
        # JSON and the full tool catalog can be many times larger in bytes
        # than in tokens. Preserve the fast 16K path for short ordinary turns.
        compact = (
            self.context > STANDARD_CONTEXT and size <= 24576 and reply <= MTP_MAX_CONTEXT // 2
        )
        initial = MTP_MAX_CONTEXT if compact else needed
        # Plain text, Unicode, and tools often encode to much less than one
        # token per UTF-8 byte. Count with the resident tokenizer before growth.
        if needed > 65536:
            # Skip a 65K probe when even the chat template reserve would
            # displace the requested reply. This also covers limits just
            # below 65,536. The runner still clamps to measured capacity.
            fits_template = reply + _prompt_bound(0, messages) <= 65536
            probe = 65536 if size <= 131072 and fits_template else 131072
            initial = min(needed, probe)
        # Even a 16K resident window may fit a large JSON envelope. Measure
        # before deciding to replace it at any size, including a tool return.
        self._grow(self.window or initial, deadline, fit=fit)
        ceiling = min(self.context, self._launch_capacity) if fit else self.context
        needed = min(needed, ceiling)
        near_limit = _prompt_bound(size, messages if fit else 0) + reply >= ceiling
        if needed <= self.window and not near_limit:
            return payload
        if payload is None:
            payload = json.dumps(request, ensure_ascii=False).encode()
        count = self._prompt_tokens(payload)
        if fit and near_limit and count is None:
            raise StreamError("Qwen 4 could not verify the prompt size. Shorten the input.")
        if count is not None:
            if fit and count + reply > ceiling:
                payload, count = self._fit_agent_payload(request, count, ceiling)
                reply = request["max_tokens"]
            required = count + reply
            if required > ceiling:
                raise ContextLimit(
                    f"Qwen 4 needs {required:,} tokens including the reply. "
                    "Shorten the input or lower the maximum response in Settings → Tokens."
                )
            if required <= self.window:
                return payload
            needed = min(ceiling, 1 << (required + 127).bit_length())
        self._grow(needed, deadline, fit=fit)
        if fit and self.window < needed:
            # Headroom can change between planning and a longer reply. The
            # replacement runner measured fresh capacity after releasing the
            # old weights. Preserve the entire task and fit only the output.
            if count is None:
                count = self._prompt_tokens(payload)
            if count is None:
                raise StreamError("Qwen 4 could not verify the prompt size. Shorten the input.")
            if count + reply > self.window:
                payload, _ = self._fit_agent_payload(request, count, self.window)
        return payload

    def chat_stream(
        self,
        messages,
        tools=None,
        *,
        required_tool=None,
        greedy=False,
        reason=False,
        short_voice=False,
    ):
        self.last_reply_limit = 0
        if self.cancel.is_set():
            raise Cancelled("Turn cancelled")
        # Only JARVIS supplies schemas. llama.cpp's built-in agent stays disabled.
        allowed_tools = {tool["function"]["name"] for tool in tools or []}
        if required_tool is not None and required_tool not in allowed_tools:
            raise StreamError("The requested Qwen 4 tool is unavailable for this turn")
        self._validate()
        request = {
            "model": self.model,
            "messages": _chat_messages(messages),
            "stream": True,
            "timings_per_token": True,
            "max_tokens": self.response_tokens,
        }
        # Existing callers used booleans. Resolve their current setting on each
        # request, including new turns on a preloaded model. A forced call must
        # immediately produce arguments. "direct" is reserved for recovery.
        if required_tool is not None or self.response_tokens < MIN_NATIVE_REASONING_REPLY:
            reason = "direct"
        elif not isinstance(reason, str):
            from .reasoning import get_effort

            reason = get_effort(self.reasoning_home)
        _reasoning(request, reason, self.response_tokens)
        if short_voice and not tools and reason == "low":
            # Keep the short call path in the verified fast context. This
            # request-specific allocation never changes the stored budgets.
            request["max_tokens"] = min(request["max_tokens"], 8192)
            request["temperature"] = 0
            request["reasoning_budget_tokens"] = min(64, request["reasoning_budget_tokens"])
        # Independent agent work uses greedy decoding like the SSH worker.
        # Regular chats retain their usual sampling configuration.
        if greedy:
            request["temperature"] = 0
        if self.adapter:
            request["lora"] = [{"id": 0, "scale": 1}]
        if tools:
            request["tools"] = tools
        if required_tool is not None:
            # Some chat templates still consider the other schemas despite
            # tool_choice. Keep a named turn as narrow as the output policy.
            request.update(
                tools=[tool for tool in tools if tool["function"]["name"] == required_tool],
                tool_choice={"type": "function", "function": {"name": required_tool}},
                temperature=0,
            )
            # Limit the instruction to this request. The history and later
            # rounds still have their original system message and catalog.
            directive = (
                f"Call only {required_tool}, exactly once. "
                "Use the supplied arguments. Omit unspecified optional fields."
            )
            wire = request["messages"]
            if wire and wire[0]["role"] == "system":
                wire[0]["content"] = wire[0]["content"] + "\n" + directive
            else:
                wire.insert(0, {"role": "system", "content": directive})
            allowed_tools = {required_tool}
        payload = json.dumps(request, ensure_ascii=False).encode()
        timeout = self.timeout
        if self.adaptive_timeout or (self._auto_fit_chat and timeout == 300):
            # Scale only the built-in budget. Keep explicit client deadlines.
            requested = request["max_tokens"]
            estimate = min(self.context, len(payload) + requested)
            timeout = max(timeout, min(43200, estimate / 25 + requested / 6))
        deadline = time.monotonic() + timeout
        self.deadline = deadline
        try:
            payload = self._prepare_window(request, len(payload), deadline, payload=payload)
            self.last_reply_limit = request["max_tokens"]
            del request
            if self.progress:
                self.progress("reading", self.window)
            self._check_runner_allowed()
            with closing(UnixHTTP(self.address, max(0.001, deadline - time.monotonic()))) as client:
                client.request(
                    "POST",
                    "/v1/chat/completions",
                    payload,
                    {"Content-Type": "application/json"},
                )
                # Release the serialized chat before a potentially long decode.
                del payload
                with client.getresponse() as response:
                    if response.status != 200:
                        raise StreamError(
                            f"Qwen 4 rejected the chat request (HTTP {response.status}). Check the {self.window:,}-token request window and reply limit."
                        )
                    for chunk in _read_events(
                        response,
                        allowed_tools,
                        check_active=self._check_runner_allowed,
                        on_reasoning=(lambda: self.progress("thinking", self.window))
                        if self.progress
                        else None,
                    ):
                        # A frame may already have been in flight when the
                        # watchdog stopped this request. Never publish it.
                        self._check_runner_allowed()
                        if (
                            required_tool is not None
                            and chunk["done"]
                            and not chunk["message"].get("tool_calls")
                        ):
                            raise StreamError("Qwen 4 did not call the requested tool")
                        yield chunk
        except (OSError, http.client.HTTPException, StreamError) as exc:
            if self.cancel.is_set():
                raise Cancelled("Turn cancelled") from exc
            if self.pressure.is_set():
                raise StreamError(
                    "Qwen 4 stopped to protect free RAM. Shorten the chat or close other apps."
                ) from exc
            if time.monotonic() >= deadline and (
                not isinstance(exc, StreamError) or self._runner_expired
            ):
                raise ResponseTimeout() from exc
            if isinstance(exc, StreamError):
                raise
            raise StreamError("Lost the local Qwen 4 connection") from exc
        finally:
            self.deadline = None


def chat_stream(
    messages,
    cancel=None,
    *,
    tools=None,
    context=8192,
    response_tokens=2048,
    timeout=300,
    model=MODEL,
    required_tool=None,
    reason=None,
):
    with ModelTurn(
        cancel or threading.Event(),
        context=context,
        response_tokens=response_tokens,
        timeout=timeout,
        model=model,
    ) as turn:
        yield from turn.chat_stream(messages, tools, required_tool=required_tool, reason=reason)
