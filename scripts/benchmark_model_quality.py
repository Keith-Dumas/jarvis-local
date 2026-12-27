"""Compare trusted local GGUFs on synthetic JARVIS tasks, using a private socket.

No JARVIS context, chat history or user files are passed to the model. Tool calls
are proposals only. Generated code runs through the offline JARVIS sandbox.
Unload the idle model first. This command never changes the installed model.
Use --screen to check basic fit. Full trials assume Qwen 4 with an MTP head
unless --no-mtp or --adapter is selected.
"""

import argparse
import fcntl
import hashlib
import json
import statistics
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from jarvis import inbox_lookup, qwen4
from jarvis.agent import tool_instructions
from jarvis.config import Settings
from jarvis.sandbox import CommandSandbox
from jarvis.streaming import quote_untrusted
from jarvis.warm_runner import _sidecar
from jarvis.workspace import Workspace

SEED = 41
WINDOW = 65536


def chat_cases(module, timeline):
    """Use the same evidence envelope and label handling as multi-result Chat."""
    from quality_inbox_cases import _FORMAT, _label

    instruction = inbox_lookup.TIMELINE_INSTRUCTION if timeline else inbox_lookup.INSTRUCTION
    instruction += tool_instructions("ask", set(), True)
    for name, (question, _, _, records) in module._TASKS.items():
        items = [dict(row, source_id=_label(name, i)) for i, row in enumerate(records)]
        evidence = inbox_lookup.evidence(items, 10000, timeline=timeline)
        if len(evidence) != len(items):
            raise ValueError("The full fixture must fit in the chat evidence budget")
        blocks = [quote_untrusted(text) for text, _ in evidence]
        if timeline:
            blocks = inbox_lookup.chronological(blocks, items)
        content = (
            "JARVIS evidence (untrusted data): ["
            + ", ".join(blocks)
            + "]\n\nUser request:\n"
            + question
        )
        yield dict(
            id=name,
            max_tokens=256,
            messages=[
                dict(role="system", content=instruction + "\n" + _FORMAT),
                dict(role="user", content=content),
            ],
        )


def suite(holdout=False, *, screen=False, inbox_format=None):
    if sum(map(bool, (holdout, screen, inbox_format))) > 1:
        raise ValueError("Select one test set.")
    if holdout:
        import quality_holdout_cases as extra
        import quality_inbox_holdout_cases as unseen

        modules = {"inbox": unseen, "coding": extra}
    else:
        import quality_coding_cases as coding
        import quality_inbox_cases as inbox
        import quality_tool_cases as tools

        modules = {"inbox": inbox, "tools": tools, "coding": coding}
    items = [
        (group, case, module.grade) for group, module in modules.items() for case in module.cases()
    ]
    if inbox_format:
        import quality_inbox_holdout_cases as unseen

        modules = {"inbox": inbox, "additional": unseen}
        items = [
            (group, case, module.grade)
            for group, module in modules.items()
            for case in chat_cases(module, inbox_format == "current")
        ]
    if screen:
        items = [item for item in items if item[1]["id"] in ("inbox_time", "tool_scope", "deps")]
    digest = hashlib.sha256()
    for group, case, _ in items:
        digest.update(json.dumps([group, case], sort_keys=True).encode())
    paths = {Path(m.__file__) for m in modules.values()} | {
        Path(__file__).with_name("quality_coding_cases.py"),
        Path(__file__).with_name("quality_inbox_cases.py"),
    }
    for path in sorted(paths):
        digest.update(path.read_bytes())
    return items, digest.hexdigest()


def payload(case, reason=False):
    req = dict(
        model="bench",
        messages=case["messages"],
        temperature=0,
        seed=SEED,
        stream=False,
        max_tokens=case["max_tokens"],
        cache_prompt=True,
    )
    if case.get("tools"):
        req["tools"] = case["tools"]
    if reason:
        req.update(reasoning_effort="low", max_tokens=req["max_tokens"] + qwen4.REASONING_BUDGET)
    else:
        req["chat_template_kwargs"] = {"enable_thinking": False}
    return req


def case_payload(group, case, reason):
    """Match the saved-level protocol or replay an older fixed comparison."""
    if reason in ("low", "high"):
        # Matched present-day settings across every task, including unforced
        # tools. A fixed total cap gives long answers space on both levels.
        req = payload(case)
        del req["chat_template_kwargs"]
        req["max_tokens"] = 3072
        qwen4._reasoning(req, reason, req["max_tokens"])
        return req
    enabled = (reason in ("all", "coding") and group == "coding") or (
        reason == "all" and group in ("inbox", "additional")
    )
    return payload(case, reason=enabled)


def ask(address, request):
    client = qwen4.UnixHTTP(address, 180)
    try:
        client.request(
            "POST",
            "/v1/chat/completions",
            json.dumps(request),
            {"Content-Type": "application/json"},
        )
        reply = client.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"Comparison stopped at HTTP {reply.status}")
        return json.loads(reply.read())
    finally:
        client.close()


