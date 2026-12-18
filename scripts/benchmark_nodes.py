"""Time the SC117 runner with synthetic prompts only. Run each mode separately."""

import argparse
import fcntl
import json
import os
import resource
import subprocess
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from jarvis import qwen4, warm_runner
from jarvis.config import Settings
from jarvis.runtime import gpu_snapshot, memory_snapshot

MODEL = qwen4.ABLITERATED_MODEL
TX_BYTES = Path("/sys/class/net/enp4s0/statistics/tx_bytes")


def report(**metrics):
    print(json.dumps(metrics, allow_nan=False), flush=True)


@contextmanager
def idle_only(database):
    """Take the regular lease and refuse to signal a parked runner."""
    with open(str(database) + ".agent.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                warm = warm_runner._sidecar(database)
            except FileNotFoundError:
                warm = None
            if warm:
                with warm:
                    fcntl.flock(warm, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("JARVIS is busy or has a model loaded. Retry when idle.") from None
        yield


def sent():
    try:
        return int(TX_BYTES.read_text())
    except (OSError, ValueError):
        return None


def stats(process, initial_tx):
    fields = {}
    for line in Path(f"/proc/{process.pid}/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            fields[line.split(":")[0]] = int(line.split()[1]) // 1024
    devices = gpu_snapshot()["devices"]
    used = devices[0]["used_vram_bytes"] if devices else None
    tx = sent()
    return {
        **fields,
        "vram": used // 2**20 if used is not None else None,
        "ram_free": memory_snapshot()["available_gib"],
        "sent_mib": round((tx - initial_tx) / 2**20, 2)
        if tx is not None and initial_tx is not None and tx >= initial_tx
        else None,
    }


def measure(address, prompt, recall):
    body = json.dumps(
        {
            "model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 48,
            "chat_template_kwargs": {"enable_thinking": False},
            "stream": True,
            "timings_per_token": True,
        }
    ).encode()
    answer = ""
    timing = {}
    ttft = None
    start = time.monotonic()
    with closing(qwen4.UnixHTTP(address, 300)) as client:
        client.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        with client.getresponse() as response:
            if response.status != 200:
                raise SystemExit(f"The runner returned HTTP {response.status}")
            # The fixed 48-token sample deliberately ends at the length limit.
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if raw == b"[DONE]":
                    break
                chunk = json.loads(raw)
                if chunk.get("timings"):
                    timing.update(chunk["timings"])
                if chunk.get("choices"):
                    delta = chunk["choices"][0]["delta"].get("content") or ""
                    if delta and ttft is None:
                        ttft = time.monotonic() - start
                    answer += delta
            else:
                raise SystemExit("Incomplete runner stream")
    return {
        "ttft": round(ttft, 3) if ttft is not None else None,
        "elapsed": round(time.monotonic() - start, 3),
        "tokens": timing.get("predicted_n"),
        "decode_tps": timing.get("predicted_per_second"),
        "prompt_tokens": timing.get("prompt_n"),
        "prompt_tps": timing.get("prompt_per_second"),
        "prompt_ms": timing.get("prompt_ms"),
        "ok": answer.strip() == "719563" if recall else answer.strip().startswith("1 2 3 4"),
    }


def benchmark(options, settings, folder):
    installation = qwen4.assets(MODEL)
    if not installation:
        raise SystemExit("Install the verified SC117 GGUF and its runner first.")
    address = Path(folder) / "runner.sock"
    mtp = options.mode == "local" and options.context == 65536
    gpu = gpu_snapshot()
    if qwen4.context_capacity(memory_snapshot(), gpu) < options.context or (
        mtp and qwen4.free_vram_mib(gpu) < qwen4.MTP_MIN_FREE_MIB
    ):
        raise SystemExit("Insufficient memory for this test. Leave the GPU idle and retry.")
    args = qwen4.server_args(*installation, address, options.context, alias=MODEL, mtp=mtp)
    if options.mode == "shared":
        from jarvis import nodes

        if not nodes.status(settings)["online"]:
            raise SystemExit("The trusted worker is offline. No benchmark was run.")
        args = nodes.split_args(args)
    prompts = [
        f"Run number {i}. List the integers from 1 to 50 separated by a space. Begin with 1. No explanation."
        for i in range(3)
    ]
    if options.recall:
        prompts.append(
            "The verification code for the cedar project is 719563. Remember it.\n"
            + " tree" * 2048
            + "\nWhat is the verification code for the cedar project? Reply with just the digits."
        )
    report(model=MODEL, mode=options.mode, context=options.context, mtp=mtp)
    initial_tx = sent()
    start = time.monotonic()
    process = subprocess.Popen(
        ["/usr/bin/setpriv", "--pdeathsig", "KILL", "--", *args],
        cwd=folder,
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        umask=0o077,
    )
    finished = threading.Event()

    def guard():
        while not finished.wait(1):
            available = memory_snapshot()["available_gib"]
            if available is None or available < 6 or time.monotonic() - start > 900:
                process.kill()
                return

    watcher = threading.Thread(target=guard, daemon=True)
    try:
        watcher.start()
        qwen4._wait_ready(process, address, threading.Event(), start + 180)
        with closing(qwen4.UnixHTTP(address, 5)) as client:
            ready = time.monotonic() - start
            client.request("GET", "/props")
            with client.getresponse() as response:
                actual = json.load(response)["default_generation_settings"]["n_ctx"]
        if actual != options.context:
            raise SystemExit(f"Runner allocated an unexpected context of {actual} tokens")
        report(ready_s=round(ready, 3), allocated_context=actual, **stats(process, initial_tx))
        success = True
        for i, prompt in enumerate(prompts):
            result = measure(address, prompt, i == 3)
            report(trial="recall" if i == 3 else i, **result, **stats(process, initial_tx))
            success &= result["ok"]
        return success
    finally:
        finished.set()
        if watcher.ident is not None:
            watcher.join()
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="VmRSS, VmHWM and vram are MiB. ram_free is available GiB. "
        "sent_mib is cumulative host traffic on enp4s0. Times are seconds unless marked ms.",
    )
    parser.add_argument(
        "--mode",
        choices=("local", "standard", "shared"),
        required=True,
        help="local uses MTP at 65,536. standard and shared use the conventional decoder.",
    )
    parser.add_argument("--context", type=int, choices=(65536, 131072), default=65536)
    parser.add_argument(
        "--recall", action="store_true", help="Also check a roughly 2K-token prompt"
    )
    options = parser.parse_args()
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    settings = Settings.from_env()
    with idle_only(settings.database), tempfile.TemporaryDirectory(dir="/tmp") as folder:
        if not benchmark(options, settings, folder):
            raise SystemExit("One or more synthetic answers failed validation.")


if __name__ == "__main__":
    main()
