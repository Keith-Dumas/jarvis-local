"""Explicit, cancellable database checks and inexpensive worker diagnostics."""

import fcntl
import shutil
import sqlite3
import time

from .database import utc_now
from .streaming import Cancelled


def verify_database(db, cancel):
    deadline = time.monotonic() + 120

    def interrupted():
        return cancel.is_set() or time.monotonic() > deadline

    if cancel.is_set():
        raise Cancelled("Verification cancelled")
    with db.connect() as c:
        c.set_progress_handler(lambda: int(interrupted()), 10000)
        try:
            # One coherent check; writers wait until this transaction ends.
            c.execute("BEGIN IMMEDIATE")
            integrity = [r[0] for r in c.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                raise ValueError("Database integrity check failed")
            if c.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Database contains broken references")
            c.execute("INSERT INTO chunks_fts(chunks_fts,rank) VALUES('integrity-check',1)")
            if interrupted():
                raise sqlite3.OperationalError("interrupted")
            return {
                "integrity": "ok",
                "foreign_keys": "ok",
                "search_index": "ok",
                "checked_at": utc_now(),
            }
        except sqlite3.OperationalError:
            if cancel.is_set():
                raise Cancelled("Verification cancelled") from None
            if time.monotonic() > deadline:
                raise ValueError("Verification exceeded its two-minute limit") from None
            raise
        finally:
            c.set_progress_handler(None, 0)


def snapshot(app):
    worker = app.background
    storage, warnings = [], []
    settings = worker.agent.settings
    seen = set()
    for label, path in [
        ("Library", settings.home),
        ("Inbox", settings.inbox),
        ("Workspace", settings.workspace),
    ]:
        try:
            device = path.stat().st_dev
            if device in seen:
                continue
            seen.add(device)
            usage = shutil.disk_usage(path)
            storage.append({"label": label, "free_bytes": usage.free, "total_bytes": usage.total})
            if usage.free < 5 * 1024**3:
                warnings.append(
                    f"{label} storage has less than 5 GiB free. Free space before large imports or backups."
                )
        except OSError:
            warnings.append(f"{label} storage availability could not be checked.")
    with worker.db.connect() as connection:
        interrupted_imports = connection.execute(
            "SELECT count(*) FROM imports WHERE status='interrupted'"
        ).fetchone()[0]
        interrupted_jobs = connection.execute(
            "SELECT count(*) FROM background_jobs WHERE status='paused' AND error LIKE 'Interrupted%'"
        ).fetchone()[0]
        unfinished_turns = connection.execute(
            "SELECT count(*) FROM turns WHERE status='running'"
        ).fetchone()[0]
    chat_owner = "active_web_request" if getattr(app, "active", None) else "unknown"
    if chat_owner == "unknown":
        try:
            with open(str(worker.db.path) + ".agent.lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    chat_owner = "none_observed"
                except BlockingIOError:
                    chat_owner = "external_or_busy"
        except OSError:
            pass
    if unfinished_turns and chat_owner == "none_observed":
        warnings.append(
            f"{unfinished_turns} unfinished chat turns have no observed process owner. "
            "Their saved output is retained in Chat; no tool action is replayed automatically."
        )
    if interrupted_imports:
        warnings.append(
            f"{interrupted_imports} interrupted imports can be retried in Imports; committed records and originals are retained."
        )
    if interrupted_jobs:
        warnings.append(
            f"{interrupted_jobs} jobs were interrupted by shutdown. Review them in Activity; "
            "backups restart their incomplete copy when resumed."
        )
    worker_error = worker.error
    if worker_error and worker_error != "Another JARVIS process owns the background worker":
        worker_error = "The background worker stopped unexpectedly; restart JARVIS to recover it."
    return {
        "worker_running": bool(worker.thread and worker.thread.is_alive()),
        "worker_error": worker_error,
        "imports_paused": worker.imports_paused(),
        "verification": next((job for job in worker.list() if job["kind"] == "verify"), None),
        "storage": storage,
        "warnings": warnings,
        "recovery": {
            "interrupted_imports": interrupted_imports,
            "interrupted_jobs": interrupted_jobs,
            "unfinished_chat_turns": unfinished_turns,
            "chat_owner": chat_owner,
            "orphan_chat_candidates": unfinished_turns if chat_owner == "none_observed" else 0,
            "chat_recovery": "Saved output is retained; mutating actions are never replayed.",
        },
    }