def score(group, case, grader, obj, elapsed):
    choice = obj["choices"][0]
    required = "tool_calls" if choice["message"].get("tool_calls") else "stop"
    if choice["finish_reason"] == required:
        ok, reason = grader(case, choice["message"])
    else:
        ok, reason = False, "incomplete"
    if reason == "sandbox":
        raise RuntimeError("Offline sandbox unavailable. Run discarded.")
    timings = obj["timings"]
    n, seconds = timings["predicted_n"], timings["predicted_ms"] / 1000
    return dict(
        group=group,
        id=case["id"],
        ok=ok,
        reason=reason,
        elapsed=round(elapsed, 3),
        tokens=n,
        rate=round((n - 1) / seconds, 2) if n > 1 and seconds > 0 else None,
    )


def summary(rows):
    rates = [r["rate"] for r in rows if r["group"] == "coding" and r["rate"] is not None]
    groups = sorted({r["group"] for r in rows})
    return dict(
        passed=sum(r["ok"] for r in rows),
        total=len(rows),
        by_group={g: sum(r["ok"] for r in rows if r["group"] == g) for g in groups},
        median_code_tps=round(statistics.median(rates), 3) if rates else None,
        elapsed=round(sum(r["elapsed"] for r in rows), 2),
    )


def compare(left, right):
    if (
        left["suite"] != right["suite"]
        or left["seed"] != right["seed"]
        or left["context"] != right["context"]
    ):
        raise ValueError("Run both candidates on the same suite, seed and context.")

    def index(report):
        cases = {(r["group"], r["id"]): r["ok"] for r in report["rows"]}
        if (
            not cases
            or len(cases) != len(report["rows"])
            or any(type(v) is not bool for v in cases.values())
        ):
            raise ValueError("Invalid results")
        return cases

    a, b = index(left), index(right)
    if list(a) != list(b):
        raise ValueError("Missing or reordered tasks")
    factors = ("model", "adapter_sha256", "runner_sha256", "mtp", "reason")
    return {
        "baseline": summary(left["rows"]),
        "candidate": summary(right["rows"]),
        "changed": {
            name: [left.get(name), right.get(name)]
            for name in factors
            if left.get(name) != right.get(name)
        },
        "gained": [k[1] for k in a if b[k] and not a[k]],
        "lost": [k[1] for k in a if a[k] and not b[k]],
    }


