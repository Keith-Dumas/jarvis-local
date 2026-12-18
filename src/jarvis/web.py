"""Single-user loopback web server. No framework, CDN, or cloud service."""

from __future__ import annotations

import fcntl
import gzip
import json
import os
import queue
import re
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import (
    __version__,
    agents,
    coder,
    companion_web,
    continuity_web,
    import_web,
    instagram_people_web,
    learning_web,
    model_controls,
    ocr_web,
    organizer_web,
    phone,
    project_web,
    qwen4,
    qwen4_adapters,
    recovery_web,
)
from .agent import JarvisAgent
from .approvals import ApprovalBroker
from .background import BackgroundJobs
from .dashboard import project_brief
from .dashboard import snapshot as dashboard_snapshot
from .health import snapshot as health_snapshot
from .import_service import ImportService, InboxWatcher
from .ollama import OllamaClient
from .profile import ProfileService, token
from .projects import ProjectService
from .routing import MODELS, QWEN_POLICIES
from .runtime import public_provider_error
from .runtime import snapshot as runtime_snapshot
from .streaming import Cancelled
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
    waiting: dict | None = None


def open_mira(home):
    """Launch the installed desktop companion without sharing either web token."""
    desktop = Path.home() / "Desktop" / "jarvis-companion"
    python = desktop / ".venv/bin/python"
    launcher = desktop / "scripts/launch.py"
    if (
        home != Path.home() / ".local/share/jarvis"
        or not python.is_file()
        or not launcher.is_file()
        or launcher.resolve() != launcher
    ):
        raise ValueError("Mira is unavailable here. Check the Mira Companion desktop shortcut.")
    # A separate user service lets Mira outlive a JARVIS restart. The launcher's
    # browser opens on this desktop and the microphone remains off until Call.
    try:
        subprocess.run(
            [
                "/usr/bin/systemd-run",
                "--user",
                "--collect",
                "--quiet",
                "--property=ExitType=cgroup",
                "--",
                str(python),
                "-I",
                str(launcher),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not open Mira. Use the Mira Companion desktop shortcut.") from exc


class WebApp:
    def __init__(self, agent: JarvisAgent, token: str | None = None):
        self.agent = agent
        # Keep the spawning thread alive while an idle model is available.
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-chat")
        self.warm = WarmSlot(agent.settings.database)
        self.loading = self.load_error = None
        self.load_cancel = threading.Event()
        if isinstance(agent.ollama, OllamaClient):
            agent.warm = self.warm
        self.token = token or self._token(agent.settings.home / "web-token")
        self.agent_token = self._token(agent.settings.home / "agent-client-token")
        self.companion_token = companion_web.inbox_key(agent.settings.home)
        self.approvals = ApprovalBroker(agent.settings.approval_timeout)
        self.jobs = {}
        self.import_downloads = {}
        self.lock = threading.Lock()
        self.last_mira_launch = -float("inf")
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

    def model_state(self):
        policy = model_controls.read_policy(self.agent.database)
        default = (
            QWEN_POLICIES.get(policy)
            if self.agent.settings.auto_route
            else qwen4.canonical_model(self.agent.settings.chat_model)
        )
        with self.lock:
            return {
                "idle": self.warm.snapshot(),
                "loading": self.loading,
                "error": self.load_error,
                "active": self.active is not None,
                "default_model": default,
            }

    def load(self, model):
        alias = qwen4.canonical_model(model)
        if not alias or not isinstance(self.agent.ollama, OllamaClient) or not qwen4.assets(alias):
            raise ValueError("Choose an installed local Qwen 4 model")
        with self.lock:
            if self.active or self.loading or self.team.running:
                raise ValueError("Wait for loading or the current reply to finish")
            self.load_error = None
            self.loading = alias
            self.load_cancel = threading.Event()
            self.executor.submit(self._preload, alias, self.load_cancel)

    def _preload(self, model, cancel):
        # Load weights only, with no prompt, transcript, retrieval or tool access.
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
                turn = self.agent.ollama.qwen_turn(cancel, model)
                turn.adapter = adapter
                turn.context, turn.response_tokens = context, reply
                turn.timeout = 1800 if context > qwen4.STANDARD_CONTEXT else turn.timeout
                turn.adaptive_timeout = context > qwen4.STANDARD_CONTEXT
                turn._grow(qwen4.request_window(context, reply, 4096, 2), time.monotonic() + 120)
                if not self.warm.park(None, turn):
                    raise ValueError(
                        "Preloading needs an available NVIDIA GPU. You can still send a message."
                    )
        except (ValueError, qwen4.StreamError) as exc:
            error = str(exc)
        except Exception:
            error = "Could not load Qwen 4. Check Settings → Runtime and try again."
        finally:
            if turn and not getattr(turn, "parked", False):
                turn.resources.close()
            with self.lock:
                if cancel.is_set():
                    self.warm.drop()
                self.load_error = None if cancel.is_set() else error
                self.loading = None

    def start(self, prompt, conversation_id, model=None, project_id=None):
        if project_id is not None and (
            not isinstance(project_id, str) or not re.fullmatch("[0-9a-f]{32}", project_id)
        ):
            raise ValueError("Invalid project ID")
        if model is not None and (not isinstance(model, str) or len(model) > 200):
            raise ValueError("Invalid model selection")
        if model and model.strip().casefold() in {coder.MODEL, coder.MODEL.removesuffix(":latest")}:
            raise ValueError("This checkpoint is for benchmarking only. Choose a chat model.")
        budget = self.agent.chat_budget(model, model_controls.read_policy(self.agent.database))
        limit = model_controls.prompt_limit(budget, self.token_budget_defaults)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > limit:
            raise ValueError(f"Enter a message of up to {limit:,} characters for this model")
        self.learning.yield_to_chat()
        with self.lock:
            if self.team.running:
                raise ValueError("An agent task is running. Finish or stop it under Agents.")
            if self.active is not None:
                raise ValueError("A turn is already running; wait or stop it")
            if self.loading:
                raise ValueError("Qwen 4 is still loading. Wait for it to become ready.")
            self.load_error = None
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
            if project_id is not None and (not project or project["id"] != project_id):
                raise ValueError(
                    "This conversation belongs to a different scope; start a new project chat"
                )
            self.jobs = {k: j for k, j in self.jobs.items() if not j.done.is_set()}
            job = Job(secrets.token_urlsafe(24), conversation_id)
            self.jobs[job.id] = job
            self.active = job.id
        self.executor.submit(self._run, job, prompt, model)
        return {"id": job.id, "conversation_id": conversation_id}

    def _run(self, job, prompt, model):
        def emit(event):
            if job.cancel.is_set() and event["type"] not in {"done", "error", "approval_closed"}:
                raise Cancelled("Browser disconnected or turn cancelled")
            if event["type"] == "waiting":
                job.waiting = dict(event) if event.get("state") == "waiting" else None
            elif event["type"] in {"route", "delta", "done", "error"}:
                job.waiting = None
            try:
                job.events.put(event, timeout=2)
            except queue.Full as exc:
                job.cancel.set()
                raise Cancelled("Browser stopped reading the response") from exc

        try:
            if not job.attached.wait(10):
                job.cancel.set()
                raise Cancelled("Browser did not connect to the response stream")
            answer = self.agent.ask(
                prompt,
                job.conversation_id,
                lambda name, args: self.approvals.request(name, args, emit, job.cancel),
                on_event=emit,
                model=model,
                cancel=job.cancel,
            )
            emit({"type": "done", "answer": answer})
        except BaseException as exc:
            try:
                job.events.put_nowait({"type": "error", "error": str(exc) or "Turn interrupted"})
            except queue.Full:
                pass
        finally:
            job.waiting = None
            job.done.set()
            with self.lock:
                if self.active == job.id:
                    self.active = None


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
            job.cancel.set()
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
        super().server_close()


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
    ):
        self.send_response(status)
        if encoded is not None:
            self.send_header("Vary", "Accept-Encoding")
            if encoded:
                self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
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

    def _json(self, body, status=200):
        raw = json.dumps(body, ensure_ascii=False).encode()
        self._headers(status, length=len(raw))
        self.wfile.write(raw)

    def _transcript(self, body):
        # Only authenticated saved transcripts. Never buffer live token events,
        # mix credentials into this body or spend time compressing tiny updates.
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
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
        # This exact GET route consumes a short-lived, single-use capability.
        # Host, Origin, and Fetch-Site checks above still apply to downloads.
        ticket_download = self.command == "GET" and re.fullmatch(
            r"/api/import-download/[0-9a-f]{64}", path
        )
        if path.startswith("/api/") and not ticket_download:
            auth = self.headers.get_all("Authorization")
            key = (
                self.server.app.companion_token
                if (self.command, path) in companion_web.ROUTES
                else self.server.app.token
            )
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
                key is None
                or not auth
                or len(auth) != 1
                or not auth[0].isascii()
                or not secrets.compare_digest(auth[0], "Bearer " + key)
            ):
                raise PermissionError("Authentication required")

    def _body(self, *, maximum=1048576):
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("Transfer-Encoding is unsupported")
        lengths = self.headers.get_all("Content-Length")
        if not lengths or len(lengths) != 1:
            raise ValueError("Content-Length required")
        size = int(lengths[0])
        if not 0 < size <= maximum:
            raise ValueError("Request body exceeds limit")
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Content-Type must be application/json")
        body = json.loads(self.rfile.read(size))
        if not isinstance(body, dict):
            raise ValueError("Request must be a JSON object")
        return body

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        try:
            self._guard()
            path = urlsplit(self.path).path
            app = self.server.app
            db = app.agent.database
            if agents.route(self, method, path):
                return
            if companion_web.route(self, method, path):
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
            if import_web.route(self, method, path):
                return
            if method == "GET" and path in {
                "/",
                "/app.js",
                "/imports.js",
                "/continuity.js",
                "/projects.js",
                "/ocr.js",
                "/dashboard.js",
                "/tokens.js",
                "/shell.js",
                "/operations.js",
                "/organizer.js",
                "/instagram-people.js",
                "/learning.js",
                "/phone.js",
                "/computers.js",
                "/style.css",
            }:
                filename = {
                    "/": "index.html",
                    "/app.js": "app.js",
                    "/imports.js": "imports.js",
                    "/continuity.js": "continuity.js",
                    "/projects.js": "projects.js",
                    "/ocr.js": "ocr.js",
                    "/dashboard.js": "dashboard.js",
                    "/tokens.js": "tokens.js",
                    "/shell.js": "shell.js",
                    "/operations.js": "operations.js",
                    "/organizer.js": "organizer.js",
                    "/instagram-people.js": "instagram-people.js",
                    "/learning.js": "learning.js",
                    "/phone.js": "phone.js",
                    "/computers.js": "computers.js",
                    "/style.css": "style.css",
                }[path]
                raw = (Path(__file__).parent / "static" / filename).read_bytes()
                content_type = {
                    "/": "text/html",
                    "/app.js": "text/javascript",
                    "/imports.js": "text/javascript",
                    "/continuity.js": "text/javascript",
                    "/projects.js": "text/javascript",
                    "/ocr.js": "text/javascript",
                    "/dashboard.js": "text/javascript",
                    "/tokens.js": "text/javascript",
                    "/shell.js": "text/javascript",
                    "/operations.js": "text/javascript",
                    "/organizer.js": "text/javascript",
                    "/instagram-people.js": "text/javascript",
                    "/learning.js": "text/javascript",
                    "/phone.js": "text/javascript",
                    "/computers.js": "text/javascript",
                    "/style.css": "text/css",
                }[path]
                self._headers(content_type=content_type + "; charset=utf-8", length=len(raw))
                self.wfile.write(raw)
            elif method == "GET" and path == "/api/status":
                try:
                    provider = app.agent.ollama
                    if isinstance(provider, OllamaClient):
                        provider = OllamaClient(app.agent.settings.ollama_url, timeout=3)
                    models, error = provider.models(), None
                except Exception as exc:
                    models, error = [], public_provider_error(exc)
                    if isinstance(app.agent.ollama, OllamaClient):
                        models = qwen4.installed_models()
                policy = model_controls.read_policy(db)
                self._json(
                    {
                        "version": __version__,
                        "display_name": Path.home().name.capitalize()
                        if re.fullmatch(r"[a-zA-Z]{1,20}", Path.home().name)
                        else "",
                        "models": models,
                        "routes": MODELS,
                        "workspace": str(app.agent.settings.workspace),
                        "inbox": str(app.agent.settings.inbox),
                        "policy": app.agent.tools.policy,
                        "ollama_error": error,
                        "active_job": app.active,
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
                    }
                )
            elif method == "GET" and path == "/api/model-state":
                self._json(app.model_state())
            elif method == "GET" and path == "/api/model-settings":
                self._json(model_controls.snapshot(app.agent))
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
                        body, {"prompt", "conversation_id", "model", "project_id"}, {"prompt"}
                    )
                    self._json(
                        app.start(
                            body["prompt"],
                            body.get("conversation_id"),
                            body.get("model"),
                            body.get("project_id"),
                        ),
                        202,
                    )
                elif path == "/api/mira/open":
                    self._keys(body, set(), set())
                    if self.path != path or self.headers.get_all("Origin") != [self.server.origin]:
                        raise PermissionError("Open Mira from the local JARVIS page.")
                    with app.lock:
                        if time.monotonic() - app.last_mira_launch < 5:
                            raise ValueError("Mira was just requested. Check the desktop browser.")
                        app.last_mira_launch = time.monotonic()
                    open_mira(app.agent.settings.home)
                    self._json({"ok": True}, 202)
                elif path == "/api/model-load":
                    self._keys(body, {"model"}, {"model"})
                    app.load(body["model"])
                    self._json({"ok": True}, 202)
                elif path == "/api/model-unload":
                    self._keys(body, {"model"}, {"model"})
                    unload = getattr(app.agent.ollama, "unload", None)
                    if not callable(unload):
                        raise ValueError("This provider does not support unloading")
                    with app.lock, open(str(db.path) + ".agent.lock", "a") as lock:
                        if app.active is not None:
                            raise ValueError("Stop or finish the active turn before unloading")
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
                            if body["policy"] != model_controls.read_policy(db):
                                model_controls.save_policy(db, body["policy"])
                                app.warm.drop()
                        result["policy"] = body["policy"]
                    if budget_fields.intersection(body):
                        if not budget_fields.issubset(body):
                            raise ValueError("Provide both context_tokens and response_tokens")
                        with app.lock:
                            if app.active is not None or app.loading:
                                raise ValueError(
                                    "Finish or stop the current turn before changing token allocation"
                                )
                            native = body.get("scope") == "qwen4"
                            previous = model_controls.read_token_budget(
                                db,
                                app.agent.settings.context_tokens,
                                app.agent.settings.response_tokens,
                                native=native,
                            )
                            budget = model_controls.save_token_budget(
                                db, body["context_tokens"], body["response_tokens"], native=native
                            )
                            if native and previous != budget:
                                app.warm.drop()
                            elif not native:
                                model_controls.apply_token_budget(
                                    app.agent, budget, app.token_budget_defaults
                                )
                        result["token_budget"] = budget
                    self._json(result)
                elif path == "/api/cancel":
                    self._keys(body, {"id"}, {"id"})
                    with app.lock:
                        job = app.jobs.get(body["id"])
                        if not job:
                            raise ValueError("Turn not found")
                        job.cancel.set()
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
            self._json({"error": str(exc)}, 403)
        except (ValueError, TypeError, KeyError) as exc:
            self._json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            self._json(
                {"error": "Internal error; check the local database and restart if necessary"}, 500
            )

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
        self._headers(content_type="application/x-ndjson; charset=utf-8")
        job.attached.set()
        terminal = False
        try:
            while True:
                try:
                    event = job.events.get(timeout=0.5)
                except queue.Empty:
                    if job.done.is_set():
                        break
                    event = {"type": "heartbeat"}
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode() + b"\n")
                self.wfile.flush()
                if event["type"] in {"done", "error"}:
                    terminal = True
                    break
        finally:
            if not terminal and not job.done.is_set():
                job.cancel.set()
