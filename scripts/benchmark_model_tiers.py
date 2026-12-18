"""Opt-in hardware and JARVIS checks for one installed tier, using synthetic data.

The live library's inference lock prevents competing JARVIS work, but its database
is never opened. Model allocations, process RSS and physical GPU use are reported
separately: none is a substitute for the others.
"""

import argparse
import dataclasses
import fcntl
import json
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import utc_now
from jarvis.import_service import ImportService
from jarvis.model_tiers import PARAMETERS, TIERS
from jarvis.ollama import OllamaClient
from jarvis.streaming import MessageAccumulator


class ModelBusy(RuntimeError):
    pass


def request(base_url, endpoint, body=None):
    with urllib.request.urlopen(
        urllib.request.Request(
            base_url + "/api/" + endpoint,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        ),
        timeout=600,
    ) as response:
        return json.load(response)


def hardware():
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            memory[key + "_bytes"] = int(value.split()[0]) * 1024
    runners = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
            is_runner = len(args) >= 2 and (
                (args[0].endswith(b"ollama") and args[1] == b"runner")
                or args[0].endswith(b"/ollama/llama-server")
            )
            if not is_runner:
                continue
            row = {"pid": int(process.name)}
            for line in (process / "status").read_text().splitlines():
                key, value = line.split(":", 1)
                if key in {"VmRSS", "RssAnon", "RssFile", "VmSwap"}:
                    row[key + "_bytes"] = int(value.split()[0]) * 1024
            runners.append(row)
        except (OSError, ValueError):
            continue
    result = {"system": memory, "runners": runners}
    try:
        result["gpu"] = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=15,
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        result["gpu_error"] = str(exc)
    return result


