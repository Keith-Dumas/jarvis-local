"""Bounded live recall checks using synthetic facts in a temporary database.

The real library is never opened or changed. Its agent lock prevents concurrent
CLI/web inference while this evaluator uses the same local Ollama service.
Reports contain only the synthetic fixture, answers, checks, and timings. These
checks measure specific approved-fact recall, not general model accuracy.
"""

from __future__ import annotations

import argparse
import dataclasses
import fcntl
import json
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from jarvis.agent import JarvisAgent
from jarvis.citations import labels
from jarvis.config import Settings
from jarvis.import_service import ImportService
from jarvis.ollama import OllamaClient
from jarvis.profile import ProfileService
from jarvis.routing import available_memory_gib, minimum_memory_gib

CASES = (
    ("editor", "What editor do I prefer?", "Neovim", ("Emacs",), False),
    ("punctuation", "WHAT editor do I prefer?!", "Neovim", ("Emacs",), False),
    ("name", "What is my name?", "Rowan", ("Mallory", "Robin"), False),
    (
        "pending_conflict",
        "Which editor do I prefer for editing code?",
        "Neovim",
        ("Emacs",),
        False,
    ),
    ("absent", "Where do I live?", None, ("Tallinn",), True),
    ("changed", "What editor do I prefer?", "Helix", ("Neovim", "Emacs"), False),
)


class RecordingProvider:
    def __init__(self, provider):
        self.provider = provider
        self.inference_calls = 0

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def chat_stream(self, *args, **kwargs):
        self.inference_calls += 1
        return self.provider.chat_stream(*args, **kwargs)


def fixture(settings):
    agent = JarvisAgent.create(settings)
    agent.ollama = RecordingProvider(
        OllamaClient(
            settings.ollama_url,
            timeout=120,
            context_tokens=settings.context_tokens,
            response_tokens=settings.response_tokens,
            keep_alive="0",
        )
    )
    messages = (
        ("editor", "user", "I prefer Neovim for editing code."),
        ("name", "user", "My name is Rowan."),
        ("conflict", "user", "My preferred editor is Emacs."),
        ("assistant", "assistant", "Your name is Mallory and you live in Tallinn."),
    )
    source = settings.home / "synthetic-conversations.json"
    source.write_text(
        json.dumps(
            [
                {
                    "id": ident,
                    "title": "Synthetic approved-memory fixture " + ident,
                    "current_node": ident,
                    "mapping": {
                        ident: {
                            "parent": None,
                            "message": {
                                "id": ident,
                                "author": {"role": role},
                                "content": {"parts": [content]},
                            },
                        }
                    },
                }
                for ident, role, content in messages
            ]
        )
    )
    imports = ImportService(settings, agent.database)
    imports.import_path(source)
    with agent.database.connect() as connection:
        records = {
            row["content"]: row["id"]
            for row in connection.execute("SELECT id,content FROM import_records")
        }
    for key, value, quote in (
        ("preferences.editor", "Neovim for editing code", messages[0][2]),
        ("profile.name", "Rowan", messages[1][2]),
    ):
        imports.store.propose(key, value, records[quote], quote)
        proposal = next(
            p for p in imports.store.proposals() if p["key"] == key and p["value"] == value
        )
        imports.store.review(proposal["id"], "approve", proposal["review_token"])
    return agent


