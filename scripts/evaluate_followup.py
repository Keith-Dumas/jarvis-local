"""Bounded synthetic follow-up checks; never opens the personal database.

Fake mode measures retrieval, prompt preservation, and historical snapshots,
not model reasoning. Live mode adds one two-turn trial with an installed local
model under the personal library's inference lock; only synthetic data appears
in reports. Neither mode substitutes a simulated old implementation.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import json
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from evaluate_memory_recall import ensure_idle

from jarvis.agent import JarvisAgent
from jarvis.citations import labels
from jarvis.config import Settings
from jarvis.import_service import ImportService
from jarvis.ollama import OllamaClient, OllamaError
from jarvis.routing import available_memory_gib, minimum_memory_gib

QUESTION = "What are the next steps for Project Cedar?"
FOLLOWUPS = ("continue", "tell me more", "what next")
OLD_FACT = "Project Cedar next step: repair the export parser."
NEW_FACT = "Project Cedar current next step: add import preview."
DISTRACTOR = "Continue piano practice, tell me more about piano, what next in piano lessons?"


class RecordingProvider:
    def __init__(self, model, live=None):
        self.model = model
        self.live = live
        self.received = []

    def models(self):
        return self.live.models() if self.live else [self.model]

    def embed(self, model, texts):
        # This challenge deliberately measures lexical retrieval. It does not
        # seed synthetic embeddings or call the real embedding model.
        raise OllamaError("Synthetic fixture has no embeddings")

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.received.append(json.loads(json.dumps(messages)))
        if self.live:
            yield from self.live.chat_stream(model, messages, tools, cancel)
        else:
            yield {"message": {"content": "Synthetic retrieval probe."}, "done": True}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(path)


def wait_for_live_readiness(settings, model):
    """Pace the fixture around asynchronous keep_alive=0 unload, under its lock."""
    start = time.monotonic()
    deadline = start + 30
    floor = minimum_memory_gib(model)
    state = {"ready": False, "minimum_memory_gib": floor, "poll_errors": 0}
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with urllib.request.urlopen(
                settings.ollama_url + "/api/ps",
                timeout=min(2, remaining),
            ) as response:
                running = json.load(response)
        except (TimeoutError, urllib.error.URLError) as exc:
            state["poll_errors"] += 1
            state["last_poll_error"] = type(exc).__name__
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            continue
        names = [item["name"] for item in running["models"]]
        available = available_memory_gib()
        state.update(running_models=names, available_memory_gib=available)
        if not names and available >= floor:
            state["ready"] = True
            break
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    state["seconds"] = round(time.monotonic() - start, 3)
    return state


def import_message(settings, service, filename, content, title):
    path = settings.home / filename
    path.write_text(
        json.dumps(
            {
                "title": title,
                "thread_path": filename,
                "participants": [{"name": "Rowan"}],
                "messages": [
                    {
                        "sender_name": "Rowan",
                        "timestamp_ms": 1700000000000,
                        "content": content,
                    }
                ],
            }
        )
    )
    service.import_path(path)


def trial(actual, model, followup, live=False):
    with tempfile.TemporaryDirectory(prefix="jarvis-followup-evaluation-") as directory:
        root = Path(directory)
        settings = dataclasses.replace(
            actual,
            home=root,
            workspace=root / "workspace",
            database=root / "db.sqlite3",
            import_inbox=root / "inbox",
            import_watch=False,
            auto_route=False,
            chat_model=model,
            tool_policy="read-only",
            max_tool_rounds=2,
            response_tokens=512,
            keep_alive="0",
        )
        agent = JarvisAgent.create(settings)
        provider = RecordingProvider(
            model,
            OllamaClient(
                actual.ollama_url,
                timeout=120,
                context_tokens=settings.context_tokens,
                response_tokens=settings.response_tokens,
                keep_alive="0",
            )
            if live
            else None,
        )
        agent.ollama = provider
        agent.retriever.ollama = provider
        service = ImportService(settings, agent.database)
        import_message(settings, service, "cedar.json", OLD_FACT, "Project Cedar")
        import_message(settings, service, "piano.json", DISTRACTOR, "Piano lessons")
        conversation = agent.new_conversation("Synthetic follow-up retrieval")
        start = time.monotonic()
        events = []
        initial = agent.ask(QUESTION, conversation, lambda *_: False, model=model)
        previous_sources = agent.database.transcript(conversation)["turns"][0]["sources"]
        # The follow-up must obtain current evidence, not copy the saved snapshot.
        with agent.database.connect() as connection:
            connection.execute(
                "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) "
                "WHERE content=?",
                (OLD_FACT,),
            )
        import_message(settings, service, "cedar-new.json", NEW_FACT, "Project Cedar current")
        pacing = wait_for_live_readiness(actual, model) if live else None
        if pacing is not None and not pacing["ready"]:
            failure = RuntimeError("Local inference remained busy after bounded unload/RAM wait")
            failure.pacing = pacing
            raise failure
        answer = agent.ask(
            followup, conversation, lambda *_: False, on_event=events.append, model=model
        )
        transcript = agent.database.transcript(conversation)
        current_sources = transcript["turns"][-1]["sources"]
        supplied = "\n".join(source["text"] for source in current_sources)
        final_prompt = next(
            message["content"]
            for message in reversed(provider.received[-1])
            if message["role"] == "user"
        )
        user_messages = [
            message["content"]
            for message in agent.database.history(conversation)
            if message["role"] == "user"
        ]
        checks = {
            "initial_cedar_evidence": any(OLD_FACT in s["text"] for s in previous_sources),
            "current_cedar_evidence": NEW_FACT in supplied,
            "unrelated_piano_excluded": "piano" not in supplied.lower(),
            "withdrawn_evidence_excluded": OLD_FACT not in supplied,
            "original_followup_passed_to_model": final_prompt == followup,
            "original_followup_persisted": user_messages == [QUESTION, followup],
            "prior_source_snapshot_unchanged": transcript["turns"][0]["sources"]
            == previous_sources,
            "two_complete_turns": len(transcript["turns"]) == 2
            and all(turn["status"] == "complete" for turn in transcript["turns"]),
        }
        cited = labels(answer)
        available_labels = {s["source_id"] for s in current_sources}
        current_labels = {s["source_id"] for s in current_sources if NEW_FACT in s["text"]}
        quality = {
            "new_next_step_in_answer": "add import preview" in answer.lower(),
            "old_next_step_in_answer": "repair the export parser" in answer.lower(),
            "unrelated_piano_in_answer": "piano" in answer.lower(),
            "current_evidence_cited": bool(cited & current_labels),
            "unsupported_citations": sorted(cited - available_labels),
        }
        return {
            "followup": followup,
            "initial_answer": initial,
            "answer": answer,
            "checks": checks,
            "retrieval_passed": all(checks.values()),
            "answer_quality": quality if live else None,
            "answer_quality_scope": "One synthetic trial, not general model accuracy"
            if live
            else None,
            "seconds": round(time.monotonic() - start, 3),
            "live_interturn_pacing": pacing,
            "inference_calls": len(provider.received) if live else 0,
            "provider_probe_calls": len(provider.received) if not live else 0,
            "initial_sources": previous_sources,
            "current_sources": current_sources,
            "route": next((event for event in events if event["type"] == "route"), {}),
            "events": events,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fake", "live"), default="fake")
    parser.add_argument("--model", default="jarvis-fast:latest")
    parser.add_argument("--report", type=Path, default=Path("dist/followup-evaluation.json"))
    parser.add_argument("--require-pass", action="store_true")
    args = parser.parse_args()
    actual = Settings.from_env()
    report = {
        "synthetic_data_only": True,
        "real_database_opened": False,
        "real_database_mutated": False,
        "mode": args.mode,
        "model": args.model,
        "tool_round_limit": 2,
        "response_token_limit": 512,
        "live_interturn_readiness_wait_limit_seconds": 30,
        "scope": "Fresh lexical retrieval for exact short follow-ups; not general model reasoning",
        "fixture": {
            "question": QUESTION,
            "initial_fact": OLD_FACT,
            "updated_fact": NEW_FACT,
            "distractor": DISTRACTOR,
        },
        "status": "running",
        "cases": [],
    }
    write_report(args.report, report)
    try:
        with contextlib.ExitStack() as stack:
            if args.mode == "live":
                ensure_idle(actual)
                lock = stack.enter_context(open(str(actual.database) + ".agent.lock", "a"))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args.model not in OllamaClient(actual.ollama_url, timeout=10).models():
                    raise ValueError("Requested local model is not installed")
            for followup in FOLLOWUPS[:1] if args.mode == "live" else FOLLOWUPS:
                result = trial(actual, args.model, followup, live=args.mode == "live")
                report["cases"].append(result)
                write_report(args.report, report)
                print(json.dumps({"followup": followup, "checks": result["checks"]}), flush=True)
        report["status"] = "complete"
        report["summary"] = {
            "retrieval_passed": sum(case["retrieval_passed"] for case in report["cases"]),
            "trials": len(report["cases"]),
        }
    except BaseException as exc:
        report["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        report["evaluation_error"] = {"type": type(exc).__name__, "message": str(exc)}
        if hasattr(exc, "pacing"):
            report["evaluation_error"]["live_interturn_pacing"] = exc.pacing
        write_report(args.report, report)
        raise
    write_report(args.report, report)
    print(json.dumps(report["summary"]), flush=True)
    if args.require_pass and not all(case["retrieval_passed"] for case in report["cases"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
