"""Single-user loopback web server. No framework, CDN, or cloud service."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import io
import json
import math
import os
import queue
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import (
    __version__,
    agents,
    ai_apps,
    build_shelf,
    build_verify,
    coder,
    codex_chat,
    compute,
    continuity_web,
    customize_web,
    defense_web,
    desktop_hub,
    import_web,
    instagram_people_web,
    learning_web,
    model_capacity,
    model_controls,
    model_setup,
    ocr_web,
    organizer_web,
    page_access,
    people_web,
    phone,
    project_web,
    prompt_studio,
    protection,
    qwen4,
    qwen4_adapters,
    reasoning,
    recovery_web,
    shared_chat,
    task_notebook,
    team_chat,
    utilities,
    voice,
    warm_runner,
)
from .agent import JarvisAgent
from .approvals import ApprovalBroker
from .background import BackgroundJobs
from .dashboard import project_brief
from .dashboard import snapshot as dashboard_snapshot
from .health import snapshot as health_snapshot
from .import_service import ImportService, InboxWatcher
from .ollama import OllamaClient, new_qwen_turn
from .profile import ProfileService, token
from .projects import ProjectService
from .routing import MODELS, QWEN_POLICIES, STARTER_MODELS
from .runtime import snapshot as runtime_snapshot
from .streaming import Cancelled
from .task_tools import coding_task, local_guide
from .warm_runner import WarmSlot, release_idle


@dataclass
class Job:
    id: str
    conversation_id: int
    cancel: threading.Event = field(default_factory=threading.Event)
    attached: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    events: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=128))
    streaming: bool = False
    discarded: threading.Event = field(default_factory=threading.Event)
    waiting: dict | None = None
    build_review: str | None = None
    think: bool = False
    web_query: str | None = None
    research: bool = False
    voice_turn: voice.Turn | None = None
    consult: codex_chat.Consultation | None = None

    def request_cancel(self):
        if not self.done.is_set():
            # Stop may arrive before the browser opens the response stream.
            # Publish cancellation first so waking the worker cannot start a turn.
            self.cancel.set()
            self.attached.set()


class WebApp:
    def __init__(self, agent: JarvisAgent, token: str | None = None):
        self.agent = agent
        self.display_inventory = model_controls.DisplayInventory()
        self.model_setup = model_setup.ModelSetup(agent.settings)
        # Keep the spawning thread alive while an idle model is available.
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-chat")
        self.warm = WarmSlot(agent.settings.database)
        self.ready_lock = threading.Lock()
        with agent.database.connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE name='qwen_ready_on_ac'"
            ).fetchone()
        self.warm.set_keep_ready(bool(row and row[0] == "1"))
        self.loading = self.load_error = None
        self.load_cancel = threading.Event()
        if isinstance(agent.ollama, OllamaClient):
            agent.warm = self.warm
        self.token = token or self._token(agent.settings.home / "web-token")
        self.agent_token = self._token(agent.settings.home / "agent-client-token")
        self.approvals = ApprovalBroker(agent.settings.approval_timeout)
        self.build_verifier = build_verify.BuildVerifier(agent)
        self.app_saves = ai_apps.AppSaves(agent)
        self.page_previews = page_access.PagePreviews(self)
        self.jobs = {}
        self.import_downloads = {}
        self.lock = threading.Lock()
        self.phone_lock = threading.Lock()
        self.upload_lock = threading.Lock()
        self.import_thread = None
        self.organizer_job = None
        self.active = None
        self.token_budget_defaults = agent.token_budget_defaults
        token_budget = model_controls.read_token_budget(
            agent.database,
            agent.settings.context_tokens,
            agent.settings.response_tokens,
        )
        model_controls.apply_token_budget(agent, token_budget, self.token_budget_defaults)
        inbox = getattr(agent.tools, "inbox", None)
        self.imports = inbox.service if inbox else ImportService(agent.settings, agent.database)
        self.watcher = InboxWatcher(self.imports)
        self.background = BackgroundJobs(agent)
        self.learning = learning_web.LearningJobs(self)
        self.instagram_exports = instagram_people_web.InstagramExports(self.imports)
        self.watcher.paused = self.background.imports_paused
        self.team = agents.Team(self)
        self.prompt_studio = prompt_studio.Studio(self)
        self.defense = defense_web.Center(self)
        self.protection = protection.Protection(self)
        agent.tools.bind_security(self.protection.tool_read)
        self.compute = compute.Monitor(self)
        self.utilities = utilities.Checks(self)
        self.team_chat = team_chat.TeamChat(self)
        self.shared_chat = shared_chat.SharedChat(self)
        self.voice = voice.VoiceSession(self)

    @staticmethod
    def _token(path: Path) -> str:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as stream:
                token = stream.read(256).strip()
            if len(token) < 32:
                raise ValueError(
                    "Invalid web token file; move it aside while JARVIS is stopped to generate a new one"
                )
            os.chmod(path, 0o600)
            return token
        token = secrets.token_urlsafe(32)
        with os.fdopen(fd, "w") as stream:
            stream.write(token + "\n")
        return token

    def delete_conversation(self, conversation_id, *, updated_at, last_message_id):
        # Reserve the web dispatcher and CLI writer together. A turn can be
        # accepted before the DB contains its first message or pending tool.
        with self.lock:
            if self.active is not None or self.loading or self.laptop_reserved():
                raise ValueError("Wait for the current request to finish before deleting a chat.")
            with open(str(self.agent.settings.database) + ".agent.lock", "a") as lock:
                # The inbox watcher and health checks briefly probe this lock.
                # Allow 100 ms for a probe to finish, then reject a busy writer.
                # Revalidate the reviewed transcript only after owning both locks.
                for attempt in range(6):
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if attempt == 5:
                            raise ValueError(
                                "Another local request is running. Try again shortly."
                            ) from None
                        time.sleep(0.02)
                self.agent.database.delete_conversation(
                    conversation_id,
                    updated_at=updated_at,
                    last_message_id=last_message_id,
                    # Both execution locks prove a leftover running turn is orphaned.
                    allow_orphaned=True,
                )
                for key, job in tuple(self.jobs.items()):
                    if job.conversation_id == conversation_id:
                        del self.jobs[key]
                        job.discarded.set()
                        while True:
                            try:
                                job.events.get_nowait()
                            except queue.Empty:
                                break
                self.warm.forget_conversation(conversation_id)
        self.voice.deleted(conversation_id)

    def laptop_reserved(self):
        # The app lock prevents another dispatch. A finishing task can still
        # clear team.running, so keep one reference while checking its roster.
        job = self.team.running
        return bool(job and "local" in job.get("_selected", ()))

    def model_state(self):
        policy = model_controls.read_policy(self.agent.database)
        default = (
            QWEN_POLICIES.get(policy)
            if self.agent.settings.auto_route
            else qwen4.canonical_model(self.agent.settings.chat_model)
        )
        with self.lock, self.team.lock:
            task = self.team.running
            return {
                "idle": self.warm.snapshot(),
                "loading": self.loading,
                "error": self.load_error,
                "active": self.active is not None,
                "agent_running": bool(task),
                "agent_uses_laptop": self.laptop_reserved(),
                "default_model": default,
                "installed": bool(default and qwen4.assets(default)),
            }

    def set_keep_ready(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Choose whether to keep Qwen ready.")
        with self.ready_lock:
            with self.agent.database.connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings(name, value) VALUES ('qwen_ready_on_ac', ?)",
                    ("1" if enabled else "0",),
                )
            self.warm.set_keep_ready(enabled)
            if enabled:
                self.preload_on_ac()

    def preload_on_ac(self):
        # One attempt at startup or opt-in only. No polling that could undo
        # a later Unload or interrupt a competing model or background job.
        if not self.warm.keep_ready or not warm_runner.on_ac():
            return
        if not isinstance(self.agent.ollama, OllamaClient):
            return
        try:
            state = self.model_state()
            if state["installed"] and not (
                state["idle"] or state["loading"] or state["active"] or state["agent_running"]
            ):
                self.load(state["default_model"], automatic=True)
        except (ValueError, OSError):
            # A normal send will recheck availability and report setup errors.
            return

    def load(self, model, *, automatic=False):
        alias = qwen4.canonical_model(model)
        if not alias or not isinstance(self.agent.ollama, OllamaClient) or not qwen4.assets(alias):
            raise ValueError("Choose an installed local Qwen 4 model")
        with self.lock:
            if automatic and (not self.warm.keep_ready or self.warm.snapshot()):
                return
            if self.active or self.loading or self.team.running:
                raise ValueError("Wait for loading or the current reply to finish")
            cancel = threading.Event()
            try:
                self.executor.submit(self._preload, alias, cancel)
            except (OSError, RuntimeError):
                raise ValueError("Model loader unavailable. Try again shortly.") from None
            self.load_error = None
            self.loading = alias
            self.load_cancel = cancel

    def _preload(self, model, cancel):
        # Load weights only, with no prompt, transcript, retrieval or tool access.
        with self.lock:
            # A failed thread start can leave a callable in the executor queue.
            # Only a successfully submitted load may replace the warm runner.
            if cancel is not self.load_cancel or self.loading != model:
                return
            if cancel.is_set():
                self.loading = None
                return
        error = None
        turn = None
        try:
            with open(str(self.agent.settings.database) + ".agent.lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError(
                        "Another local model is busy. Try again after it finishes."
                    ) from None
                budget = self.agent.chat_budget(model, "classic")
                adapter, _ = qwen4_adapters.current(self.agent, model)
                if self.warm.renew(model, budget, adapter=adapter):
                    return
                self.warm.drop()
                release_idle(self.agent.settings.database)
                context, reply = budget["context_tokens"], budget["response_tokens"]
                turn = new_qwen_turn(
                    cancel,
                    model,
                    context=context,
                    response_tokens=reply,
                    timeout=self.agent.ollama.timeout,
                )
                turn.adapter = adapter
                initial = qwen4.request_window(context, reply, 4096, 2)
                if (
                    self.warm.keep_ready
                    and model == qwen4.ABLITERATED_MODEL
                    and warm_runner.on_ac()
                ):
                    # The verified speculative decoder runs at 64K. Larger text
                    # and tool requests can still expand to the stored budget.
                    initial = min(65536, initial)
                turn._grow(initial, time.monotonic() + 120)
                if not self.warm.park(None, turn):
                    raise ValueError(
                        "Preloading needs an available NVIDIA GPU. You can still send a message."
                    )
        except (ValueError, qwen4.StreamError) as exc:
            error = str(exc)
        except Exception:
            error = "Could not load Qwen 4. Check Settings → Runtime and try again."
        finally:
            self._finish_preload(turn, cancel, error)

    def _finish_preload(self, turn, cancel, error):
        cleanup_error = "Could not verify model cleanup. Check Settings → Runtime."
        failed = False
        if turn and not getattr(turn, "parked", False):
            try:
                turn.resources.close()
            except Exception:
                failed = True
        with self.lock:
            if not cancel.is_set():
                self.load_error = cleanup_error if failed else error
                self.loading = None
                return
        # Keep the reservation while closing a cancelled runner, without
        # holding the application lock across process shutdown.
        try:
            self.warm.drop()
        except Exception:
            failed = True
        with self.lock:
            self.load_error = cleanup_error if failed else None
            self.loading = None

    def start_build(self, prompt, review_id=None, starter=None):
        """A browser-only, laptop-local build in a fresh personal conversation."""
        if type(prompt) is not str or not prompt.strip() or len(prompt) > 12000:
            raise ValueError("Enter a workspace task of up to 12,000 characters.")
        if any(secret and secret in prompt for secret in (self.token, self.agent_token)):
            raise ValueError("Remove authentication tokens before starting a build.")
        tools = self.agent.tools
        if local_guide(prompt, tools, None):
            raise ValueError(
                "Open Appearance in the sidebar to change the look of JARVIS. Open Tools for permissions."
            )
        task = prompt.strip()
        if not task.casefold().startswith("/build "):
            task = "/build " + task
        allowed = set(tools.catalog_access())
        if "write_file" not in allowed:
            raise ValueError("This workspace is read-only. File creation is disabled.")
        if not coding_task(task, allowed, tools.ALLOWED_COMMANDS):
            raise ValueError("This request asks for advice or no changes. Use a text task instead.")
        model = agents.MODEL
        if not qwen4.assets(model):
            from .agent import build_starter

            model = build_starter(self.agent, starter)
        return self.start(task, None, model, build_prompt=prompt, review_id=review_id)

    def start(
        self,
        prompt,
        conversation_id,
        model=None,
        project_id=None,
        *,
        build_prompt=None,
        review_id=None,
        think=False,
        web_query=None,
        research=False,
        voice_turn=None,
    ):
        if project_id is not None and (
            not isinstance(project_id, str) or not re.fullmatch("[0-9a-f]{32}", project_id)
        ):
            raise ValueError("Invalid project ID")
        if model is not None and (not isinstance(model, str) or len(model) > 200):
            raise ValueError("Invalid model selection")
        if model and model.strip().casefold() in {coder.MODEL, coder.MODEL.removesuffix(":latest")}:
            raise ValueError("This checkpoint is for benchmarking only. Choose a chat model.")
        policy = model_controls.read_policy(self.agent.database)
        budget = self.agent.chat_budget(model, policy)
        model_controls.validate_think(think, self.agent, policy, model, budget)
        limit = model_controls.prompt_limit(budget, self.token_budget_defaults)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > limit:
            raise ValueError(f"Enter a message of up to {limit:,} characters for this model")
        if any(
            key and key in prompt
            for key in (
                self.token,
                self.agent_token,
                voice.read_key(self.agent.settings.home) if voice.KEY.search(prompt) else None,
            )
        ):
            raise ValueError("Remove JARVIS authentication tokens from your message.")
        voice.reject_phone_secret(prompt, unquote(prompt))
        consult = codex_chat.prepare(
            self,
            prompt,
            conflict=any(x is not None for x in (project_id, web_query, build_prompt, review_id)),
        )
        if type(research) is not bool or (research and web_query is None):
            raise ValueError("Page research requires a public web query and a boolean choice.")
        if web_query is not None:
            if build_prompt is not None or review_id is not None:
                raise ValueError("Send build and web search requests separately.")
            web_query = self.agent.validate_web_query(prompt, web_query)
            # Include active phone and provider keys, even when URL-encoded.
            try:
                task_notebook._check_secrets(
                    self, {"query": web_query, "decoded": unquote(web_query)}
                )
            except ValueError:
                raise ValueError("Remove possible credentials from your public search.") from None
        self.learning.yield_to_chat()
        with self.lock:
            if self.team.running:
                raise ValueError("An agent task is running. Finish or stop it under Agents.")
            if self.active is not None:
                raise ValueError("A turn is already running; wait or stop it")
            # A submitted preload and this turn use the same single-thread
            # executor. Reserve the turn behind that load so the first Send
            # works even while the selected weights are still starting.
            waiting_for_load = bool(self.loading)
            if conversation_id is not None and type(conversation_id) is not int:
                raise ValueError("Invalid conversation ID")
            build_review = "" if build_prompt is not None else None
            if review_id is not None:
                # Holding the app lock prevents another submission from replacing
                # the reviewed job between validation and reservation.
                with self.team.lock:
                    reviewed = self.team.jobs.get(False)
                    if not (
                        build_prompt
                        and reviewed
                        and reviewed["id"] == review_id
                        and reviewed.get("mode") == "lead"
                        and reviewed["status"] == "done"
                        and reviewed.get("_build_prompt") == build_prompt
                        and reviewed.get("answer", "").strip()
                    ):
                        raise ValueError(
                            "Review changed or unavailable. Run Laptop leads again or build from your own task."
                        )
                    build_review = reviewed["answer"]
                    if len(build_review) > 48000:
                        raise ValueError(
                            "Review too long to use in full. Shorten the task or build without it."
                        )
            # Reserve the worker before saving a title derived from the prompt.
            # A rejected first turn must not create an empty chat or project row.
            key = secrets.token_urlsafe(24)
            try:
                self.executor.submit(self._dispatch_chat, key, prompt, model)
            except (OSError, RuntimeError):
                raise ValueError("Chat worker unavailable. Try again shortly.") from None
            if conversation_id is None:
                conversation_id = (
                    ProjectService(self.agent.database).new_conversation(project_id, prompt[:80])
                    if project_id
                    else self.agent.new_conversation(prompt[:80])
                )
            if type(conversation_id) is not int:
                raise ValueError("Invalid conversation ID")
            self.agent.database.conversation(conversation_id)
            project = ProjectService(self.agent.database).for_conversation(conversation_id)
            if consult and project:
                raise ValueError("Use Ask Codex in a personal chat.")
            if project_id is not None and (not project or project["id"] != project_id):
                raise ValueError(
                    "This conversation belongs to a different scope; start a new project chat"
                )
            job = Job(
                key,
                conversation_id,
                build_review=build_review,
                think=think,
                web_query=web_query,
                research=research,
                voice_turn=voice_turn,
                consult=consult,
            )
            if voice_turn is not None:
                voice_turn.job = job
                job.streaming = True
                job.attached.set()
            if waiting_for_load:
                job.waiting = {"type": "waiting", "state": "waiting", "reason": "Loading model"}
                job.events.put_nowait(dict(job.waiting))
            self.load_error = None
            self.jobs = {k: j for k, j in self.jobs.items() if not j.done.is_set()}
            self.jobs[job.id] = job
            self.active = job.id
        return {"id": job.id, "conversation_id": conversation_id}

    def _dispatch_chat(self, key, prompt, model):
        # Wait for start() to publish an accepted job. A failed thread start
        # or conversation validation can leave an unclaimed callback queued.
        with self.lock:
            job = self.jobs.get(key) if self.active == key else None
            if job is not None:
                self.load_error = None
        if job is not None:
            self._run(job, prompt, model)

    def _run(self, job, prompt, model):
        def emit(event):
            if job.cancel.is_set() and event["type"] not in {"done", "error", "approval_closed"}:
                raise Cancelled("Browser disconnected or turn cancelled")
            if event["type"] == "waiting":
                job.waiting = dict(event) if event.get("state") == "waiting" else None
            elif event["type"] in {"route", "delta", "done", "error"}:
                job.waiting = None
            if job.voice_turn is not None:
                job.voice_turn.emit(event)
                return
            try:
                job.events.put(event, timeout=2)
            except queue.Full as exc:
                job.cancel.set()
                raise Cancelled("Browser stopped reading the response") from exc

        try:
            if not job.attached.wait(10):
                job.cancel.set()
                raise Cancelled("Browser did not connect to the response stream")
            if job.cancel.is_set():
                raise Cancelled("Turn cancelled")
            from contextlib import nullcontext

            from .web_search import research_enabled, research_scope

            with (
                research_scope(self.team)
                if job.web_query is not None and research_enabled()
                else nullcontext()
            ):
                answer = self.agent.ask(
                    prompt,
                    job.conversation_id,
                    self.approvals.bind(emit, job.cancel),
                    on_event=emit,
                    model=model,
                    cancel=job.cancel,
                    **({"build_review": job.build_review} if job.build_review is not None else {}),
                    **({"think": True} if job.think else {}),
                    **({"web_query": job.web_query} if job.web_query is not None else {}),
                    **({"research": True} if job.research else {}),
                    **({"spoken": True} if job.voice_turn and job.voice_turn.spoken else {}),
                    **({"consult": job.consult} if job.consult else {}),
                )
            emit({"type": "done", "answer": answer})
        except BaseException as exc:
            try:
                if job.voice_turn is not None:
                    job.voice_turn.emit({"type": "error"})
                else:
                    job.events.put_nowait(
                        {"type": "error", "error": str(exc) or "Turn interrupted"}
                    )
            except queue.Full:
                pass
        finally:
            job.waiting = None
            job.build_review = None
            job.web_query = None
            job.research = False
            job.voice_turn = job.consult = None
            with self.lock:
                if self.active == job.id:
                    self.active = None
                job.done.set()


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, address, app):
        if address[0] != "127.0.0.1":
            raise ValueError("The web interface only binds to 127.0.0.1")
        super().__init__(address, Handler)
        self.app = app
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.slots = threading.BoundedSemaphore(24)
        app.imports.recover_interrupted()
        app.background.start()
        app.learning.start()
        app.protection.start()
        if app.agent.settings.import_watch:
            app.watcher.start()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_close(self):
        for job in list(self.app.jobs.values()):
            job.request_cancel()
        self.app.protection.stop()
        self.app.model_setup.close()
        self.app.utilities.close()
        self.app.shared_chat.shutdown()
        self.app.team_chat.close()
        self.app.compute.close()
        self.app.prompt_studio.close()
        self.app.team.stop()
        self.app.load_cancel.set()
        self.app.warm.drop(shutdown=True)
        self.app.executor.shutdown(wait=False)
        self.app.learning.close()
        self.app.background.stop()
        self.app.imports.cancel.set()
        self.app.watcher.stop.set()
        if self.app.watcher.thread:
            self.app.watcher.thread.join(timeout=5)
        if self.app.import_thread:
            self.app.import_thread.join(timeout=5)
        if isinstance(self.app.agent.ollama, OllamaClient):
            self.app.agent.ollama.close()
        super().server_close()


def transcript_bytes(body):
    """Keep a single emoji from widening a multi-megabyte JSON string to UCS-4."""
    messages = body.get("messages", ())
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    if len(messages) <= 80 and sum(len(m.get("content") or "") for m in messages) < 131072:
        return encoder.encode(body).encode()
    # Encode the two unbounded lists one row at a time. Preserve field order,
    # separators and byte length so the gzip and plain HTTP paths agree.
    stream = io.BytesIO()
    stream.write(b"{")
    for index, (name, value) in enumerate(body.items()):
        if index:
            stream.write(b",")
        stream.write(encoder.encode(name).encode())
        stream.write(b":")
        if isinstance(value, list):
            stream.write(b"[")
            for position, row in enumerate(value):
                if position:
                    stream.write(b",")
                stream.write(encoder.encode(row).encode())
            stream.write(b"]")
        else:
            stream.write(encoder.encode(value).encode())
    stream.write(b"}")
    return stream.getvalue()


def accepts_gzip(values):
    """Only compress on explicit client support. Respect q=0 and malformed offers."""
    found = False
    for offer in ",".join(values).lower().split(","):
        name, *options = (part.strip() for part in offer.split(";"))
        if name != "gzip":
            continue
        if options:
            if len(options) != 1 or not re.fullmatch(
                r"q=(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", options[0]
            ):
                return False
            if float(options[0][2:]) <= 0:
                return False
        found = True
    return found


# Explicit public files only. Never include runtime data, API calls or download tickets.
_STATIC = Path(__file__).parent / "static"
_ASSETS = frozenset(
    """
    protection.js protection.css protection_devices.js protection_devices.css
    defense.js defense.css security_entry.css security_drills.js security_drills.css customize.js customize.css prompt_studio.js prompt_studio.css remote_chat.js remote_chat.css
    voice.js voice.css auto-web.js app.js imports.js people.js people.css continuity.js projects.js ocr.js dashboard.js tokens.js shell.js
    ai_apps.js ai_apps.css build_verify.js build_verify.css task_notebook.js task_notebook.css
    write_review.js write_review.css model_chat.js model_chat.css quick_tokens.css simple_nav.css
    operations.js build_shelf.js build_shelf.css organizer.js instagram-people.js learning.js phone.js computers.js pc_setup.js pc_setup.css
    utilities.css utilities.js hub.js hub.css hub_controls.js mod_workshop.js
    compute.js compute_earnings.js compute_spare.js compute_pool.js compute_gpu.js style.css
    """.split()
)


# The launch page itself stays uncached. Stamp only its allowlisted JS and
# CSS links, so a warm visit can skip a round trip for each unchanged file.
_LAUNCH_LINK = re.compile(rb'(<(?:script src|link rel="stylesheet" href)="/)([a-z0-9_.-]+)"')


def _asset_stamp(file):
    stat = file.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=2)
def _launch_names(file, stamp):
    # Compute's deferred template holds bare names that its module loader owns.
    return tuple(
        name
        for _, filename in _LAUNCH_LINK.findall(file.read_bytes())
        if (name := filename.decode()) in _ASSETS and not name.startswith("compute_")
    )


@lru_cache(maxsize=len(_ASSETS))
def _asset_version(file, stamp):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def _launch_versions(file, stamp):
    versions = []
    for name in _launch_names(file, stamp):
        asset = file.parent / name
        try:
            digest = _asset_version(asset, _asset_stamp(asset))
        except FileNotFoundError:
            # Preserve the original unversioned URL during a partial upgrade.
            continue
        versions.append((name.encode(), digest.encode()))
    return tuple(versions)


def _asset_bytes(file, versions):
    raw = file.read_bytes()
    if not versions:
        return raw
    lookup = dict(versions)

    def versioned(match):
        digest = lookup.get(match[2])
        if not digest:
            return match[0]
        return match[1] + match[2] + b"?v=" + digest + b'"'

    return _LAUNCH_LINK.sub(versioned, raw)


# Hold one full launch, including the static HTML template. A smaller LRU
# thrashes when the browser revalidates all scripts in the same order.
@lru_cache(maxsize=len(_ASSETS) + 1)
def _packed_asset(file, stamp, versions):
    """Keep only bounded, compressed frontend files. File replacements invalidate the key."""
    raw = _asset_bytes(file, versions)
    packed = gzip.compress(raw, compresslevel=3, mtime=0)
    return _asset_tag(packed), packed, hashlib.sha256(raw).hexdigest()


def _asset_tag(data):
    return '"' + hashlib.sha256(data).hexdigest() + '"'


def _request_fields(pairs):
    """Never let a second JSON field silently replace a choice or recipient."""
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Repeated request field")
        fields[key] = value
    return fields


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Request numbers must be finite")
    return value


class Handler(BaseHTTPRequestHandler):
    server_version = "JarvisLocal"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *_args):
        pass  # Do not log tokens, prompts, or paths.

    def _headers(
        self,
        status=200,
        content_type="application/json; charset=utf-8",
        length=None,
        download_name=None,
        encoded=None,
        asset_tag=None,
        versioned=False,
    ):
        self.send_response(status)
        if encoded is not None:
            self.send_header("Vary", "Accept-Encoding")
            if encoded:
                self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", content_type)
        if asset_tag:
            self.send_header(
                "Cache-Control",
                "private, max-age=86400, immutable"
                if versioned
                else "private, no-cache, must-revalidate",
            )
            self.send_header("ETag", asset_tag)
        else:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src http://127.0.0.1:8177/jarvis-panel; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        if length is not None:
            self.send_header("Content-Length", str(length))
        if download_name is not None:
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + quote(download_name, safe=""),
            )
        self.end_headers()

    def _asset(self, filename):
        # Keep the launch page (which may be opened with a token fragment)
        # out of all caches. Only the exact CSS/JS allowlist has validators.
        file = _STATIC / filename
        kind = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}[file.suffix]
        encoded = accepts_gzip(self.headers.get_all("Accept-Encoding", []))
        stamp = _asset_stamp(file)
        versions = _launch_versions(file, stamp) if filename == "index.html" else ()
        if encoded:
            tag, data, revision = _packed_asset(file, stamp, versions)
        else:
            data = _asset_bytes(file, versions)
            tag = _asset_tag(data)
            revision = tag[1:-1]
        if filename == "index.html":
            tag = None
        # Match the actual bytes served even if a file changed after loading
        # the page. Arbitrary, stale and duplicate query fields must revalidate.
        versioned = bool(tag) and self.path == f"/{filename}?v={revision}"
        options = dict(
            content_type=kind + "; charset=utf-8",
            encoded=encoded,
            asset_tag=tag,
            versioned=versioned,
        )
        if tag and any(
            part.strip().removeprefix("W/") in {tag, "*"}
            for value in self.headers.get_all("If-None-Match", [])
            for part in value.split(",")
        ):
            self._headers(304, **options)
            return
        self._headers(length=len(data), **options)
        self.wfile.write(data)

    def _json(self, body, status=200):
        raw = json.dumps(body, ensure_ascii=False).encode()
        self._headers(status, length=len(raw))
        self.wfile.write(raw)

    def _transcript(self, body):
        # Only authenticated saved transcripts. Never buffer live token events,
        # mix credentials into this body or spend time compressing tiny updates.
        raw = transcript_bytes(body)
        encoded = False
        if 4096 <= len(raw) <= 16 * 1024 * 1024 and accepts_gzip(
            self.headers.get_all("Accept-Encoding", [])
        ):
            packed = gzip.compress(raw, compresslevel=3, mtime=0)
            if len(packed) < len(raw):
                raw, encoded = packed, True
        self._headers(length=len(raw), encoded=encoded)
        self.wfile.write(raw)

    def _guard(self):
        self.agent_client = False
        if self.headers.get_all("Host") != [urlsplit(self.server.origin).netloc]:
            raise PermissionError("Invalid Host header")
        origins = self.headers.get_all("Origin")
        if origins and origins != [self.server.origin]:
            raise PermissionError("Cross-origin requests are blocked")
        if self.headers.get("Sec-Fetch-Site") not in {None, "none", "same-origin"}:
            raise PermissionError("Cross-site requests are blocked")
        path = urlsplit(self.path).path
        if path == voice.ASK or "X-Jarvis-Voice" in self.headers:
            voice.guard(self)
            return
        # This exact GET route consumes a short-lived, single-use capability.
        # Host, Origin, and Fetch-Site checks above still apply to downloads.
        ticket_download = self.command == "GET" and re.fullmatch(
            r"/api/import-download/[0-9a-f]{64}", path
        )
        if path.startswith("/api/") and not ticket_download:
            auth = self.headers.get_all("Authorization")
            if (
                (self.command, path) in agents.SCOPES
                and auth
                and len(auth) == 1
                and auth[0].isascii()
                and secrets.compare_digest(auth[0], "Bearer " + self.server.app.agent_token)
            ):
                self.agent_client = True
                return
            if (
                not auth
                or len(auth) != 1
                or not auth[0].isascii()
                or not secrets.compare_digest(auth[0], "Bearer " + self.server.app.token)
            ):
                raise PermissionError("Authentication required")

    def _body(self, *, maximum=1048576):
        if self.headers.get_all("Transfer-Encoding"):
            raise ValueError("Transfer-Encoding is unsupported")
        lengths = self.headers.get_all("Content-Length")
        if not lengths or len(lengths) != 1:
            raise ValueError("Content-Length required")
        if not re.fullmatch(r"[0-9]{1,18}", lengths[0].strip()):
            raise ValueError("Invalid request length")
        size = int(lengths[0])
        if not 0 < size <= maximum:
            raise ValueError("Request body exceeds limit")
        if (
            len(self.headers.get_all("Content-Type", [])) != 1
            or self.headers.get_content_type() != "application/json"
        ):
            raise ValueError("Content-Type must be application/json")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("Incomplete request body")
        try:
            body = json.loads(
                raw,
                object_pairs_hook=_request_fields,
                parse_float=_finite_number,
                parse_constant=_finite_number,
            )
        except (ValueError, RecursionError, OverflowError):
            raise ValueError("Expected valid JSON with unique fields and finite numbers") from None
        if not isinstance(body, dict):
            raise ValueError("Request must be a JSON object")
        return body

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        try:
            try:
                self._guard()
            except PermissionError:
                if self.path.startswith("/api/"):
                    self.server.app.protection.rejected()
                raise
            path = urlsplit(self.path).path
            app = self.server.app
            if method == "GET" and path.startswith("/") and (path == "/" or path[1:] in _ASSETS):
                self._asset("index.html" if path == "/" else path[1:])
                return
            db = app.agent.database
            if path.startswith("/api/voice") and voice.route(self, method, path):
                return
            if desktop_hub.route(self, method, path):
                return
            if ai_apps.route(self, method, path):
                return
            if shared_chat.route(self, method, path):
                return
            if team_chat.route(self, method, path):
                return
            if prompt_studio.route(self, method, path):
                return
            if customize_web.route(self, method, path):
                return
            if protection.route(self, method, path):
                return
            if defense_web.route(self, method, path):
                return
            if utilities.route(self, method, path):
                return
            if path == "/api/pc-setup":
                from . import pc_setup

                pc_setup.route(self, method, path)
                return
            if compute.route(self, method, path):
                return
            if task_notebook.route(self, method, path):
                return
            if build_verify.route(self, method, path):
                return
            if build_shelf.route(self, method, path):
                return
            if agents.route(self, method, path):
                return
            if ocr_web.route(self, method, path):
                return
            if project_web.route(self, method, path):
                return
            if continuity_web.route(self, method, path):
                return
            if recovery_web.route(self, method, path):
                return
            if method == "POST" and path == "/api/learning/feedback":
                body = self._body()
                self._keys(body, {"message_id", "rating"}, {"message_id", "rating"})
                self._json(db.rate_response(body["message_id"], body["rating"]))
                return
            if phone.route(self, method, path):
                return
            if learning_web.route(self, method, path):
                return
            if instagram_people_web.route(self, method, path):
                return
            if organizer_web.route(self, method, path):
                return
            if people_web.route(self, method, path):
                return
            if import_web.route(self, method, path):
                return
            if method == "GET" and path == "/api/status":
                models, error = app.display_inventory.models(
                    app.agent, refresh=self.headers.get("Cache-Control") == "no-cache"
                )
                policy = model_controls.read_policy(db)
                self._json(
                    {
                        "version": __version__,
                        "reasoning": reasoning.get_effort(app.agent.settings.home),
                        "display_name": Path.home().name.capitalize()
                        if re.fullmatch(r"[a-zA-Z]{1,20}", Path.home().name)
                        else "",
                        "models": models,
                        "routes": MODELS,
                        "starter_models": STARTER_MODELS,
                        "setup_pending": not self.agent_client and app.model_setup.pending(),
                        "setup_offered": bool(
                            not self.agent_client
                            and not models
                            and error
                            and app.model_setup.bundled
                            and not app.model_setup.marker.exists()
                        ),
                        "workspace": str(app.agent.settings.workspace),
                        "inbox": str(app.agent.settings.inbox),
                        "policy": app.agent.tools.policy,
                        "ollama_error": error,
                        "active_job": app.active,
                        **({} if self.agent_client else {"model_state": app.model_state()}),
                        "protection": None if self.agent_client else app.protection.summary(),
                        "model_policy": policy,
                        **model_controls.token_profiles(app.agent, policy),
                    }
                )
            elif method == "GET" and path == "/api/dashboard":
                self._json(dashboard_snapshot(app))
            elif method == "GET" and path == "/api/tools":
                self._json(
                    {
                        "workspace": str(app.agent.tools.workspace),
                        "inbox": str(app.agent.settings.inbox),
                        "policy": app.agent.tools.policy,
                        "tools": [schema["function"] for schema in app.agent.tools.schemas],
                        "access": app.agent.tools.catalog_access(),
                    }
                )
            elif method == "GET" and path == "/api/model-setup":
                self._json(app.model_setup.snapshot())
            elif method == "GET" and path == "/api/reasoning":
                self._json({"reasoning": reasoning.get_effort(app.agent.settings.home)})
            elif method == "GET" and path == "/api/model-state":
                self._json(app.model_state())
            elif method == "GET" and path == "/api/chat-tokens":
                # No provider inventory or GPU probes when adjusting a limit.
                self._json(
                    {
                        **model_controls.token_profiles(app.agent, model_controls.read_policy(db)),
                        "qwen4_limit": qwen4.MAX_CONTEXT,
                        "token_limits": model_controls.token_limits(),
                    }
                )
            elif method == "GET" and path == "/api/model-settings":
                self._json(
                    model_controls.snapshot(
                        app.agent,
                        inventory=app.display_inventory,
                        refresh=self.headers.get("Cache-Control") == "no-cache",
                    )
                )
            elif method == "GET" and path == "/api/runtime":
                self._json(runtime_snapshot(app))
            elif method == "GET" and path == "/api/project-brief":
                self._json(
                    project_brief(app, parse_qs(urlsplit(self.path).query).get("id", [""])[0])
                )
            elif method == "GET" and path == "/api/health":
                self._json(health_snapshot(app))
            elif method == "GET" and path == "/api/conversations":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"limit", "before", "q"} or any(
                    len(value) != 1 for value in query.values()
                ):
                    raise ValueError("Unknown or repeated conversation page parameters")
                if any(key in query for key in {"limit", "before", "q"}):
                    self._json(
                        db.conversation_page(
                            limit=int(query.get("limit", ["40"])[0]),
                            before=int(query["before"][0]) if "before" in query else None,
                            query=query.get("q", [""])[0],
                        )
                    )
                else:
                    self._json(db.conversations())
            elif method == "GET" and path.startswith("/api/conversations/"):
                conversation_id = int(path.rsplit("/", 1)[1])
                if not 1 <= conversation_id <= 2**63 - 1:
                    raise ValueError("Invalid conversation ID")
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"limit", "before", "after"} or any(
                    len(value) != 1 for value in query.values()
                ):
                    raise ValueError("Unknown or repeated transcript page parameters")
                if query:
                    transcript = db.transcript_page(
                        conversation_id,
                        include_project=True,
                        limit=int(query.get("limit", ["80"])[0]),
                        before=int(query["before"][0]) if "before" in query else None,
                        after=int(query["after"][0]) if "after" in query else None,
                    )
                else:
                    transcript = db.transcript(conversation_id, include_project=True)
                self._transcript(transcript)
            elif method == "GET" and path == "/api/memories":
                self._json(ProfileService(db).snapshot()["facts"])
            elif method == "GET" and path == "/api/memory-snapshot":
                self._json(
                    {
                        "facts": ProfileService(db).snapshot()["facts"],
                        "new_memory_token": token(None),
                    }
                )
            elif method == "GET" and path == "/api/sources":
                self._json(db.documents())
            elif method == "GET" and path == "/api/search":
                query = parse_qs(urlsplit(self.path).query).get("q", [""])[0]
                if len(query) > 4000:
                    raise ValueError("Search query is too long")
                self._json(app.agent.retriever.search(query, 10, semantic=False))
            elif method == "GET" and path == "/api/audit":
                self._json(db.recent_audit(100))
            elif method == "GET" and path.startswith("/api/events/"):
                self._events(path.rsplit("/", 1)[1])
            elif method == "POST":
                body = (
                    self._body(maximum=6 * qwen4.MAX_CONTEXT + 4096)
                    if path == "/api/chat"
                    else self._body()
                )
                if path == "/api/chat":
                    self._keys(
                        body,
                        {
                            "prompt",
                            "conversation_id",
                            "model",
                            "project_id",
                            "think",
                            "web_query",
                            "research",
                        },
                        {"prompt"},
                    )
                    if "web_query" in body and not isinstance(body["web_query"], str):
                        raise ValueError("Enter your web search as text.")
                    if "research" in body and "web_query" not in body:
                        raise ValueError("Page research requires a public web query.")
                    self._json(
                        app.start(
                            body["prompt"],
                            body.get("conversation_id"),
                            body.get("model"),
                            body.get("project_id"),
                            think=body.get("think", False),
                            web_query=body.get("web_query"),
                            research=body.get("research", False),
                        ),
                        202,
                    )
                elif path == "/api/page-validate":
                    self._keys(body, {"url"}, {"url"})
                    self._json(app.page_previews.validate(**body))
                elif path == "/api/page-preview":
                    self._keys(body, {"url"}, {"url"})
                    self._json(app.page_previews.prepare(**body))
                elif path == "/api/page-read":
                    fields = {"token", "url", "confirm"}
                    self._keys(body, fields, fields)
                    self._json(app.page_previews.read(**body))
                elif path == "/api/model-setup":
                    if body == {"action": "cancel"}:
                        app.model_setup.stop()
                    else:
                        self._keys(body, {"tag"}, {"tag"})
                        app.model_setup.start(body["tag"])
                    self._json(app.model_setup.snapshot(), 202)
                elif path == "/api/model-capacity":
                    self._keys(body, {"model"}, {"model"})
                    self._json(model_capacity.check(app, body["model"]))
                elif path == "/api/model-load":
                    self._keys(body, {"model"}, {"model"})
                    app.load(body["model"])
                    self._json({"ok": True}, 202)
                elif path == "/api/model-unload":
                    self._keys(body, {"model", "intent"}, {"model"})
                    if "intent" in body and body["intent"] not in ("cancel", "unload"):
                        raise ValueError("Invalid model action")
                    unload = getattr(app.agent.ollama, "unload", None)
                    if not callable(unload):
                        raise ValueError("This provider does not support unloading")
                    with app.lock, open(str(db.path) + ".agent.lock", "a") as lock:
                        if app.active is not None:
                            raise ValueError("Stop or finish the active turn before unloading")
                        if app.laptop_reserved():
                            raise ValueError(
                                "Stop or finish the laptop agent task before unloading."
                            )
                        # The load can finish between the UI preflight and this lock.
                        # Preserve legacy clients that submitted just a model name.
                        if "intent" in body and (body["intent"] == "cancel") != bool(app.loading):
                            raise ValueError("Model status changed. Check the new action.")
                        if app.loading:
                            if qwen4.canonical_model(body["model"]) != app.loading:
                                raise ValueError("Another model is loading")
                            app.load_cancel.set()
                            self._json({"ok": True})
                            return
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError as exc:
                            raise ValueError(
                                "A local model is busy. Try again when it finishes."
                            ) from exc
                        native_model = qwen4.canonical_model(body["model"])
                        if native_model:
                            app.warm.drop(native_model)
                        else:
                            unload(body["model"])
                    self._json({"ok": True})
                elif path == "/api/reasoning":
                    self._keys(body, {"reasoning"}, {"reasoning"})
                    with app.lock:
                        level = reasoning.save_effort(app.agent.settings.home, body["reasoning"])
                    self._json({"reasoning": level})
                elif path == "/api/model-settings":
                    allowed = {"policy", "context_tokens", "response_tokens", "scope"}
                    self._keys(body, allowed, set())
                    if not body:
                        raise ValueError("Provide a model policy or token allocation")
                    budget_fields = {"context_tokens", "response_tokens"}
                    if "scope" in body and (
                        body["scope"] not in ("shared", "qwen4") or not budget_fields.issubset(body)
                    ):
                        raise ValueError("Choose a valid model scope and both token limits")
                    if "policy" in body and budget_fields.intersection(body):
                        raise ValueError("Save model policy and token allocation separately")
                    result = {"ok": True}
                    if "policy" in body:
                        with app.lock:
                            if app.loading:
                                raise ValueError("Finish loading before changing the default model")
                            if app.laptop_reserved():
                                raise ValueError(
                                    "Finish the laptop agent task before changing the default model."
                                )
                            if body["policy"] != model_controls.read_policy(db):
                                model_controls.save_policy(db, body["policy"])
                                app.warm.drop()
                        result["policy"] = body["policy"]
                    if budget_fields.intersection(body):
                        if not budget_fields.issubset(body):
                            raise ValueError("Provide both context_tokens and response_tokens")
                        with app.lock:
                            if app.active is not None or app.loading or app.laptop_reserved():
                                raise ValueError(
                                    "Finish or stop the current turn before changing token allocation"
                                )
                            native = body.get("scope") == "qwen4"
                            previous = model_controls.read_token_budget(
                                db,
                                app.agent.settings.context_tokens,
                                app.agent.settings.response_tokens,
                                native=True,
                            )
                            budget = model_controls.save_token_budget(
                                db, body["context_tokens"], body["response_tokens"], native=native
                            )
                            if not native:
                                model_controls.apply_token_budget(
                                    app.agent, budget, app.token_budget_defaults
                                )
                            profiles = model_controls.token_profiles(
                                app.agent, model_controls.read_policy(db)
                            )
                            # A shared edit also affects native Qwen until an
                            # explicit native override is saved.
                            if previous != profiles["qwen4_budget"]:
                                app.warm.update_budget(previous, profiles["qwen4_budget"])
                        result["token_budget"] = budget
                        result["profiles"] = profiles
                    self._json(result)
                elif path == "/api/cancel":
                    self._keys(body, {"id"}, {"id"})
                    with app.lock:
                        job = app.jobs.get(body["id"])
                        if not job:
                            raise ValueError("Turn not found")
                        job.request_cancel()
                    self._json({"ok": True})
                elif path == "/api/approve":
                    self._keys(body, {"id", "digest", "allow"}, {"id", "digest", "allow"})
                    app.approvals.resolve(body["id"], body["digest"], body["allow"])
                    self._json({"ok": True})
                elif path == "/api/memory":
                    self._keys(
                        body, {"key", "value", "delete", "review_token"}, {"key", "review_token"}
                    )
                    if type(body["key"]) is not str:
                        raise ValueError("Memory key must be a string")
                    if "delete" in body and type(body["delete"]) is not bool:
                        raise ValueError("delete must be boolean")
                    ProfileService(db).update(
                        body["key"],
                        body.get("value"),
                        body["review_token"],
                        body.get("delete", False),
                    )
                    self._json({"ok": True})
                elif path == "/api/delete-conversation":
                    fields = {"id", "updated_at", "last_message_id", "confirm"}
                    self._keys(body, fields, fields)
                    if body["confirm"] is not True:
                        raise ValueError("Confirm deletion of this chat.")
                    app.delete_conversation(
                        body["id"],
                        updated_at=body["updated_at"],
                        last_message_id=body["last_message_id"],
                    )
                    self._json({"ok": True})
                elif path == "/api/rename":
                    self._keys(body, {"id", "title"}, {"id", "title"})
                    if type(body["id"]) is not int:
                        raise ValueError("Invalid conversation ID")
                    db.rename_conversation(body["id"], body["title"])
                    self._json({"ok": True})
                else:
                    self._json({"error": "Not found"}, 404)
            else:
                self._json({"error": "Not found"}, 404)
        except PermissionError as exc:
            self._reject(str(exc), 403)
        except (ValueError, TypeError, KeyError) as exc:
            self._reject(str(exc), 400)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            self._reject("Internal error; check the local database and restart if necessary", 500)

    def _reject(self, message, status):
        # A tab can close while an expired session's last poll is being rejected.
        # This write runs inside an exception handler, outside the transport catch above.
        try:
            if getattr(self, "path", "") == voice.ASK:
                raw = {
                    400: b"Dictate one question of up to 2,000 characters.",
                    403: b"Check your private JARVIS voice key and try again.",
                }.get(status, b"Voice is unavailable. Try again shortly.")
                self._headers(status, "text/plain; charset=utf-8", len(raw))
                self.wfile.write(raw)
            else:
                self._json({"error": message}, status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    @staticmethod
    def _keys(body, allowed, required):
        if set(body) - allowed or required - set(body):
            raise ValueError("Unknown or missing request fields")

    def _events(self, job_id):
        app = self.server.app
        with app.lock:
            job = app.jobs.get(job_id)
            if not job or job.streaming:
                raise ValueError("Response stream not found or already attached")
            job.streaming = True
        terminal = False
        try:
            self._headers(content_type="application/x-ndjson; charset=utf-8")
            job.attached.set()
            while True:
                try:
                    event = job.events.get(timeout=0.5)
                except queue.Empty:
                    if job.done.is_set():
                        break
                    event = {"type": "heartbeat"}
                if job.discarded.is_set():
                    break
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()
                if event["type"] in {"done", "error"}:
                    terminal = True
                    break
        finally:
            if not terminal:
                job.request_cancel()
