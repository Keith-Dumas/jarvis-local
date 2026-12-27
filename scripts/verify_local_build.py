"""Exercise Build here with real Qwen, an empty library and exact scratch-only approvals.

Run with the laptop model unloaded. No web requests by default. The optional
page case authorizes a single anonymous GET of https://example.org/ only.
"""

import argparse
import fcntl
import http.client
import json
import secrets
import tempfile
import threading
import time
from pathlib import Path

from jarvis import ai_apps, build_shelf, model_controls, qwen4, reasoning
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.warm_runner import _sidecar
from jarvis.web import LocalServer, WebApp

URL = "https://example.org/"
PYTHON_TASK = (
    "Create tally.py in the workspace root. Do not create any other files. "
    "Write a standard-library Python CLI. Accept signed integers as arguments and print "
    "just their sum, or 0 if no arguments. Add --self-test to actually test the logic, "
    "print PASS and exit with code 0. Run python3 tally.py --self-test before finishing."
)
RUST_TASK = (
    "Create tally.rs in the workspace root. Do not create any other files. "
    "Write a single-file Rust CLI that sums signed integer arguments with the standard "
    "library. Print only the total. Compile using rustc tally.rs. Do not run it."
)
PAGE_TASK = (
    "Create page.py in the workspace root. Do not create any other files. "
    f"First use read_page on {URL} and then save a Python script that prints only the "
    "exact page heading you read. Run python3 page.py. No network calls in the file."
)


def permit(name, args, path, web):
    if name == "write_file":
        return args.get("path") == path and len(args.get("content", "")) < 32000
    if name == "run_command":
        return args.get("cwd", ".") == "." and args.get("argv") in (
            ["python3", path, "--self-test"],
            ["python3", path],
            ["python3", "-m", "py_compile", path],
            ["rustc", path],
        )
    return web and name == "read_page" and args == {"url": URL}


def run_case(app, path, prompt, probes):
    start = time.monotonic()
    info = app.start_build(prompt)
    job = app.jobs[info["id"]]
    job.attached.set()
    checks = []
    approved = []
    command = None
    target = {
        "tally.py": (["python3", path, "--self-test"], "PASS"),
        "page.py": (["python3", path], "Example Domain"),
        "tally.rs": (["rustc", path], None),
    }[path]
    rates = []
    read = False
    try:
        while True:
            event = job.events.get(timeout=280)
            kind = event["type"]
            if kind == "approval":
                name = event["name"]
                allow = permit(name, event["arguments"], path, path == "page.py" and not read)
                app.approvals.resolve(event["id"], event["digest"], allow)
                if allow:
                    approved.append(name)
                    if name == "run_command":
                        command = event["arguments"]["argv"]
                print(json.dumps({"task": path, "tool": name, "approved": allow}), flush=True)
            if kind == "generation_stats" and event.get("final"):
                rates.append(round(event["tokens_per_second"], 2))
            if kind == "tool_result":
                if event["name"] == "write_file" and event["result"]["ok"]:
                    checks.clear()
                if not event["result"]["ok"]:
                    if event["name"] == "run_command":
                        command = None
                    continue
                if event["name"] == "read_page":
                    read = "Example Domain" in event["result"]["result"]
                if event["name"] == "run_command":
                    output = event["result"]["result"]["output"].strip()
                    if command == target[0] and (target[1] is None or output == target[1]):
                        checks.append(command)
                    command = None
            if kind == "error":
                raise RuntimeError(event["error"])
            if kind == "done":
                break
    finally:
        job.request_cancel()
        job.done.wait(5)
    actual = []
    for args, expected in probes:
        res = app.agent.tools.sandbox.run(["python3", path, *args], timeout=5)
        actual.append(
            res["returncode"] == 0 and not res["stopped"] and res["output"].strip() == expected
        )
    ok = (
        (app.agent.settings.workspace / path).is_file()
        and "write_file" in approved
        and checks
        and all(actual)
        and (path != "page.py" or read)
    )
    print(
        json.dumps(
            dict(
                task=path,
                passed=bool(ok),
                probes=actual,
                seconds=round(time.monotonic() - start, 2),
                rates=rates,
                verified_commands=checks,
                page=read,
            )
        ),
        flush=True,
    )
    return bool(ok)