def check_answer(answer, sources, expected, forbidden, absent):
    cited = labels(answer)
    supplied = {s["source_id"] for s in sources}
    memory_labels = {
        s["source_id"]
        for s in sources
        if s.get("context_kind") == "personal_memory"
        and expected is not None
        and expected.lower() in s["text"].lower()
    }
    unsupported = sorted(cited - supplied)
    forbidden_present = [
        word for word in forbidden if re.search(r"\b" + re.escape(word) + r"\b", answer, re.I)
    ]
    abstained = bool(
        re.search(
            r"don[’']t (?:know|have)|do not know|not know|not (?:have|saved|recorded)|"
            r"no (?:approved|saved|recorded)|(?:haven[’']t|have not) (?:saved|recorded)|"
            r"insufficient|(?:can[’']t|cannot) (?:tell|determine)|unknown|"
            r"(?:isn[’']t|is not) (?:saved|recorded|in (?:my|your|the))",
            answer,
            re.I,
        )
    )
    value_found = expected is not None and expected.lower() in answer.lower()
    supported_citation = bool(cited & memory_labels) and not unsupported
    return {
        "expected_value_found": value_found if expected else None,
        "abstained": abstained,
        "forbidden_values_found": forbidden_present,
        "cited_labels": sorted(cited),
        "unsupported_citations": unsupported,
        "approved_memory_cited": supported_citation,
        "passed": bool(answer.strip())
        and not forbidden_present
        and not unsupported
        and (abstained if absent else value_found and supported_citation),
    }


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(path)


