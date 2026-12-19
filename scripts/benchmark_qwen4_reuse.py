"""Opt-in Qwen 4 benchmark with changing synthetic evidence and one private warm slot."""

import fcntl
import json
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from jarvis import model_controls, qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.warm_runner import WarmSlot, _sidecar

CASES = (("cedar", "137256"), ("spruce", "792564"), ("oak", "591374"), ("larch", "807454"))


def check_counts(turn, tools):
    if not hasattr(turn, "_legacy_tokenizer"):
        return
    for label, extra, size in (
        ("unicode", {}, 1),
        ("tools", {"tools": tools}, 1),
        ("long", {"tools": tools}, 3000),
        ("reason", {"reasoning_effort": "low"}, 1),
    ):
        params = dict(
            model=turn.model,
            messages=[{"role": "user", "content": "Café 🪴 水. " * size}],
            max_tokens=768,
            stream=True,
            timings_per_token=True,
            **extra,
        )
        if "reasoning_effort" not in params:
            params["chat_template_kwargs"] = {"enable_thinking": False}
        payload = json.dumps(params, ensure_ascii=False).encode()
        elapsed = {False: [], True: []}
        for order in ((False, True), (True, False), (False, True)):
            results = []
            for legacy in order:
                start = time.perf_counter()
                results.append(turn._prompt_tokens(payload, legacy=legacy))
                elapsed[legacy].append(1000 * (time.perf_counter() - start))
            if None in results or results[0] != results[1]:
                raise RuntimeError(f"Disagreement for {label}: {results}")
        print(
            json.dumps(
                dict(
                    fixture=label,
                    tokens=results[0],
                    native_count=turn._legacy_tokenizer is None,
                    median_ms=round(statistics.median(elapsed[False]), 2),
                    legacy_ms=round(statistics.median(elapsed[True]), 2),
                )
            ),
            flush=True,
        )


def run(root):
    model = qwen4.ABLITERATED_MODEL
    settings = Settings(
        root,
        root / "work",
        root / "test.db",
        "http://127.0.0.1:1",
        model,
        "unused",
        2,
        20,
        import_watch=False,
        import_inbox=root / "inbox",
    )
    agent = JarvisAgent.create(settings)
    model_controls.save_token_budget(agent.database, qwen4.MAX_CONTEXT, 32768, native=True)
    chat = agent.new_conversation()
    agent.warm = WarmSlot(settings.database)
    timings = {}

    def stream(model, messages, tools, cancel, *, native_turn, **kwargs):
        for index, event in enumerate(native_turn.chat_stream(messages, tools, greedy=True)):
            if index > 64:
                raise RuntimeError("Expected a short recall answer")
            if event["done"]:
                timings.update(event["timings"])
            yield event

    try:
        first_text = []
        for index, (name, code) in enumerate(CASES):
            hit = dict(
                title=name,
                source_id="K" + str(index) * 16,
                path="demo.txt",
                start_line=1,
                end_line=1,
                text=f"The {name} check number is {code}.",
            )
            timings.clear()
            start = time.perf_counter()

            def observe(event):
                if event["type"] == "delta" and len(first_text) == index:
                    first_text.append(round(1000 * (time.perf_counter() - start)))

            with (
                patch.object(agent.retriever, "search", return_value=[hit]),
                patch.object(agent.ollama, "chat_stream", side_effect=stream),
                patch.object(agent.tools, "execute", side_effect=AssertionError("Unexpected tool")),
            ):
                answer = agent.ask(
                    f"What is the {name} check number? Reply with just the six digits, without any other text.",
                    chat,
                    lambda *_: False,
                    on_event=observe,
                    model=model,
                )
            idle = agent.warm.snapshot()
            if (
                not idle
                or len(first_text) != index + 1
                or not {"cache_n", "prompt_n"} <= timings.keys()
            ):
                raise RuntimeError(
                    "This check needs a warm GPU runner with llama.cpp cache timings."
                )
            print(
                json.dumps(
                    dict(
                        turn=index + 1,
                        first_ms=first_text[-1],
                        correct=answer.strip() == code,
                        window=idle["context_tokens"],
                        prompt_ms=round(timings["prompt_ms"]),
                        reused=timings["cache_n"],
                        processed=timings["prompt_n"],
                    )
                ),
                flush=True,
            )
            if answer.strip() != code:
                raise RuntimeError("Synthetic recall failed")
        print(json.dumps(dict(warm_median_ms=statistics.median(first_text[1:]))), flush=True)
        check_counts(agent.warm.turn, agent.tools.schemas)
    finally:
        agent.warm.drop(shutdown=True)


def main():
    database = Settings.from_env().database
    with open(str(database) + ".agent.lock", "a") as lock, tempfile.TemporaryDirectory() as folder:
        # Never displace somebody's active or parked model for a benchmark.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with _sidecar(database) as sidecar:
                fcntl.flock(sidecar, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            pass
        run(Path(folder))


if __name__ == "__main__":
    main()
