"""Submit explicit text tasks to the local JARVIS agent API. See AGENT_CLIENT.md."""

import argparse
import http.client
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

PORT = 8765
TOKEN_FILE = Path.home() / ".local/share/jarvis/agent-client-token"
JOB_ID = re.compile("[0-9a-f]{32}")
MAX_RESPONSE = 2 * 1024 * 1024
# This scoped client also runs as a standalone file without the JARVIS package.
MAX_TASK_SECONDS = 4 * 60 * 60
MAX_WAIT_SECONDS = MAX_TASK_SECONDS + 120


class ClientError(Exception):
    """Only fixed, safe messages should reach the caller."""


class ClientBusy(ClientError):
    """The server explicitly rejected a submission before starting it."""

    message = "A task, chat or load is already running"


def _busy_response(response):
    # Only this exact, single-field rejection may escape the generic error.
    if response.headers.get_content_type() != "application/json":
        return False
    try:
        raw = response.read(257)
        return len(raw) <= 256 and json.loads(raw.decode(), object_pairs_hook=tuple) == (
            ("error", ClientBusy.message),
        )
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse otherwise repeats arbitrary values supplied on the command line.
        raise ValueError("Invalid arguments. See --help. Send task text via standard input.")


def parse_args(argv):
    parser = Arguments(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="Show devices and the latest client job ID.")
    commands.add_parser(
        "inspect", help="Read a local report about the latest client task without sending it."
    )
    for name, help_text in (
        ("run", "Submit one task from standard input."),
        ("ask", "Submit once from standard input and wait for the final text answer as JSON."),
    ):
        command = commands.add_parser(name, help=help_text, allow_abbrev=False)
        modes = ("solo", "lead", "delegate")
        command.add_argument(
            "--mode",
            choices=modes if name == "ask" else (*modes, "parallel", "review"),
            default="solo",
            help="Default solo. Select peers explicitly for other modes."
            if name == "ask"
            else "Default solo. Review also sends the laptop draft to selected agents.",
        )
        command.add_argument(
            "--agent", action="append", default=[], help="Explicit remote ID. Repeat for peers."
        )
        command.add_argument(
            "--lead-style",
            choices=("auto", "fast", "thorough", "recheck"),
            help="Optional Laptop leads strategy.",
        )
        command.add_argument(
            "--deadline", type=int, help="Cancel task after 10–14400 seconds. Default 900."
        )
    for name, help_text in (
        ("job", "Read a single job snapshot."),
        ("wait", "Poll for a terminal result without resubmitting."),
        ("cancel", "Request cancellation of this client job."),
    ):
        command = commands.add_parser(name, help=help_text, allow_abbrev=False)
        command.add_argument("id", help="Job ID returned by run.")
        if name == "wait":
            command.add_argument(
                "--timeout", type=int, default=900, help="Seconds, 1–14520. Default 900."
            )
    args = parser.parse_args(argv)
    if hasattr(args, "id") and not JOB_ID.fullmatch(args.id):
        raise ValueError("Expected a 32-character lowercase hexadecimal job ID.")
    if args.action == "wait" and not 1 <= args.timeout <= MAX_WAIT_SECONDS:
        raise ValueError(f"Choose a wait timeout from 1 to {MAX_WAIT_SECONDS} seconds.")
    if args.action in ("run", "ask"):
        if args.deadline is not None and not 10 <= args.deadline <= MAX_TASK_SECONDS:
            raise ValueError(f"Choose a task deadline from 10 to {MAX_TASK_SECONDS} seconds.")
        if args.lead_style and args.mode != "lead":
            raise ValueError("--lead-style requires --mode lead.")
        peers = args.agent
        if args.lead_style == "recheck" and (
            (args.deadline is not None and args.deadline < 120)
            or not any(peer != "iphone" for peer in peers)
        ):
            raise ValueError("Double-check requires a PC and a deadline of at least 120 seconds.")
        if (
            (args.mode == "solo") != (not peers)
            or (args.mode == "delegate" and len(peers) != 1)
            or len(peers) > 4
            or len(set(peers)) != len(peers)
            or any(
                name in {"auto", "local", "laptop"}
                or not re.fullmatch("[a-z][a-z0-9_-]{0,25}", name)
                for name in peers
            )
        ):
            if args.action == "ask":
                raise ValueError(
                    "Solo takes no agents. Delegate takes one. Lead takes 1–4 distinct remote IDs."
                )
            raise ValueError(
                "Solo takes no agents. Delegate takes one. Lead, parallel and review take 1–4 distinct remote IDs."
            )
    return args


def token():
    # Open a single descriptor before checking the actual file. Never fall back to
    # the unrestricted web token or look up credentials in arguments or environment.
    try:
        fd = os.open(TOKEN_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and info.st_nlink == 1
                and not info.st_mode & 0o077
                and info.st_size <= 257
            ):
                raw = handle.read(258)
                if re.fullmatch(rb"[a-zA-Z0-9_-]{32,256}\n?", raw):
                    return raw.strip().decode("ascii")
    except OSError:
        pass
    raise ClientError(
        "Start JARVIS and check ownership and private permissions on agent-client-token."
    )