def check_think(app, effort):
    prompt = (
        "Start with x=7. Repeat x=(x*3+1)%17 exactly three times. Final x? "
        "Return only the final answer as a bare value, no units, punctuation, explanation or Markdown."
    )
    reasoning.save_effort(app.agent.settings.home, effort)
    info = app.start(prompt, None, model=qwen4.ABLITERATED_MODEL)
    job = app.jobs[info["id"]]
    job.attached.set()
    routed = False
    while True:
        event = job.events.get(timeout=180)
        if event["type"] == "route":
            routed = event.get("reasoning") == effort
        elif event["type"] == "approval":
            app.approvals.resolve(event["id"], event["digest"], False)
        elif event["type"] == "done":
            ok = routed and event["answer"].strip() == "15"
            print(
                json.dumps(
                    {
                        "task": "think",
                        "level": effort,
                        "passed": ok,
                        "routed": routed,
                        "answer": event["answer"][:50],
                    }
                ),
                flush=True,
            )
            return ok
        elif event["type"] == "error":
            raise RuntimeError(event["error"])


def check_ai_app(app):
    """Test a real model's design, save and reopen in the disposable workspace."""

    def request(task, design=False):
        studio = app.prompt_studio
        job = studio.start_app(task=task, device="local", revision="", design=design)
        deadline = time.monotonic() + 230
        while time.monotonic() < deadline:
            row = studio.status(job["id"], False)
            if row["status"] != "running":
                if row["status"] != "done":
                    raise RuntimeError(row.get("message", "AI app stopped"))
                return row
            time.sleep(0.15)
        studio.status(job["id"], True)
        raise RuntimeError("AI app timed out")

    idea = (
        "Make an uppercase converter with one text input and one button. "
        "The only action returns the uppercase version of the input exactly, with no other text."
    )
    design = request(ai_apps.design_task(app, idea, None, None), design=True)
    plan = app.app_saves.plan(design["spec"], "upper")
    if (
        plan["entry"] != "apps/upper.jarvis.json"
        or ai_apps.parse_design(plan["source"]) != design["spec"]
    ):
        raise RuntimeError("Unexpected save plan")
    app.app_saves.save(plan["token"], plan["digest"], True)
    [item] = build_shelf.snapshot(app.agent)["builds"]
    reopened = ai_apps.open_app(app.agent, item["id"])
    if reopened["entry"] != plan["entry"] or reopened["spec"] != design["spec"]:
        raise RuntimeError("Saved app differs from preview")
    action = request(ai_apps.run_task(reopened["spec"], ["Maple 42"], 0))
    ok = action["answer"].strip() == "MAPLE 42"
    print(
        json.dumps(
            {
                "task": "app",
                "reopened": True,
                "passed": ok,
                "design_s": design["seconds"],
                "action_s": action["seconds"],
                "answer": action["answer"][:50],
            }
        ),
        flush=True,
    )
    return ok


