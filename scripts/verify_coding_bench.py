"""Score three synthetic repairs without executing model output.

Use --model local for native tool calls. Compare --model local-text with
--worker NAME for the same two-letter tasks over independent inference.
"""

import argparse
import json
import operator
import os
import resource
import sqlite3
import threading
import time
from bisect import bisect_left, bisect_right
from collections import deque
from contextlib import closing
from itertools import product

from benchmark_nodes import idle_only

from jarvis import qwen4
from jarvis.agent_nodes import Registry
from jarvis.config import Settings
from jarvis.streaming import generation_stats

CONTEXT = 32768
LABELS = ("A", "B", "C")
SUBMIT = {
    "type": "function",
    "function": {
        "name": "submit_patch",
        "description": "Submit the two option letters that fix the code.",
        "parameters": {
            "type": "object",
            "properties": {
                name: {"type": "string", "enum": list(LABELS)} for name in ("first", "second")
            },
            "required": ["first", "second"],
            "additionalProperties": False,
        },
    },
}


def pagination(first, second):
    # Only these fixed SQL fragments enter SQLite. The model supplies no SQL.
    condition = (
        "score < :s OR (score = :s AND id > :i)",
        "(score, id) < (:s, :i)",
        "score <= :s AND id > :i",
    )[first]
    order = ("score DESC, id DESC", "score ASC, id ASC", "score DESC, id ASC")[second]
    rows = [(3, 5), (1, 5), (6, -1), (4, 8), (2, 0), (7, 5), (5, 0)]
    expected = sorted(rows, key=lambda r: (-r[1], r[0]))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE scores (id INTEGER PRIMARY KEY, score INTEGER NOT NULL)")
        db.executemany("INSERT INTO scores VALUES (?,?)", rows)
        query = f"SELECT id, score FROM scores WHERE {condition} ORDER BY {order} LIMIT 2"
        for pos, (i, s) in enumerate(expected):
            yield db.execute(query, {"i": i, "s": s}).fetchall() == expected[pos + 1 : pos + 3]


def windows(first, second):
    expired = (
        lambda j, i, w: j < i - w,
        lambda j, i, w: j <= i - w + 1,
        lambda j, i, w: j <= i - w,
    )[first]
    remove = (operator.le, operator.lt, operator.gt)[second]
    for xs in product((-2, 0, 3), repeat=4):
        for w in range(1, len(xs) + 1):
            q = deque()
            result = []
            for i, x in enumerate(xs):
                while q and expired(q[0], i, w):
                    q.popleft()
                while q and remove(xs[q[-1]], x):
                    q.pop()
                q.append(i)
                if i + 1 >= w:
                    result.append(q[0])
            expected = [max(range(j, j + w), key=xs.__getitem__) for j in range(len(xs) - w + 1)]
            yield result == expected


def scheduling(first, second):
    count = (bisect_left, bisect_right, lambda *args: 0)[first]
    update = (
        lambda dp, k, w: max(dp[-1], dp[k] + w),
        lambda dp, k, w: dp[k] + w,
        lambda dp, k, w: max(dp[-1], w),
    )[second]
    jobs = [(0, 2, 4), (1, 2, 6), (2, 4, 3), (3, 4, 1), (0, 5, 10), (4, 6, 8)]
    for mask in range(1 << len(jobs)):
        chosen = [job for i, job in enumerate(jobs) if mask & (1 << i)]
        ends = [end for _, end, _ in chosen]
        dp = [0]
        for i, (start, end, weight) in enumerate(chosen):
            k = count(ends, start, 0, i)
            dp.append(update(dp, k, weight))
        # Independent exhaustive oracle. Intervals may touch, never overlap.
        expected = 0
        for bits in product((0, 1), repeat=len(chosen)):
            picked = [job for bit, job in zip(bits, chosen) if bit]
            if all(x[1] <= y[0] for x, y in zip(picked, picked[1:])):
                expected = max(expected, sum(x[2] for x in picked))
        yield dp[-1] == expected


TASKS = (
    (
        pagination,
        """SQLite scores(id INTEGER PRIMARY KEY, score INTEGER NOT NULL).
Fetch the next two rows after cursor (score=:s, id=:i). Higher scores rank first.
Break ties by smaller id first. The cursor must not repeat.
SELECT id,score FROM scores WHERE [first] ORDER BY [second] LIMIT 2
first A: score < :s OR (score = :s AND id > :i)
first B: (score, id) < (:s, :i)
first C: score <= :s AND id > :i
second A: score DESC, id DESC
second B: score ASC, id ASC
second C: score DESC, id ASC""",
    ),
    (
        windows,
        """Python. Return the earliest index of the maximum in each window
of w consecutive numbers, 1 <= w <= len(xs).
q = deque()
for i,x in enumerate(xs):
    while q and [first]: q.popleft()
    while q and [second]: q.pop()
    q.append(i)
    if i+1 >= w: yield q[0]
first A: q[0] < i-w
first B: q[0] <= i-w+1
first C: q[0] <= i-w
second A: xs[q[-1]] <= x
second B: xs[q[-1]] < x
second C: xs[q[-1]] > x""",
    ),
    (
        scheduling,
        """Python. Maximize total weight of compatible intervals [start,end).
Jobs are sorted by end time. Touching intervals are compatible. Weights are positive.
ends = [end for _,end,_ in jobs]
dp = [0]
for i,(start,end,w) in enumerate(jobs):
    k = [first]
    dp.append([second])
return dp[-1]
first A: bisect_left(ends,start,0,i)
first B: bisect_right(ends,start,0,i)
first C: 0
second A: max(dp[-1],dp[k]+w)
second B: dp[k]+w
second C: max(dp[-1],w)""",
    ),
)


