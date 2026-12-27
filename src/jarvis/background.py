"""Persistent, bounded jobs that yield the inference lock between batches."""

import fcntl
import json
import threading
import time
import uuid
from pathlib import Path

from . import qwen4
from .database import utc_now
from .health import verify_database
from .knowledge import filters_sql
from .memory_discovery import MemoryDiscovery
from .ocr import OcrService
from .ollama import OllamaClient, cpu_embeddings, new_qwen_turn
from .operations import RecoveryService
from .semantic import pending_embeddings, store_embeddings
from .streaming import Cancelled
from .summaries import SummaryService
from .warm_runner import release_idle


class BackgroundJobs:
    def __init__(self, agent):
        self.agent, self.db = agent, agent.database
        self.stop_event = threading.Event()
        self.cancel = threading.Event()
        self.thread = None
        self.error = None
        self._ready_at = {}
        self._last_step = {}
        self.provider = agent.ollama
        if isinstance(self.provider, OllamaClient):
            self.provider = OllamaClient(
                agent.settings.ollama_url,
                timeout=30,
                context_tokens=agent.settings.context_tokens,
                response_tokens=agent.settings.response_tokens,
            )
        self.summaries = SummaryService(
            self.db, agent.retriever, self.provider, agent.settings, draft_stream=self._draft_stream
        )
        self.ocr = OcrService(agent.settings, self.db)
        self.discovery = MemoryDiscovery(
            self.db, self.provider, agent.settings, draft_stream=self._draft_stream
        )

    def _draft_stream(self, model, messages, *, cancel):
        """Manual drafts hold the inference lock. Never mix evidence with a chat's KV cache."""
        if cancel.is_set():
            raise Cancelled("Draft cancelled")
        if not qwen4.canonical_model(model):
            release_idle(self.db.path)
            yield from self.provider.chat_stream(model, messages, cancel=cancel)
            return

        budget = self.agent.chat_budget(model, "classic")
        warm = self.agent.warm
        turn = warm.take_for_draft(model, budget, cancel) if warm else None
        if turn is None:
            release_idle(self.db.path)
            turn = new_qwen_turn(
                cancel,
                model,
                context=budget["context_tokens"],
                response_tokens=budget["response_tokens"],
                timeout=self.agent.ollama.timeout
                if isinstance(self.agent.ollama, OllamaClient)
                else 300,
            )
        turn.reasoning_home = self.agent.settings.home
        original = (
            turn.context,
            turn.response_tokens,
            turn.timeout,
            turn.adaptive_timeout,
            turn.fit_reply,
        )
        parked = False
        try:
            turn.context = min(turn.context, turn.window or 16384, 16384)
            turn.response_tokens = min(turn.response_tokens, 1536, turn.context // 4)
            turn.timeout = min(turn.timeout, 180)
            turn.adaptive_timeout, turn.fit_reply = False, True
            try:
                yield from turn.chat_stream(messages)
            finally:
                (
                    turn.context,
                    turn.response_tokens,
                    turn.timeout,
                    turn.adaptive_timeout,
                    turn.fit_reply,
                ) = original
            if warm and not cancel.is_set() and turn.clear_prompt():
                parked = warm.park(None, turn)
        finally:
            if not parked:
                turn.resources.close()

    def list(self):
        with self.db.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM background_jobs ORDER BY CASE WHEN status IN ('queued','running','paused') THEN 0 ELSE 1 END,created_at DESC,id DESC LIMIT 100"
                )
            ]
        for row in rows:
            for key in ("scope", "options", "progress"):
                row[key] = json.loads(row[key])
        return rows

    def enqueue(self, kind, scope, options=None):
        if kind == "verify":
            if scope != {} or options not in (None, {}):
                raise ValueError("Verification takes no scope or options")
            options = {"cooldown": 1}
        elif kind == "backup":
            scope, options = RecoveryService.validate(scope, options)
        elif kind == "ocr":
            scope, options = self.ocr.validate(scope, options if options is not None else {})
        else:
            scope, options = self._validate(kind, scope, options)
        job_id, now = uuid.uuid4().hex, utc_now()
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._check_queue_capacity(c, kind, scope)
            c.execute(
                "INSERT INTO background_jobs VALUES (?,?,'queued',?,?,'{}',NULL,?,?)",
                (job_id, kind, json.dumps(scope), json.dumps(options), now, now),
            )
        return job_id

    @staticmethod
    def _check_queue_capacity(connection, kind, scope, exclude=""):
        """Enqueue, retry and resume obey the same transactional ownership limits."""
        pending = "status IN ('queued','running','paused') AND id!=?"
        if (
            kind in {"backup", "verify"}
            and connection.execute(
                "SELECT 1 FROM background_jobs WHERE " + pending + " AND kind=?",
                (exclude, kind),
            ).fetchone()
        ):
            if kind == "backup":
                raise ValueError("A backup job is already pending; finish or cancel it first")
            raise ValueError("A verification job is already pending")
        if (
            connection.execute(
                "SELECT count(*) FROM background_jobs WHERE " + pending, (exclude,)
            ).fetchone()[0]
            >= 20
        ):
            raise ValueError("Finish or cancel existing jobs first (maximum 20 pending)")
        if (
            kind == "ocr"
            and connection.execute(
                "SELECT 1 FROM background_jobs WHERE "
                + pending
                + " AND kind='ocr' AND json_extract(scope,'$.record_id')=?",
                (exclude, scope["record_id"]),
            ).fetchone()
        ):
            raise ValueError("This source already has an extraction job; resume or cancel it first")

    def _validate(self, kind, scope, options):
        if (
            kind not in {"embed", "summary", "memory"}
            or not isinstance(scope, dict)
            or set(scope) - {"query", "filters"}
        ):
            raise ValueError("Invalid background job")
        filters_sql(scope.get("filters"))
        query = scope.get("query", "")
        if not isinstance(query, str) or len(query) > 4000:
            raise ValueError("Invalid query")
        if not self.db._fts_query(query) and not any((scope.get("filters") or {}).values()):
            raise ValueError("Choose a platform, person, thread, repository, or search query first")
        options = options or {}
        if not isinstance(options, dict) or set(options) - {"limit", "batch", "cooldown"}:
            raise ValueError("Invalid job options")
        limits = {"limit": (1, 50000, 1000), "batch": (1, 16, 4), "cooldown": (1, 30, 3)}
        if kind == "memory":
            limits = {"limit": (1, 500, 50), "batch": (1, 2, 1), "cooldown": (1, 30, 3)}
        for key, (lo, hi, default) in limits.items():
            value = options.get(key, default)
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{key} must be between {lo} and {hi}")
            options[key] = value
        return scope, options

    def control(self, job_id, action):
        transitions = {
            "pause": (("queued", "running"), "paused"),
            "resume": (("paused",), "queued"),
            "cancel": (("queued", "running", "paused", "error"), "cancelled"),
            "retry": (("error",), "queued"),
        }
        if action not in transitions:
            raise ValueError("Invalid job action")
        previous, target = transitions[action]
        interrupting = action in {"pause", "cancel"} and getattr(self, "active", None) == job_id
        if interrupting:
            # Signal before waiting for the database: verification may own its write lock.
            self.cancel.set()
            if action == "pause":
                previous = (*previous, "error")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT status,kind,scope FROM background_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if not row or row["status"] not in previous:
                raise ValueError("Job state changed; refresh before trying again")
            if target == "queued":
                self._check_queue_capacity(c, row["kind"], json.loads(row["scope"]), job_id)
            c.execute(
                "UPDATE background_jobs SET status=?,error=NULL,updated_at=? WHERE id=?",
                (target, utc_now(), job_id),
            )
        if action in {"pause", "cancel"} and getattr(self, "active", None) == job_id:
            self.cancel.set()

    def imports_paused(self):
        with self.db.connect() as c:
            row = c.execute("SELECT value FROM app_settings WHERE name='imports_paused'").fetchone()
        return bool(row and json.loads(row[0]))

    def set_imports_paused(self, paused):
        if type(paused) is not bool:
            raise ValueError("Pause must be boolean")
        with self.db.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO app_settings VALUES ('imports_paused',?)",
                (json.dumps(paused),),
            )

    def start(self):
        if self.thread is None or not self.thread.is_alive():
            self.stop_event.clear()
            self.error = None
            self.thread = threading.Thread(target=self.run, daemon=True, name="jarvis-background")
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.cancel.set()
        if self.thread:
            self.thread.join(timeout=35)

    @staticmethod
    def enough_memory():
        try:
            info = Path("/proc/meminfo").read_text()
            return (
                int(
                    next(
                        line.split()[1]
                        for line in info.splitlines()
                        if line.startswith("MemAvailable:")
                    )
                )
                >= 6 * 1024**2
            )
        except (OSError, StopIteration, ValueError):
            return False

    def run(self):
        try:
            self._run()
        except Exception as exc:
            self.error = str(exc)[:1000]

    def next_job(self):
        now = time.monotonic()
        listed = self.list()
        pending = {j["id"] for j in listed if j["status"] in {"queued", "running", "paused"}}
        self._ready_at = {k: v for k, v in self._ready_at.items() if k in pending}
        self._last_step = {k: v for k, v in self._last_step.items() if k in pending}
        jobs = [
            j
            for j in listed
            if j["status"] in {"queued", "running"} and self._ready_at.get(j["id"], 0) <= now
        ]
        return (
            min(jobs, key=lambda j: (self._last_step.get(j["id"], 0), j["created_at"], j["id"]))
            if jobs
            else None
        )

    def _run(self):
        with open(str(self.db.path) + ".background.lock", "a") as process_lock:
            try:
                fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.error = "Another JARVIS process owns the background worker"
                return
            with self.db.connect() as c:
                c.execute(
                    "UPDATE background_jobs SET status='paused',error='Interrupted by shutdown; resume when ready' WHERE status='running'"
                )
            while not self.stop_event.is_set():
                job = self.next_job()
                if job is None:
                    self.stop_event.wait(0.5)
                    continue
                if job["kind"] in {"verify", "backup"}:
                    # Neither operation starts a model or needs a model's RAM budget.
                    self.step(job)
                else:
                    with open(str(self.db.path) + ".agent.lock", "a") as lock:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            automatic = job["kind"] == "memory" and job["scope"].get("inbox_model")
                            if automatic and self.agent.warm and self.agent.warm.snapshot():
                                self.progress(
                                    job,
                                    waiting="Waiting for the loaded chat model to be idle and unload",
                                )
                            elif not self.enough_memory():
                                self.progress(job, waiting="Waiting for 6 GiB available RAM")
                            else:
                                # Manual evidence jobs wait until there is a prompt,
                                # then reuse a compatible private runner if available.
                                if automatic or job["kind"] not in {"embed", "summary", "memory"}:
                                    release_idle(self.db.path)
                                self.step(job)
                        except BlockingIOError:
                            self.progress(job, waiting="Waiting for the current chat")
                self._last_step[job["id"]] = time.monotonic()
                self._ready_at[job["id"]] = time.monotonic() + job["options"]["cooldown"]
                self.stop_event.wait(0.1)
            with self.db.connect() as c:
                c.execute("UPDATE background_jobs SET status='paused' WHERE status='running'")

    def progress(self, job, **changes):
        job["progress"].update(changes)
        with self.db.connect() as c:
            c.execute(
                "UPDATE background_jobs SET progress=?,updated_at=? WHERE id=?",
                (json.dumps(job["progress"]), utc_now(), job["id"]),
            )

    def step(self, job):
        self.active = job["id"]
        self.cancel.clear()
        with self.db.connect() as c:
            changed = c.execute(
                "UPDATE background_jobs SET status='running' WHERE id=? AND status IN ('queued','running')",
                (job["id"],),
            ).rowcount
        if not changed:
            self.active = None
            return
        try:
            self.progress(job, waiting="")
            if job["kind"] == "verify":
                self.progress(job, completed=1, **verify_database(self.db, self.cancel))
                complete = True
            elif job["kind"] == "backup":
                RecoveryService(self.agent.settings, self.db).execute(
                    job, self.cancel, lambda **changes: self.progress(job, **changes)
                )
                complete = True
            elif job["kind"] == "ocr":
                complete = self.ocr.step(job, self.cancel)
            elif job["kind"] == "summary":
                summary_id = self.summaries.generate(job["scope"], self.cancel, job["id"])
                self.progress(job, summary_id=summary_id, completed=1)
                complete = True
            elif job["kind"] == "memory":
                complete = self.discovery.step(job, self.cancel)
            else:
                progress, options = job["progress"], job["options"]
                completed = progress.get("completed", 0)
                remaining = options["limit"] - completed
                model = self.agent.settings.embed_model
                if progress.get("model", model) != model:
                    raise ValueError(
                        "Embedding model changed. Start a new indexing job for this model."
                    )
                rows = pending_embeddings(
                    self.db,
                    model,
                    progress.get("cursor", 0),
                    min(options["batch"], max(0, remaining)),
                    scope=job["scope"],
                )
                if rows and not self.cancel.is_set():
                    warm = bool(self.agent.warm and self.agent.warm.snapshot())
                    if not warm:
                        release_idle(self.db.path)
                    with cpu_embeddings(warm):
                        vectors = self.provider.embed(model, [r["text"] for r in rows])
                    # Model requests may finish after pause, cancellation, or shutdown.
                    # Keep their uncommitted batch out of the resumable checkpoint.
                    if self.cancel.is_set():
                        return
                    completed += len(rows)
                    job["progress"].update(
                        completed=completed,
                        cursor=rows[-1]["id"],
                        model=self.agent.settings.embed_model,
                        limit_reached=completed >= options["limit"],
                    )
                    committed = store_embeddings(
                        self.db,
                        self.agent.settings.embed_model,
                        rows,
                        vectors,
                        checkpoint=(job["id"], job["progress"]),
                        require_running=True,
                    )
                    if committed is False:
                        return
                complete = not rows or job["progress"].get("limit_reached", False)
            if complete:
                with self.db.connect() as c:
                    c.execute(
                        "UPDATE background_jobs SET status='complete',updated_at=? WHERE id=? AND status='running'",
                        (utc_now(), job["id"]),
                    )
        except Cancelled:
            with self.db.connect() as c:
                c.execute(
                    "UPDATE background_jobs SET status='paused',error='Interrupted by shutdown; resume when ready',updated_at=? WHERE id=? AND status='running'",
                    (utc_now(), job["id"]),
                )
        except Exception as exc:
            error = str(exc)[:1000]
            if job["kind"] == "backup" and isinstance(exc, OSError):
                error = (
                    "An import is busy; retry this backup after imports finish"
                    if isinstance(exc, BlockingIOError)
                    else "Backup storage failed; check free storage and destination, then retry"
                )
            with self.db.connect() as c:
                c.execute(
                    "UPDATE background_jobs SET status='error',error=?,updated_at=? WHERE id=? AND status='running'",
                    (error, utc_now(), job["id"]),
                )
        finally:
            self.active = None