def benchmark(tier, settings, result, save):
    model = TIERS[tier]["model"]
    loaded = request(settings.ollama_url, "ps").get("models", [])
    if loaded:
        raise ModelBusy("Another model is loaded; retry after existing inference finishes")
    result["before"] = hardware()
    if tier == "heavy" and result["before"]["system"]["MemAvailable_bytes"] < 38_000_000_000:
        raise ModelBusy("Heavy check needs at least 38 GB of available RAM before loading")
    result["model_requested"] = True
    client = OllamaClient(
        settings.ollama_url,
        timeout=600,
        context_tokens=8192,
        response_tokens=512,
        keep_alive="5m",
    )
    start = time.monotonic()
    first = None
    accumulator = MessageAccumulator()
    final = {}
    for chunk in client.chat_stream(
        model,
        [
            {
                "role": "user",
                "content": "Use only these facts: Cedar keeps its notes in SQLite. Its next step is testing backup recovery. Summarize these facts in two short sentences.",
            }
        ],
    ):
        delta = accumulator.add(chunk.get("message", {}))
        if delta and first is None:
            first = time.monotonic() - start
        final = chunk
    answer = accumulator.finish()["content"]
    allocated = next(
        (
            row
            for row in request(settings.ollama_url, "ps")["models"]
            if row.get("name") == model or row.get("model") == model
        ),
        None,
    )
    if allocated is None:
        raise AssertionError("Model did not remain loaded for placement measurement")
    result.update(
        answer=answer,
        seconds=round(time.monotonic() - start, 3),
        first_text_seconds=round(first, 3) if first is not None else None,
        eval_count=final.get("eval_count"),
        eval_tokens_per_second=round(
            final.get("eval_count", 0) * 1e9 / max(1, final.get("eval_duration", 1)), 2
        ),
        ollama_allocation=allocated,
        estimated_cpu_allocation_bytes=allocated["size"] - allocated["size_vram"],
        loaded=hardware(),
    )
    save()
    result["warmup_fact_passed"] = "sqlite" in answer.lower() and "backup" in answer.lower()
    assert allocated.get("context_length") == PARAMETERS["num_ctx"], allocated
    result["placement_requirement_passed"] = (
        allocated["size_vram"] == allocated["size"]
        if tier == "fast"
        else 0.30 <= allocated["size_vram"] / allocated["size"] <= 0.70
        if tier == "balanced"
        else result["estimated_cpu_allocation_bytes"] >= 30_000_000_000
        and allocated["size_vram"] >= 4_000_000_000
    )
    result["runner_resident_bytes"] = sum(
        runner.get("VmRSS_bytes", 0) for runner in result["loaded"]["runners"]
    )
    if tier == "heavy":
        result["resident_ram_requirement_passed"] = (
            result["runner_resident_bytes"] >= 30_000_000_000
        )
        result["placement_requirement_passed"] = (
            result["placement_requirement_passed"] and result["resident_ram_requirement_passed"]
        )
    # Keep synthetic personal memory and source text out of the real library.
    with tempfile.TemporaryDirectory(prefix="jarvis-tier-check-") as directory:
        root = Path(directory)
        test_settings = dataclasses.replace(
            settings,
            home=root,
            workspace=root / "workspace",
            database=root / "test.sqlite3",
            chat_model=model,
            auto_route=False,
            import_watch=False,
            tool_policy="read-only",
        )
        agent = JarvisAgent.create(test_settings)
        note = root / "cedar.txt"
        note.write_text(
            "Cedar project's test codename is Maple Observatory. The next step is testing backup recovery."
        )
        ImportService(test_settings, agent.database).import_path(note)
        agent.database.upsert_memory("test_notebook", "My test notebook is green", "synthetic_test")
        agent.ollama = client
        result["retrieval_trials"] = []
        for trial in range(5):
            conversation = agent.new_conversation(f"Synthetic model-tier check {trial + 1}")
            reply = agent.ask(
                "What is Cedar project's test codename? Cite the supplied source label. Do not use tools.",
                conversation,
                lambda *_: False,
            )
            sources = agent.database.transcript(conversation)["turns"][0]["sources"]
            labels = {source["source_id"] for source in sources}
            fact_labels = {
                source["source_id"]
                for source in sources
                if "Maple Observatory" in source.get("text", "")
            }
            cited = set(re.findall(r"\[([KPRM][0-9a-f]+)\]", reply))
            result["retrieval_trials"].append(
                {
                    "answer": reply,
                    "supplied_labels": sorted(labels),
                    "valid_citation": bool(cited & fact_labels and cited <= labels),
                    "correct_fact": "Maple Observatory" in reply,
                }
            )
            save()
        events = []
        reply = agent.ask(
            "Call current_time and report its result.",
            conversation,
            lambda *_: False,
            on_event=events.append,
        )
        result["tool_roundtrip"] = any(
            event.get("type") == "tool_result"
            and event.get("name") == "current_time"
            and event.get("result", {}).get("ok")
            for event in events
        )
        save()
        reply = agent.ask(
            "What color is my test notebook according to durable memory? Do not use tools.",
            conversation,
            lambda *_: False,
        )
        result["durable_memory_recall"] = "green" in reply.lower()
        save()
    result["quality_checks_passed"] = (
        result["warmup_fact_passed"]
        and result["tool_roundtrip"]
        and result["durable_memory_recall"]
        and all(
            trial["valid_citation"] and trial["correct_fact"]
            for trial in result["retrieval_trials"]
        )
    )
    result["passed"] = result["placement_requirement_passed"] and result["quality_checks_passed"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("tier", choices=TIERS)
    args = parser.parse_args()
    settings = Settings.from_env()
    output = Path(__file__).resolve().parents[1] / "dist" / ("model-tier-" + args.tier + ".json")
    output.parent.mkdir(exist_ok=True)
    result = {
        "tier": args.tier,
        **TIERS[args.tier],
        "started_at": utc_now(),
        "synthetic_data_only": True,
        "passed": False,
    }

    def save():
        temporary = output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(output)

    with open(str(settings.database) + ".agent.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(75) from None
        try:
            benchmark(args.tier, settings, result, save)
        except ModelBusy as exc:
            result["busy"] = True
            result["error"] = str(exc)
        except Exception as exc:
            result["error"] = str(exc)
            raise
        finally:
            if result.get("model_requested"):
                try:
                    request(
                        settings.ollama_url,
                        "generate",
                        {"model": TIERS[args.tier]["model"], "keep_alive": 0},
                    )
                except Exception as exc:
                    result["unload_error"] = str(exc)
            result["finished_at"] = utc_now()
            save()
            if result.get("model_requested"):
                stamp = result["started_at"].replace(":", "").replace("+", "_")
                output.with_name(output.stem + "-" + stamp + ".json").write_text(
                    json.dumps(result, indent=2) + "\n"
                )
            print(json.dumps(result), flush=True)
    if result.get("busy"):
        raise SystemExit(75)
    if not result["passed"]:
        raise SystemExit("Model placement or quality checks failed; see report")


if __name__ == "__main__":
    main()
