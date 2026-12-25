"""Bounded, read-only evidence for an explicitly requested JARVIS inspection."""

from . import __version__
from .agent_requests import Requests


def _seconds(value):
    # Reject bool, non-finite numbers and unbounded inputs. Times are measured
    # by the laptop, never parsed from a model answer.
    if type(value) in (int, float) and 0 <= value <= 86400:
        return f"{value:.2f} s"
    return "unavailable"


def _job_lines(job):
    from .agents import MAX_TASK_SECONDS

    if type(job) is not dict:
        return ["No task history available in this session."]
    status = job.get("status")
    if status not in ("running", "done", "cancelled", "error"):
        return ["Latest task state unavailable."]
    limit = job.get("deadline_s")
    deadline = f"{limit} s" if type(limit) is int and 10 <= limit <= MAX_TASK_SECONDS else "unknown"
    lines = [
        f"Latest task {status}. Overall deadline {deadline}. "
        f"Recorded elapsed time {_seconds(job.get('elapsed_s'))}."
    ]
    if job.get("_timed_out") is True or job.get("stage") == "Time limit reached":
        lines.append("Time limit reached. Completed stages can survive cancellation.")
    rows = job.get("results")
    started = job.get("_started")
    cloud = job.get("mode") in ("openai", "subscription")
    leader = (
        "OpenAI"
        if job.get("mode") == "openai"
        else ("Codex" if job.get("provider") == "codex" else "manual")
    )
    if type(rows) is not list or len(rows) > (7 if cloud else 6):
        return lines + ["Stage records unavailable."]
    timings = []
    combined = False
    for row in rows:
        if type(row) is not dict or type(row.get("agent")) is not str:
            continue
        name = row["agent"]
        if name == "synthesis":
            combined = True
            label = f"final {leader} review" if cloud else "final laptop review"
        elif cloud and name == "planner":
            label = f"{leader} planning"
        elif name == "local":
            label = "laptop planning" if row.get("planning") is True else "laptop"
        else:
            label = "phone" if name == "iphone" else "remote PC"
        if row.get("error"):
            label += " (error)"
        elif row.get("partial"):
            label += " (partial draft at response limit)"
        timings.append(f"{label} {_seconds(row.get('elapsed_s'))}")
    if timings:
        lines.append("Stage durations may overlap. " + ", ".join(timings) + ".")
    if job.get("assignment_source") == "capabilities":
        lines.append("JARVIS assigned default roles using the selected workers’ capabilities.")
    if not combined and type(started) is list and "synthesis" in started[:7]:
        reviewer = leader if cloud else "laptop"
        lines.append(f"Final {reviewer} review started. No review result recorded.")
    return lines


def _history(app, client):
    # Team.status() probes the roster. Team.get() can expire and audit approvals.
    # Read only the bounded counters of this caller's job, without either effect.
    team = getattr(app, "team", None)
    if team is None or not team.lock.acquire(timeout=0.05):
        return ["Task state currently unavailable."]
    try:
        return _job_lines(team.jobs.get(client))
    finally:
        team.lock.release()


def _runtime(app):
    try:
        idle = app.warm.snapshot()
        if idle is None:
            runner = "no idle slot reported"
        else:
            tokens = idle.get("context_tokens")
            runner = "idle slot reported"
            if type(tokens) is int and 0 < tokens <= 2**24:
                runner += f" with {tokens:,} context tokens"
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        runner = "state unavailable"
    try:
        watcher = app.watcher
        alive = watcher.thread is not None and watcher.thread.is_alive()
        state = "thread running" if alive else "thread stopped"
        if watcher.error:
            state += ", error recorded"
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        state = "state unavailable"
    return f"Native runner {runner}. Inbox watcher {state}."


def snapshot(app, client=False):
    """Project typed, shareable facts only. Never include a prompt, reply, ID or path."""
    # Late import avoids a cycle when called from the agent routes. Reference
    # function entry lines from loaded bytecode without opening the source tree.
    from .agents import Team
    from .web import LocalServer

    if type(client) is not bool:
        raise ValueError("Invalid inspection scope")
    lines = [
        f"JARVIS Local {__version__} is this local Python application.",
        f"[web.py:{LocalServer.__init__.__code__.co_firstlineno}] The web server binds to loopback only.",
        f"[agents.py:{Team._run.__code__.co_firstlineno}] A single deadline covers all stages, "
        "including final review. Parallel answers can overlap.",
        f"[agent_requests.py:{Requests.decide.__code__.co_firstlineno}] "
        "A workspace proposal needs permission and explicit user approval before execution.",
        *_history(app, client),
    ]
    if not client:
        lines.append(_runtime(app))
    lines.append(
        "Evidence covers only these observations. No repository contents, logs, inbox records "
        "or live worker probes are included. Flag unsupported claims as unverified."
    )
    return {"report": "\n".join(lines)}