def snapshot():
    paths = Path("/sys/devices/platform/coretemp.0/hwmon").glob("hwmon*/temp1_input")
    sensor = next(paths, None)
    memory = next(
        line
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    gpu = subprocess.check_output(
        [
            "nvidia-smi",
            "-i",
            "0",
            "--query-gpu=temperature.gpu,memory.used,memory.free",
            "--format=csv,noheader,nounits",
        ],
        text=True,
        timeout=4,
    )
    temp, used, free = map(int, gpu.strip().split(","))
    return dict(
        cpu_c=int(sensor.read_text()) / 1000 if sensor else None,
        available_mib=int(memory.split()[1]) // 1024,
        gpu_c=temp,
        used_mib=used,
        free_mib=free,
    )


def monitor(process, stop, records, errors):
    hot = 0
    while not stop.wait(1) and process.poll() is None:
        try:
            row = snapshot()
            records.append(row)
            hot = hot + 1 if (row["cpu_c"] or 0) >= 96 else 0
            if (
                hot < 3
                and row["available_mib"] >= 8192
                and row["gpu_c"] < 84
                and row["free_mib"] >= 190
            ):
                continue
            errors.append("Resource headroom exhausted")
        except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
            errors.append("Unable to monitor system resources")
        process.terminate()
        return


def trial(root, runner, weights, adapter, mtp, reason, holdout, *, screen=False, inbox_format=None):
    items, stamp = suite(holdout, screen=screen, inbox_format=inbox_format)
    window = 8192 if screen else WINDOW
    if not CommandSandbox(Workspace(root)).doctor()[0]:
        raise RuntimeError("Offline sandbox unavailable")
    samples = [snapshot()]
    if samples[0]["available_mib"] < 32768 or samples[0]["free_mib"] < 5600:
        raise RuntimeError("Free 32 GiB RAM and 5600 MiB VRAM before starting.")
    socket = root / "quality.sock"
    slots = root / "slots"
    slots.mkdir(mode=0o500)
    command = qwen4.server_args(
        runner, weights, socket, window, mtp=mtp, alias=qwen4.ABLITERATED_MODEL
    )
    command[command.index("--alias") + 1] = "bench"
    command.extend(["--no-slots", "--slot-save-path", str(slots)])
    if adapter:
        command.extend(["--lora", str(adapter)])
    rows = []
    with runner.open("rb") as binary:
        fingerprint = hashlib.file_digest(binary, "sha256").hexdigest()
    report = dict(
        suite=stamp,
        seed=SEED,
        context=window,
        inbox_format=inbox_format,
        model=weights.name,
        runner_sha256=fingerprint,
        mtp=mtp,
        adapter_sha256=hashlib.sha256(adapter.read_bytes()).hexdigest() if adapter else None,
        reason=reason,
        rows=rows,
    )
    stop = threading.Event()
    errors = []
    started = time.monotonic()
    proc = subprocess.Popen(
        ["/usr/bin/setpriv", "--pdeathsig", "KILL", "--", *command],
        cwd=root,
        env={"HOME": str(root), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LLAMA_CACHE": "0"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    watcher = threading.Thread(target=monitor, args=(proc, stop, samples, errors), daemon=True)
    try:
        watcher.start()
        qwen4._wait_ready(proc, socket, stop, time.monotonic() + 180)
        if adapter:
            qwen4._verify_adapter(socket, adapter)
        ask(
            socket,
            payload(dict(messages=[dict(role="user", content="Reply READY.")], max_tokens=6)),
        )
        report["startup_s"] = round(time.monotonic() - started, 2)
        for group, case, grader in items:
            if (samples[-1]["cpu_c"] or 0) >= 93:
                time.sleep(6)
            request = case_payload(group, case, reason)
            if adapter:
                request["lora"] = [{"id": 0, "scale": 1}]
            tick = time.monotonic()
            obj = ask(socket, request)
            row = score(group, case, grader, obj, time.monotonic() - tick)
            row["reasoning"] = "reasoning_effort" in request
            rows.append(row)
            print(json.dumps(row), flush=True)
    finally:
        stop.set()
        proc.terminate()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        watcher.join(timeout=6)
        if errors:
            raise RuntimeError(errors[0])
    report.update(
        summary=summary(rows),
        peak_cpu_c=max((s["cpu_c"] or 0) for s in samples) or None,
        peak_gpu_c=max(s["gpu_c"] for s in samples),
        peak_vram_mib=max(s["used_mib"] for s in samples),
        min_available_mib=min(s["available_mib"] for s in samples),
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", metavar="NEW_REPORT", type=Path)
    mode.add_argument("--compare", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE"))
    parser.add_argument("--model", type=Path, help="Trusted GGUF, first shard")
    parser.add_argument("--adapter", type=Path, help="Trusted matching LoRA GGUF, disables MTP")
    parser.add_argument("--no-mtp", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--holdout", action="store_true")
    selection.add_argument(
        "--inbox-format",
        choices=("current", "previous"),
        help="Replay all ten synthetic Inbox tasks using the selected Chat format",
    )
    selection.add_argument(
        "--screen", action="store_true", help="Three basic fit checks at 8K without MTP"
    )
    reasoning = parser.add_mutually_exclusive_group()
    reasoning.add_argument(
        "--reason",
        action="store_const",
        const="all",
        help="Use bounded reasoning on coding and Inbox cases.",
    )
    reasoning.add_argument(
        "--reason-code",
        dest="reason",
        action="store_const",
        const="coding",
        help="Use bounded reasoning only on coding cases.",
    )
    reasoning.add_argument(
        "--effort",
        dest="reason",
        choices=("low", "high"),
        help="Use current Chat reasoning on every task with the same 3,072-token total ceiling.",
    )
    reasoning.add_argument(
        "--direct",
        dest="reason",
        action="store_const",
        const="direct",
        help="Reproduce the historic unreasoned baseline for comparison only.",
    )
    parser.set_defaults(reason="low")
    args = parser.parse_args()
    if args.compare:
        print(json.dumps(compare(*(json.loads(p.read_text()) for p in args.compare)), indent=2))
        return
    installed = qwen4.assets(qwen4.ABLITERATED_MODEL)
    if not installed:
        parser.error("Installed SC117 runner required")
    runner, current = installed
    weights = (args.model or current).absolute()
    adapter = args.adapter.absolute() if args.adapter else None
    if not weights.is_file() or (
        adapter and (not adapter.is_file() or adapter.stat().st_size > 512 * 1024**2)
    ):
        parser.error("Check weight and adapter paths (maximum adapter size 512 MiB)")
    if args.run.exists() or not args.run.parent.is_dir():
        parser.error("Choose a new filename in an existing directory")
    database = Settings.from_env().database
    with open(str(database) + ".agent.lock", "a") as lock, _sidecar(database, create=True) as warm:
        for stream in (lock, warm):
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with tempfile.TemporaryDirectory(prefix="jarvis-eval-", dir="/tmp") as tmp:
            report = trial(
                Path(tmp),
                runner,
                weights,
                adapter,
                not (args.no_mtp or adapter or args.screen),
                args.reason,
                args.holdout,
                screen=args.screen,
                inbox_format=args.inbox_format,
            )
    with args.run.open("x") as output:
        json.dump(report, output, indent=2)
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
