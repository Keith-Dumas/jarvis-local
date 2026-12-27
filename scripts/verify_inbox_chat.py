"""Opt-in Qwen checks with synthetic conversations and a reopened memory store.

The ordinary JARVIS model must be idle and unloaded. The disposable agent has
no real imports or workspace, uses no remote provider and denies every action.
"""

import argparse
import fcntl
import json
import os
import tempfile
from pathlib import Path
from time import monotonic

from jarvis import model_controls, qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.import_service import ImportService
from jarvis.inbox_lookup import lookup
from jarvis.warm_runner import WarmSlot, _sidecar


def exercise(root):
    model = qwen4.ABLITERATED_MODEL
    settings = Settings(
        root,
        root / "work",
        root / "test.db",
        "http://127.0.0.1:1",
        model,
        "unused",
        4,
        20,
        import_watch=False,
        import_inbox=root / "inbox",
        tool_policy="read-only",
    )
    agent = JarvisAgent.create(settings)
    model_controls.save_token_budget(agent.database, 65536, 4096, native=True)
    service = ImportService(settings, agent.database)
    path = settings.inbox / "conversations.json"
    path.parent.mkdir(exist_ok=True)
    messages = {}
    parent = None
    for key, role, text in [
        ("u", "user", "I chose copper for the Skylark project."),
        ("b", "assistant", "I would suggest indigo for the Skylark project instead."),
        ("x", "user", "The Cedar exhibit is booked for Tuesday."),
        ("y", "assistant", "Can we use Thursday for the Cedar exhibit?"),
        ("z", "user", "Correction: the Cedar exhibit is now booked for Friday."),
    ]:
        messages[key] = {
            "parent": parent,
            "message": {
                "id": key,
                "author": {"role": role},
                "content": {"parts": [text]},
                "create_time": 1750000000 + len(messages) * 3600,
            },
        }
        parent = key
    path.write_text(
        json.dumps(
            [
                {
                    "id": "synthetic",
                    "title": "Sample projects",
                    "mapping": messages,
                    "current_node": parent,
                }
            ]
        )
    )
    if service.import_path(path)["status"] != "complete":
        raise RuntimeError("Fixture import did not complete")
    items = lookup(agent.database, settings.inbox, "Skylark", "chatgpt", True)
    if len(items) != 1 or items[0]["role"] != "user":
        raise RuntimeError("Unexpected sender selection")
    label = items[0]["source_id"]
    pair = lookup(agent.database, settings.inbox, "Cedar", "chatgpt", True)
    if len(pair) != 2 or not all(s["author_is_self"] and s["occurred_at"] for s in pair):
        raise RuntimeError("Missing dated fixture messages")
    pair.sort(key=lambda s: s["occurred_at"], reverse=True)
    labels = [s["source_id"] for s in pair]
    # Save one distinctive fact and bury it below the previous recency cutoff.
    # Reopen the application before the first model request. No prompt cache
    # or prior conversation can supply this value.
    agent.database.upsert_memory("projects.rainspire.room", "Rainspire meets in room F604.")
    for i in range(150):
        agent.database.upsert_memory(f"sample.{i}", "Archive shelf for spare binders.")
    agent = JarvisAgent.create(settings)
    agent.warm = WarmSlot(settings.database)
    checks = [
        (
            "older_fact",
            "What room does Rainspire meet in? Use the approved memory. Give its room number and bracketed source label.",
        ),
        (
            "selected_correction",
            f"/inbox chatgpt mine {','.join(labels)}: Cedar\nWhich weekday did I finally book for the exhibit? Give the final weekday and cite only that correction.",
        ),
        (
            "inbox",
            f"/inbox chatgpt mine {label}: Skylark\nWhich metal did I choose? Give the name and its exact bracketed citation.",
        ),
        (
            "automatic",
            "Start with x=7. Repeat x=(x*3+1)%17 exactly three times. Final x? Return only the final answer as a bare value, no units, punctuation, explanation or Markdown.",
        ),
    ]
    success = True
    try:
        for case, prompt in checks:
            cid = agent.new_conversation()
            events = []
            start = monotonic()
            answer = agent.ask(prompt, cid, lambda *_: False, model=model, on_event=events.append)
            route = next(event for event in events if event["type"] == "route")
            sources = next(event["sources"] for event in events if event["type"] == "sources")
            ok = not any(event["type"] == "tool" for event in events)
            if case == "older_fact":
                facts = [s for s in sources if s.get("title") == "projects.rainspire.room"]
                ok &= (
                    len(facts) == 1 and "F604" in answer and f"[{facts[0]['source_id']}]" in answer
                )
            elif case == "selected_correction":
                ok &= [s["source_id"] for s in sources] == labels
                ok &= (
                    "friday" in answer.lower()
                    and "thursday" not in answer.lower()
                    and f"[{labels[0]}]" in answer
                    and labels[1] not in answer
                )
            elif case == "inbox":
                ok &= (
                    "copper" in answer.lower()
                    and "indigo" not in answer.lower()
                    and f"[{label}]" in answer
                )
                ok &= [s["source_id"] for s in sources] == [label]
            else:
                ok &= route.get("reasoning") == "low" and answer.strip() == "15"
            success &= ok
            print(
                json.dumps(
                    dict(
                        case=case,
                        passed=ok,
                        seconds=round(monotonic() - start, 2),
                        answer=answer[:180],
                    )
                ),
                flush=True,
            )
    finally:
        agent.warm.drop(shutdown=True)
    return success


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    if not parser.parse_args().run:
        parser.print_help()
        return
    config = Settings.from_env()
    if not qwen4.assets(qwen4.ABLITERATED_MODEL):
        raise SystemExit("Local Qwen 4 SC117 is required.")
    fd = os.open(
        str(config.database) + ".agent.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "w") as lock, tempfile.TemporaryDirectory() as folder:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _sidecar(config.database, create=True) as idle:
            fcntl.flock(idle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not exercise(Path(folder)):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