def request(path, body=None, timeout=15):
    key = token()
    if body:
        prompts = body.get("guest_prompts")
        if key in body.get("prompt", "") or (
            isinstance(prompts, dict)
            and any(isinstance(value, str) and key in value for value in prompts.values())
        ):
            raise ClientError("Remove credentials from the task.")
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    # http.client connects directly. It never reads proxy variables or follows redirects.
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        connection.request("POST" if payload else "GET", "/api/agents" + path, payload, headers)
        with connection.getresponse() as response:
            if response.status == 403:
                raise ClientError("Agent access denied. Check the scoped token and service.")
            if response.status == 400:
                if path == "/run":
                    if payload is not None and _busy_response(response):
                        raise ClientBusy(ClientBusy.message)
                    raise ClientError(
                        "Task rejected. Check credentials in text, active tasks and device status."
                    )
                raise ClientError("Job rejected. Check status for the latest client job ID.")
            if response.status != (202 if path == "/run" else 200):
                raise ClientError("Unexpected HTTP status. Check JARVIS status before retrying.")
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE or response.headers.get_content_type() != "application/json":
                raise ClientError("Unexpected response from JARVIS.")
            result = json.loads(raw.decode())
            if not isinstance(result, dict) or key in json.dumps(result, allow_nan=False):
                raise ClientError("Invalid or sensitive response from JARVIS.")
            return result
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise ClientError("Cannot read JARVIS response. Check status before retrying.") from None
    finally:
        connection.close()


def execute(args):
    if args.action == "inspect":
        report = request("/inspection").get("report")
        if not isinstance(report, str) or not 1 <= len(report) <= 3000:
            raise ClientError("Invalid inspection report.")
        return {"report": report}, 0
    if args.action == "status":
        data = request("")
        if not isinstance(data.get("agents"), list):
            raise ClientError("Invalid agent list.")
        return {"agents": data["agents"], "job": data.get("job")}, 0
    if args.action in ("run", "ask"):
        try:
            prompt = sys.stdin.read(12001)
            prompt.encode()
        except UnicodeError:
            raise ValueError("Send UTF-8 text.") from None
        if not prompt.strip() or len(prompt) > 12000:
            raise ValueError("Send 1–12,000 characters of task text on standard input.")
        payload = dict(prompt=prompt, mode=args.mode, agents=args.agent, allow_tools=False)
        if args.lead_style:
            payload["lead_style"] = args.lead_style
        if args.deadline is not None:
            payload["deadline_s"] = args.deadline
        data = request("/run", payload)
        if not isinstance(data.get("id"), str) or not JOB_ID.fullmatch(data["id"]):
            raise ClientError("Invalid job ID in reply. Check status before retrying.")
        if args.action == "ask":
            return ask(args, data["id"])
        return {"id": data["id"]}, 0
    if args.action == "cancel":
        if request("/cancel", {"id": args.id}).get("ok") is not True:
            raise ClientError("Cancellation was not confirmed. Check the job.")
        return {"id": args.id, "ok": True}, 0

    return poll(args.id, getattr(args, "timeout", 15), wait_for_result=args.action == "wait")


def poll(job_id, timeout, *, wait_for_result):
    deadline = time.monotonic() + timeout
    interval = 0.1
    known = 0
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return {"id": job_id, "error": "Wait timed out. No cancellation was sent."}, 4
        wait = wait_for_result and left > 1.25
        path = "/job?id=" + job_id + ("&wait=1" if wait else "")
        if wait and known:
            path += "&known=" + str(known)
        job = request(path, timeout=min(15, left))
        if (
            job.get("id") != job_id
            or job.get("status") not in ("running", "done", "error", "cancelled")
            or job.get("requests")
        ):
            raise ClientError("Invalid job response.")
        if not wait_for_result or job["status"] != "running":
            return job, 3 if job["status"] in ("error", "cancelled") else 0
        if job.get("can_skip_results") and isinstance(job.get("results"), list):
            known = len(job["results"])
        remaining = max(0, deadline - time.monotonic())
        # A duplicate waiter gets an immediate snapshot. Avoid a 20 Hz loop.
        delay = max(0.05, 1.05 - (left - remaining)) if wait else interval
        time.sleep(min(delay, remaining))
        interval = min(1, interval * 1.4)


def ask(args, job_id):
    """Poll exactly the submitted job. Only a complete final answer can leave this call."""
    try:
        job, code = poll(job_id, (args.deadline or 900) + 120, wait_for_result=True)
    except ClientError:
        return {
            "id": job_id,
            "error": "Cannot read task status. Check this job before retrying.",
        }, 1
    except KeyboardInterrupt:
        return {"id": job_id, "error": "Interrupted. No cancellation was sent."}, 130
    if code == 4:
        return job, code
    if code:
        message = "Task cancelled." if job["status"] == "cancelled" else "Task failed."
        return {"id": job_id, "error": message}, code
    answer = job.get("answer")
    rows = job.get("results", [])
    invalid = {"id": job_id, "error": "No complete final answer. Check the job."}
    if (
        job.get("partial")
        or job.get("error")
        or job.get("results_unchanged")
        or not isinstance(rows, list)
        or any(not isinstance(row, dict) or row.get("partial") for row in rows)
    ):
        return invalid, 3
    if args.mode == "delegate" and rows:
        if len(rows) != 1 or rows[0].get("agent") != args.agent[0] or rows[0].get("error"):
            return invalid, 3
        if answer is None or answer == "":
            answer = rows[0].get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return invalid, 3
    return {"id": job_id, "status": "done", "answer": answer}, 0


def main(argv=None):
    try:
        result, code = execute(parse_args(argv))
    except (ClientError, ValueError) as exc:
        result, code = {"error": str(exc)}, 1 if isinstance(exc, ClientError) else 2
    except KeyboardInterrupt:
        result, code = {"error": "Interrupted. Check status. No automatic cancellation."}, 130
    print(json.dumps(result, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