def check_voice(server):
    """Use real HTTP, the private model and an empty scratch profile. No phone required."""
    app = server.app
    model_controls.save_policy(app.agent.database, "qwen4_abliterated")
    key = secrets.token_urlsafe(32)
    path = app.agent.settings.home / "voice-key"
    with path.open("x") as file:
        path.chmod(0o600)
        file.write(key)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def request(name, body=None):
        c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=22)
        shortcut = name == "voice/ask"
        headers = {"Content-Type": "application/json"}
        if shortcut:
            headers["X-Jarvis-Voice"] = key
        else:
            headers["Authorization"] = "Bearer " + app.token
        try:
            c.request(
                "POST" if body else "GET",
                "/api/" + name,
                json.dumps(body) if body else None,
                headers,
            )
            r = c.getresponse()
            raw = r.read()
            if r.status != 200 or r.getheader("Cache-Control") != "no-store":
                raise RuntimeError("Voice endpoint or cache policy check failed")
            return raw.decode() if shortcut else json.loads(raw)
        finally:
            c.close()

    def ask(text):
        started = time.monotonic()
        first = request("voice/ask", {"text": text})
        elapsed = time.monotonic() - started
        info = request("voice")
        while info["state"] == "working" and time.monotonic() - started < 165:
            time.sleep(0.25)
            info = request("voice")
        spoken = request("voice/ask", {"text": "status"})
        print(
            json.dumps(
                dict(
                    task="voice",
                    state=info["state"],
                    first_s=round(elapsed, 2),
                    completed_s=round(time.monotonic() - started, 2),
                    deferred=first != spoken,
                )
            ),
            flush=True,
        )
        return info, spoken

    try:
        info, spoken = ask(
            "I have 5 baskets with 7 apples each. I give away 6 apples. "
            "How many are left? Give just the number."
        )
        if info["state"] != "done" or spoken.strip(" .") != "29":
            raise RuntimeError("Voice answer failed")
        next_info, follow = ask("I eat two more apples. How many are left? Give just the number.")
        if (
            info["conversation_id"] != next_info["conversation_id"]
            or next_info["state"] != "done"
            or follow.strip(" .") != "27"
        ):
            raise RuntimeError("Voice follow-up failed")
        target = app.agent.settings.workspace / "sample.txt"
        pending, _ = ask(
            "Use write_file to create sample.txt containing only the word BLUEBIRD. "
            "Do not run commands or create any other files."
        )
        action = pending.get("approval")
        if (
            not action
            or action["name"] != "write_file"
            or target.exists()
            or action["arguments"].get("path") != "sample.txt"
            or action["arguments"].get("content", "").strip() != "BLUEBIRD"
            or action["arguments"].get("overwrite")
            or not action.get("write_review")
        ):
            raise RuntimeError("Voice approval preview failed")
        request("approve", dict(id=action["id"], digest=action["digest"], allow=True))
        if (
            not app.jobs[pending["id"]].done.wait(120)
            or request("voice")["state"] != "done"
            or not target.is_file()
            or target.read_text().strip() != "BLUEBIRD"
        ):
            raise RuntimeError("Approved scratch file missing or incorrect")
        print(json.dumps({"task": "voice", "followup": True, "approved_write": True}), flush=True)
    finally:
        server.shutdown()
        worker.join(3)
        path.unlink(missing_ok=True)


def run(root, with_page=False, think_only=False, app_only=False, voice_only=False):
    settings = Settings(
        root,
        root / "work",
        root / "test.db",
        "http://127.0.0.1:1",
        qwen4.ABLITERATED_MODEL,
        "unused",
        8,
        20,
        import_watch=False,
        import_inbox=root / "empty",
    )
    agent = JarvisAgent.create(settings)
    if not agent.tools.sandbox.doctor()[0]:
        raise RuntimeError("An offline sandbox is required")
    model_controls.save_token_budget(agent.database, 65536, 32768, native=True)
    app = WebApp(agent)
    with LocalServer(("127.0.0.1", 0), app) as server:
        if voice_only:
            check_voice(server)
            return
        if app_only:
            if not check_ai_app(app):
                raise RuntimeError("AI app check failed")
            return
        if think_only:
            results = [check_think(app, level) for level in ("low", "high")]
            if not all(results):
                raise RuntimeError("Reasoning check failed")
            return
        checks = [
            run_case(
                app,
                "tally.py",
                PYTHON_TASK,
                [
                    ([], "0"),
                    (["-3", "7", "17"], "21"),
                    (["100", "-102"], "-2"),
                    (["0", "0"], "0"),
                    (["--self-test"], "PASS"),
                ],
            )
        ]
        if agent.tools.sandbox.rust_available():
            checks.append(run_case(app, "tally.rs", RUST_TASK, []))
        if with_page:
            checks.append(run_case(app, "page.py", PAGE_TASK, [([], "Example Domain")]))
        if not all(checks):
            raise RuntimeError("Some local model checks failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--with-page", action="store_true")
    mode.add_argument(
        "--app-only", action="store_true", help="Design, save, reopen and run one AI app."
    )
    mode.add_argument(
        "--think-only",
        action="store_true",
        help="Check Low and High reasoning in a temporary Chat profile.",
    )
    mode.add_argument(
        "--voice-only",
        action="store_true",
        help="Check two spoken turns and a reviewed scratch file through the shortcut API.",
    )
    args = parser.parse_args()
    database = Settings.from_env().database
    with open(str(database) + ".agent.lock", "a") as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _sidecar(database, create=True) as idle:
            fcntl.flock(idle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(Path(tmp), args.with_page, args.think_only, args.app_only, args.voice_only)
