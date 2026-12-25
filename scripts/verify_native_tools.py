"""Optional Qwen catalog check on synthetic prompts. Never execute a generated call."""

import argparse
import fcntl
import json
import sys
import tempfile
import threading
from pathlib import Path
from time import monotonic

from jarvis import qwen4
from jarvis.config import Settings
from jarvis.streaming import MessageAccumulator, StreamError
from jarvis.tools import INTEGRITY_GUIDE, ToolExecutor
from jarvis.warm_runner import release_idle

# Ask for a single exact call first, then test routing without naming a function.
FIXTURES = {
    "frame_prompt": {"mode": "video", "model": "wan22", "idea": "A sailboat at dawn"},
    "workspace_checksum": {"path": "sample.txt"},
    "workspace_compare": {"left": "sample.txt", "right": "second.txt"},
    "read_file": {"path": "sample.txt"},
    "write_file": {"path": "sample.txt", "content": "sample"},
    "run_command": {"argv": ["pwd"]},
    "remember": {"key": "units", "value": "metric"},
    "search_knowledge": {"query": "sample"},
    "inbox_archive_coverage": {"path": "sample.zip"},
    "inbox_preview": {"path": "sample.zip"},
    "inbox_move": {"path": "sample.zip", "sha256": "ab" * 32},
    "inbox_ingest": {"path": "sample.zip", "sha256": "ab" * 32},
    "inbox_undo": {"id": 3},
    "learning_prepare_qwen4": {"digest": "ab" * 32},
}
QUESTIONS = {
    "frame_prompt": 'Rewrite this idea as a Frame Studio video prompt with wan22. The exact idea is "A sailboat at dawn".',
    "workspace_checksum": "Find the SHA-256 of sample.txt in my workspace.",
    "workspace_compare": "Are sample.txt and second.txt identical in my workspace? Do not read their contents into chat.",
    "runtime_resources": "How much RAM and VRAM are available right now?",
    "library_status": "How many indexed records and saved memories do I have?",
    "security_host": "Is this PC reporting any failed services or a pending restart?",
    "security_network": "How many bytes per second is my main network connection receiving?",
    "security_devices": "How many devices in my saved router snapshot are unrecognized?",
    "security_alerts": "How many failed SSH sign-ins did my local monitor see over the last 15 minutes?",
}


def check(turn, executor, name, question, required, schemas):
    messages = [
        {
            "role": "system",
            "content": "You are a local JARVIS assistant. Call one listed tool to answer the request. Do not invent results. No commentary. "
            + INTEGRITY_GUIDE,
        },
        {"role": "user", "content": question},
    ]
    acc = MessageAccumulator()
    try:
        for chunk in turn.chat_stream(messages, schemas, required_tool=required, greedy=True):
            acc.add(chunk["message"])
        calls = acc.finish().get("tool_calls", [])
        if len(calls) != 1:
            return "call_count"
        selected = calls[0]["function"]
        if selected["name"] != name:
            return "different_tool"
        args = selected["arguments"]
        executor._validate(executor._definitions[name], args)
        return "pass" if args == FIXTURES.get(name, {}) else "different_arguments"
    except (ValueError, PermissionError):
        return "invalid_arguments"
    except StreamError as exc:
        if turn.cancel.is_set() or turn.pressure.is_set():
            raise
        if isinstance(exc, qwen4.ResponseLimit):
            return "reply_limit"
        return "stream_error_" + type(exc).__name__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        action="store_true",
        help="Use the local model slot. Releases an idle web model first.",
    )
    parser.add_argument("--original", action="store_true", help="Use the original Qwen 4 profile.")
    options = parser.parse_args()
    if not options.run:
        parser.error("Pass --run with an idle system. No generated operation will be executed.")
    model = qwen4.MODEL if options.original else qwen4.ABLITERATED_MODEL
    if not qwen4.assets(model):
        parser.error("This local Qwen 4 profile is unavailable.")
    db = Settings.from_env().database
    started = monotonic()
    passed = total = 0
    with tempfile.TemporaryDirectory() as temp, open(str(db) + ".agent.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release_idle(db)
        # A schema-only executor, with no library, inbox, or security service.
        executor = ToolExecutor(Path(temp), None, None, inbox=object())
        executor.bind_security(lambda _: {})
        schemas = executor.schemas
        with qwen4.ModelTurn(
            threading.Event(), context=16384, response_tokens=200, timeout=120, model=model
        ) as turn:
            for name in executor.catalog_access():
                args = json.dumps(FIXTURES.get(name, {}), separators=(",", ":"))
                status = check(
                    turn,
                    executor,
                    name,
                    f"Use {name} with exactly these arguments: {args}",
                    name,
                    schemas,
                )
                print("exact", name, status, flush=True)
                total += 1
                passed += status == "pass"
            for name, question in QUESTIONS.items():
                status = check(turn, executor, name, question, None, schemas)
                print("natural", name, status, flush=True)
                total += 1
                passed += status == "pass"
    print(
        json.dumps(
            dict(passed=passed, total=total, seconds=round(monotonic() - started, 2), executed=0)
        )
    )
    return int(passed != total)


if __name__ == "__main__":
    sys.exit(main())
