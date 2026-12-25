"""Opt-in laptop benchmark for an edited CLI, hidden cases and one bounded repair.

Unload the laptop model first. From the project run
    .venv/bin/python scripts/verify_cli_repair.py --run

The temporary JARVIS instance permits one ledger.py save per stage. All
model-proposed commands are denied. A separate harness checks the exact saved
bytes with fixed Python arguments inside new offline sandbox snapshots.
No model-generated output from executing the program is ever fed back.
"""

import argparse
import fcntl
import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from jarvis import model_controls, qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.task_tools import _CONTINUATION
from jarvis.warm_runner import WarmSlot, _sidecar

NAME = "ledger.py"
MODEL = qwen4.ABLITERATED_MODEL
BASE = (
    "Read signed integer balance changes from positional arguments. Start at zero. "
    "Print three space-separated integers on one line: final balance, lowest balance "
    "including the initial value, and count of transitions from nonnegative to negative "
    "balance. For an empty list of changes print the initial balance twice and zero. "
    "Use only the Python standard library."
)
FEATURE = (
    "Add an optional leading --start N to set the initial balance to any signed integer. "
    "Include that initial balance in the minimum. A negative initial value alone counts as "
    "zero transitions. Preserve the original behavior for calls without --start."
)
# These are harness inputs and independently specified answers, never test code
# supplied by the candidate. At most one failed case is disclosed to the model.
BASE_CASES = (
    ((), "0 0 0"),
    (("3", "4"), "7 0 0"),
    (("-2", "-3", "5", "-1"), "-1 -5 2"),
    (("0", "-1", "0", "1", "-2"), "-2 -2 2"),
)
FEATURE_CASES = (
    (("--start", "-5"), "-5 -5 0"),
    (("--start", "4", "-4", "-2", "-1", "4"), "1 -3 1"),
    (("--start", "-2", "-3", "5", "-1"), "-1 -5 1"),
)
HOLDOUT = (
    (("-6", "-1", "10", "-4", "1", "-2"), "-2 -7 3"),
    (("--start", "-8", "8", "-3", "1", "2", "-4"), "-4 -8 2"),
    (("--start", "9", "1", "-1", "3"), "12 9 0"),
)


def evaluate(sandbox, digest, cases):
    failed = []
    for args, expected in cases:
        result = sandbox.run(
            ["python3", NAME, *args], timeout=4, output_limit=512, expected_files={NAME: digest}
        )
        if result["stopped"]:
            raise RuntimeError("The sandbox stopped a probe. No repair attempted.")
        if result["returncode"] != 0 or result["output"] not in (expected, expected + "\n"):
            failed.append((args, expected))
    return failed


def turn(agent, prompt, *, edit):
    """One new scratch conversation per stage, one narrowly scoped approval."""
    approved = None
    declined = False
    saved = False
    rates = []
    actions = []
    started = time.monotonic()
    first_proposal = None
    cancel = threading.Event()

    def review(name, arguments):
        nonlocal approved, declined, first_proposal
        content = arguments.get("content")
        if (
            approved
            or declined
            or name != "write_file"
            or set(arguments) - {"path", "overwrite", "content"}
            or arguments.get("path") != NAME
            or arguments.get("overwrite", False) is not edit
            or not isinstance(content, str)
            or not content.strip()
            or len(content.encode()) > 12000
            or "\x00" in content
        ):
            declined = True
            return False
        approved = hashlib.sha256(content.encode()).hexdigest()
        first_proposal = round(time.monotonic() - started, 3)
        return True

    def event(item):
        nonlocal saved
        if item["type"] == "tool_result":
            actions.append((item["name"], item["result"]["ok"]))
        if item["type"] == "tool_result" and item["name"] == "write_file":
            saved = item["result"]["ok"]
        if item["type"] == "generation_stats" and item.get("final"):
            rates.append(round(item["tokens_per_second"], 2))

    request = (
        _CONTINUATION + json.dumps(NAME) + "\nRequested change: " + prompt
        if edit
        else "/build Create ledger.py only. " + prompt + " Do not run commands."
    )
    timer = threading.Timer(210, cancel.set)
    timer.daemon = True
    timer.start()
    try:
        agent.ask(
            request,
            agent.new_conversation(),
            review,
            on_event=event,
            model=MODEL,
            cancel=cancel,
            build_review=None if edit else "",
        )
    finally:
        timer.cancel()
    if declined or not approved or not saved or cancel.is_set():
        raise RuntimeError(
            "Did not obtain exactly one approved scratch save. Stopping. "
            f"Stage={'edit' if edit else 'create'}, declined={declined}, actions={actions}"
        )
    return approved, {
        "proposal_s": first_proposal,
        "turn_s": round(time.monotonic() - started, 3),
        "rates": rates,
    }


def exercise():
    """Run only against a fresh database, inbox and scratch workspace."""
    with tempfile.TemporaryDirectory(prefix="jarvis-cli-check-") as folder:
        root = Path(folder)
        settings = Settings(
            root,
            root / "work",
            root / "db.sqlite3",
            "http://127.0.0.1:1",
            MODEL,
            "unused",
            5,
            20,
            import_inbox=root / "empty",
            import_watch=False,
        )
        agent = JarvisAgent.create(settings)
        sandbox = agent.tools.sandbox
        if not sandbox.doctor()[0]:
            raise RuntimeError("An offline command sandbox is required.")
        model_controls.save_token_budget(agent.database, 65536, 4096, native=True)
        agent.warm = WarmSlot(agent.settings.database)
        stages = []
        repaired = False
        started = time.monotonic()

        def grade(stage, digest, cases, timing):
            failed = evaluate(sandbox, digest, cases)
            result = {
                "stage": stage,
                "passed": len(cases) - len(failed),
                "cases": len(cases),
                **timing,
            }
            stages.append(result)
            print(json.dumps(result), flush=True)
            return failed

        try:
            for stage, prompt, cases in (
                ("create", BASE, BASE_CASES),
                ("extend", FEATURE, BASE_CASES + FEATURE_CASES),
            ):
                digest, timing = turn(agent, prompt, edit=stage == "extend")
                failed = grade(stage, digest, cases, timing)
                if failed and not repaired:
                    repaired = True
                    args, expected = failed[0]
                    fix = (
                        "Fix the existing balance calculation. "
                        + BASE
                        + (" " + FEATURE if stage == "extend" else "")
                        + f" For the arguments {json.dumps(args)} the exact required line is {expected!r}."
                    )
                    digest, timing = turn(agent, fix, edit=True)
                    failed = grade("repair", digest, cases, timing)
                if failed:
                    break
            else:
                failed = grade("holdout", digest, HOLDOUT, {})
            return {
                "success": not failed,
                "needed_repair": repaired,
                "stages": stages,
                "total_s": round(time.monotonic() - started, 3),
            }
        finally:
            agent.warm.drop(shutdown=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", action="store_true", help="Use the local laptop model in a scratch workspace."
    )
    if not parser.parse_args().run:
        parser.print_help()
        return
    config = Settings.from_env()
    if config.tool_policy != "ask" or not qwen4.assets(MODEL):
        raise SystemExit("Local SC117 and approval-based workspace access are required.")
    try:
        fd = os.open(
            str(config.database) + ".agent.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _sidecar(config.database, create=True) as idle:
                fcntl.flock(idle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            report = exercise()
    except BlockingIOError:
        raise SystemExit("Finish active work and unload the laptop model first.") from None
    print(json.dumps(report))
    if not report["success"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