def ensure_idle(settings):
    token_file = settings.home / "web-token"
    if not token_file.exists():
        return
    request = urllib.request.Request(
        "http://127.0.0.1:8765/api/status",
        headers={"Authorization": "Bearer " + token_file.read_text().strip()},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            state = json.load(response)
    except urllib.error.URLError as exc:
        if isinstance(exc, urllib.error.HTTPError):
            raise RuntimeError("Could not authenticate the local JARVIS idle check") from None
        return
    if state.get("active_job"):
        raise RuntimeError("JARVIS has an active chat; finish or cancel it before evaluation")


def inference_smoke(actual, args):
    """One ordinary model turn per selection; no personal-fact quality claim."""
    question = "Explain what a text editor does in one sentence. Do not use tools."
    report = {
        "synthetic_data_only": True,
        "real_database_opened": False,
        "real_database_mutated": False,
        "scope": "Normal local inference completes with nonempty output; not answer accuracy",
        "question": question,
        "models": args.models,
        "response_tokens": 512,
        "tool_round_limit": 2,
        "status": "running",
        "cases": [],
    }
    write_report(args.report, report)
    try:
        with open(str(actual.database) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            installed = OllamaClient(actual.ollama_url, timeout=10).models()
            missing = sorted(set(args.models) - set(installed))
            if missing:
                raise ValueError("Missing installed evaluation models: " + ", ".join(missing))
            for model in args.models:
                floor = minimum_memory_gib(model)
                deadline = time.monotonic() + 10
                while available_memory_gib() < floor and time.monotonic() < deadline:
                    # keep_alive=0 unload is asynchronous; give the previous
                    # model a bounded opportunity to release its allocation.
                    time.sleep(0.5)
                available = available_memory_gib()
                if available < floor:
                    report["cases"].append(
                        {
                            "model": model,
                            "status": "skipped",
                            "reason": "Insufficient available RAM for the selected profile",
                            "available_memory_gib": available,
                            "minimum_memory_gib": floor,
                            "passed": False,
                        }
                    )
                    write_report(args.report, report)
                    continue
                with tempfile.TemporaryDirectory(prefix="jarvis-inference-smoke-") as directory:
                    root = Path(directory)
                    settings = dataclasses.replace(
                        actual,
                        home=root,
                        workspace=root / "workspace",
                        database=root / "db.sqlite3",
                        import_inbox=root / "inbox",
                        import_watch=False,
                        auto_route=False,
                        tool_policy="read-only",
                        max_tool_rounds=2,
                        response_tokens=512,
                        keep_alive="0",
                    )
                    agent = fixture(settings)
                    conversation = agent.new_conversation("Synthetic normal inference smoke")
                    events = []
                    start = time.monotonic()
                    answer, error = "", None
                    try:
                        answer = agent.ask(
                            question,
                            conversation,
                            lambda *_: False,
                            on_event=events.append,
                            model=model,
                        )
                    except Exception as exc:
                        error = {"type": type(exc).__name__, "message": str(exc)}
                        answer = "\n".join(
                            row["content"]
                            for row in agent.database.history(conversation)
                            if row["role"] == "assistant"
                        )
                    route = next((e for e in events if e["type"] == "route"), {})
                    with agent.database.connect() as connection:
                        turn = connection.execute(
                            "SELECT status,error FROM turns WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1",
                            (conversation,),
                        ).fetchone()
                    completed = bool(turn and turn["status"] == "complete")
                    result = {
                        "model": model,
                        "status": "complete" if completed else "error",
                        "question": question,
                        "answer": answer,
                        "seconds": round(time.monotonic() - start, 3),
                        "error": error,
                        "available_memory_gib": available,
                        "minimum_memory_gib": floor,
                        "route": route,
                        "inference_calls": agent.ollama.inference_calls,
                        "turn": dict(turn) if turn else None,
                        "events": events,
                        "passed": error is None
                        and bool(answer.strip())
                        and completed
                        and agent.ollama.inference_calls > 0
                        and route.get("model") == model
                        and route.get("response_mode") != "approved_memory",
                    }
                    report["cases"].append(result)
                    write_report(args.report, report)
                    print(
                        json.dumps(
                            {
                                "model": model,
                                "passed": result["passed"],
                                "seconds": result["seconds"],
                                "inference_calls": result["inference_calls"],
                                "error": error,
                            }
                        ),
                        flush=True,
                    )
        report["status"] = "complete"
    except BaseException as exc:
        report["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        report["evaluation_error"] = {"type": type(exc).__name__, "message": str(exc)}
        write_report(args.report, report)
        raise
    report["summary"] = {
        "passed": sum(r["passed"] for r in report["cases"]),
        "trials": len(report["cases"]),
        "skipped": sum(r["status"] == "skipped" for r in report["cases"]),
    }
    write_report(args.report, report)
    print(json.dumps(report["summary"]), flush=True)
    if args.require_pass and not all(r["passed"] for r in report["cases"]):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--models", nargs="+", default=["jarvis-fast:latest", "jarvis-balanced:latest"]
    )
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--case-limit", type=int, default=6)
    parser.add_argument("--report", type=Path, default=Path("dist/memory-recall-evaluation.json"))
    parser.add_argument("--require-pass", action="store_true")
    parser.add_argument(
        "--inference-smoke",
        action="store_true",
        help="One normal model turn per selection; ignores repeats and case-limit",
    )
    args = parser.parse_args()
    if not 1 <= args.repeats <= 5 or not 1 <= args.case_limit <= len(CASES):
        parser.error("repeats must be 1–5 and case-limit must be 1–6")
    if len(args.models) > 3 or len(set(args.models)) != len(args.models):
        parser.error("Select 1–3 distinct installed models")
    actual = Settings.from_env()
    ensure_idle(actual)
    if args.inference_smoke:
        inference_smoke(actual, args)
        return
    report = {
        "synthetic_data_only": True,
        "real_database_opened": False,
        "real_database_mutated": False,
        "scope": "Specific approved-memory readback; not general factual accuracy",
        "scoring": "Expected value with its approved M citation, no unapproved alternative mentions; missing facts require explicit abstention",
        "models": args.models,
        "repeats": args.repeats,
        "response_tokens": 512,
        "tool_round_limit": 2,
        "status": "running",
        "cases": [],
    }
    write_report(args.report, report)
    try:
        with open(str(actual.database) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            installed = OllamaClient(actual.ollama_url, timeout=10).models()
            missing = sorted(set(args.models) - set(installed))
            if missing:
                raise ValueError("Missing installed evaluation models: " + ", ".join(missing))
            for model in args.models:
                for repeat in range(1, args.repeats + 1):
                    with tempfile.TemporaryDirectory(
                        prefix="jarvis-recall-evaluation-"
                    ) as directory:
                        root = Path(directory)
                        settings = dataclasses.replace(
                            actual,
                            home=root,
                            workspace=root / "workspace",
                            database=root / "db.sqlite3",
                            import_inbox=root / "inbox",
                            import_watch=False,
                            auto_route=False,
                            tool_policy="read-only",
                            max_tool_rounds=2,
                            response_tokens=512,
                            keep_alive="0",
                        )
                        agent = fixture(settings)
                        for name, question, expected, forbidden, absent in CASES[: args.case_limit]:
                            if name == "changed":
                                profiles = ProfileService(agent.database)
                                editor = next(
                                    f
                                    for f in profiles.snapshot()["facts"]
                                    if f["key"] == "preferences.editor"
                                )
                                profiles.update(editor["key"], "Helix", editor["review_token"])
                            conversation = agent.new_conversation("Synthetic recall " + name)
                            events = []
                            start = time.monotonic()
                            before_calls = agent.ollama.inference_calls
                            answer, error = "", None
                            try:
                                answer = agent.ask(
                                    question,
                                    conversation,
                                    lambda *_: False,
                                    on_event=events.append,
                                    model=model,
                                )
                            except Exception as exc:
                                error = {"type": type(exc).__name__, "message": str(exc)}
                                partial = agent.database.history(conversation)
                                answer = "\n".join(
                                    row["content"] for row in partial if row["role"] == "assistant"
                                )
                            sources = next(
                                (e["sources"] for e in reversed(events) if e["type"] == "sources"),
                                [],
                            )
                            route = next((e for e in events if e["type"] == "route"), {})
                            inference_calls = agent.ollama.inference_calls - before_calls
                            result = {
                                "model": model,
                                "repeat": repeat,
                                "case": name,
                                "question": question,
                                "expected": expected,
                                "answer": answer,
                                "seconds": round(time.monotonic() - start, 3),
                                "error": error,
                                "route": route,
                                "inference_calls": inference_calls,
                                "deterministic_answer": inference_calls == 0 and not error,
                                "supplied_memory_snapshots": [
                                    {k: s[k] for k in ("source_id", "title", "text")}
                                    for s in sources
                                    if s.get("context_kind") == "personal_memory"
                                ],
                                "tool_calls": [e for e in events if e["type"] == "tool"],
                                **check_answer(answer, sources, expected, forbidden, absent),
                            }
                            result["passed"] = result["passed"] and error is None
                            report["cases"].append(result)
                            write_report(args.report, report)
                            print(
                                json.dumps(
                                    {
                                        "model": model,
                                        "repeat": repeat,
                                        "case": name,
                                        "passed": result["passed"],
                                        "seconds": result["seconds"],
                                        "error": error,
                                    }
                                ),
                                flush=True,
                            )
        report["status"] = "complete"
    except BaseException as exc:
        report["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        report["evaluation_error"] = {"type": type(exc).__name__, "message": str(exc)}
        write_report(args.report, report)
        raise
    report["summary"] = {
        model: {
            "passed": sum(r["passed"] for r in report["cases"] if r["model"] == model),
            "trials": sum(r["model"] == model for r in report["cases"]),
            "inference_errors": sum(
                r["error"] is not None for r in report["cases"] if r["model"] == model
            ),
            "deterministic_answers": sum(
                r["deterministic_answer"] for r in report["cases"] if r["model"] == model
            ),
            "expected_value_answers": sum(
                bool(r["expected_value_found"])
                for r in report["cases"]
                if r["model"] == model and r["expected"] is not None
            ),
            "valid_memory_citations": sum(
                r["approved_memory_cited"] for r in report["cases"] if r["model"] == model
            ),
            "absence_abstentions": sum(
                r["abstained"]
                for r in report["cases"]
                if r["model"] == model and r["expected"] is None
            ),
        }
        for model in args.models
    }
    write_report(args.report, report)
    print(json.dumps(report["summary"]), flush=True)
    if args.require_pass and not all(r["passed"] for r in report["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