def selection(message):
    calls = message.get("tool_calls", [])
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        return None
    function = calls[0].get("function")
    if not isinstance(function, dict):
        return None
    args = function.get("arguments")
    if (
        function.get("name") != "submit_patch"
        or not isinstance(args, dict)
        or set(args) != {"first", "second"}
    ):
        return None
    if args["first"] not in LABELS or args["second"] not in LABELS:
        return None
    return LABELS.index(args["first"]), LABELS.index(args["second"])


def score(check, choice, start):
    elapsed = time.monotonic() - start
    checks = list(check(*choice)) if choice is not None else []
    return {
        "task": check.__name__,
        "valid_format": choice is not None,
        "passed": bool(checks) and all(checks),
        "checks_passed": sum(checks),
        "checks_run": len(checks),
        "elapsed_s": round(elapsed, 3),
    }


def text_prompt(code):
    return (
        "Fill both blanks. Output only two uppercase letters (A, B or C), first then "
        "second, with no spaces or explanation.\n" + code
    )


def text_selection(text):
    pair = text.strip()
    if len(pair) != 2 or any(letter not in LABELS for letter in pair):
        return None
    return tuple(LABELS.index(letter) for letter in pair)


def measure(turn, check, code, *, text=False):
    if text:
        prompt, options = text_prompt(code), {}
    else:
        prompt = "Fill both blanks. Call submit_patch once with the two letters only.\n" + code
        options = dict(tools=[SUBMIT], required_tool="submit_patch")
    start = time.monotonic()
    parts = []
    for event in turn.chat_stream([{"role": "user", "content": prompt}], **options):
        if text:
            parts.append(event["message"].get("content", ""))
            if event["message"].get("tool_calls"):
                raise RuntimeError("Unexpected tool call in text-only benchmark")
        if event["done"]:
            break
    else:
        raise RuntimeError("Incomplete coding challenge response")
    choice = text_selection("".join(parts)) if text else selection(event["message"])
    return {
        **score(check, choice, start),
        "valid_call": None if text else choice is not None,
        "prompt_tokens": event.get("timings", {}).get("prompt_n"),
        "prompt_ms": event.get("timings", {}).get("prompt_ms"),
        **(generation_stats(event) or {}),
    }


def report(**metrics):
    print(json.dumps(metrics, allow_nan=False), flush=True)


def run_tasks(model, start, solve):
    results = []
    for check, code in TASKS:
        result = solve(check, code)
        report(model=model, **result)
        results.append(result)
    passed = sum(row["passed"] for row in results)
    report(
        model=model,
        tasks_passed=passed,
        tasks=len(results),
        valid_calls=sum(row["valid_call"] is True for row in results),
        valid_formats=sum(row["valid_format"] for row in results),
        checks_passed=sum(row["checks_passed"] for row in results),
        checks_run=sum(row["checks_run"] for row in results),
        elapsed_s=round(time.monotonic() - start, 3),
    )
    return passed == len(results)


def worker_benchmark(name, settings):
    # Only the explicitly selected registry entry receives the synthetic text.
    # The worker owns its own lease. No laptop model or database is needed.
    registry = Registry(settings)
    start = time.monotonic()
    item = next((r for r in registry.registrations() if r["id"] == name), None)
    if not item:
        raise ValueError("Choose an enrolled worker")
    status = registry.probe(item, fresh=True)
    if not status["online"] or "coding" not in status["capabilities"]:
        raise ValueError("The selected coding worker is unavailable")
    model = status["model"]
    report(
        model=model,
        compute="worker",
        worker=name,
        format="text",
        probe_s=round(time.monotonic() - start, 3),
    )
    cancel = threading.Event()

    def solve(check, code):
        task_start = time.monotonic()
        result = registry.ask(name, text_prompt(code), cancel, limit=1024)
        return {
            **score(check, text_selection(result["answer"]), task_start),
            "valid_call": None,
            "tokens_per_second": result["tokens_per_second"],
            "request_bytes": result["request_bytes"],
            "response_bytes": result["response_bytes"],
        }

    return run_tasks(model, start, solve)


def benchmark(profile, settings):
    if profile not in ("local", "local-text"):
        raise ValueError("Choose local, local-text or an explicit --worker")
    text = profile == "local-text"
    model = qwen4.ABLITERATED_MODEL
    with (
        idle_only(settings.database),
        qwen4.ModelTurn(
            threading.Event(), context=CONTEXT, response_tokens=1024, timeout=1200, model=model
        ) as turn,
    ):
        start = time.monotonic()
        turn._grow(CONTEXT, start + 1200)
        if turn.window != CONTEXT or turn.compute != "local":
            raise RuntimeError("Unexpected compute mode or context. No prompts sent.")
        report(
            model=model,
            compute=turn.compute,
            context=turn.window,
            format="text" if text else "tool",
            load_s=round(time.monotonic() - start, 3),
        )
        return run_tasks(model, start, lambda check, code: measure(turn, check, code, text=text))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--model",
        choices=("local", "local-text"),
        help="SC117 on the laptop, using a required tool call or two-letter text answers.",
    )
    target.add_argument("--worker", metavar="NAME", help="One registered SSH coding agent.")
    options = parser.parse_args()
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    settings = Settings.from_env()
    if options.worker is not None:
        try:
            passed = worker_benchmark(options.worker, settings)
        except ValueError as exc:
            raise SystemExit(f"Benchmark aborted. {exc}") from None
    else:
        passed = benchmark(options.model, settings)
    if not passed:
        raise SystemExit("One or more coding repairs failed validation.")


if __name__ == "__main__":
    main()
