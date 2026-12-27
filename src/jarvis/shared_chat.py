"""Optional, owner-installed shared-model session. Browser actions never carry SSH settings.

The private launcher has the pinned host keys and fixed deployment plan. It
receives only a start signal followed by chat messages via an anonymous pipe.
"""

import hashlib
import json
import os
import secrets
import select
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import agent_inventory, agent_nodes, compute_nodes, compute_roles, qwen4

_IDLE = 900
_FILES = (
    "web_bridge.py",
    "launch.py",
    "trial.py",
    "cluster.py",
    "session_chat.py",
    "remote",
    "exec-remote",
    "fast-server",
    "askpass",
)
_MISSING = "Shared chat needs a verified three-PC launcher on this laptop."
_CHANGED = "Shared PC access changed. Check the paired PCs and their permissions in Compute."
_RETRY = "Check the paired PC in Compute and use Retry AI if needed."
_ERRORS = {
    "startup": "Could not start the private launcher. Check that no shared session is open.",
    "worker1": "Could not connect to the GPU PC. Check its power and connection.",
    "worker2": "Could not sign in to the CPU PC. Check the password prompt on the laptop.",
    "connected": "Could not release the paired model. " + _RETRY,
    "preflight": "The launcher stopped while checking the PCs. Check both connections.",
    "host_power": "Plug the laptop into AC power, then try again.",
    "host_memory": "Free at least 24,000 MiB of RAM on the laptop.",
    "host_gpu": "The laptop GPU still has more than 550 MiB in use. Finish other GPU jobs.",
    "host_lock": "Another JARVIS process is using the laptop model. Finish that task first.",
    "host_port": "A laptop tunnel is still in use. Finish the other shared session first.",
    "host_check": "Check the private runtime files, laptop permissions and NVIDIA driver.",
    "worker1_gpu": "The remote GPU stayed busy. Finish other GPU work before sharing.",
    "worker1_memory": "Free at least 5 GiB of RAM on the GPU PC.",
    "worker2_memory": "Free at least 5 GiB of RAM on the CPU PC.",
    "worker1_disk": "Free at least 6,500 MiB of disk space on the GPU PC.",
    "worker2_disk": "Free at least 6,500 MiB of disk space on the CPU PC.",
    "worker1_port": "A prior GPU PC worker is still active. Check the shared cleanup instructions.",
    "worker2_port": "A prior CPU PC worker is still active. Check the shared cleanup instructions.",
    "worker1_probe": "Could not check the GPU PC. Check Wi-Fi and its NVIDIA driver.",
    "worker2_probe": "Could not check the CPU PC. Check its connection and SSH access.",
    "starting": "Could not prepare the shared workers. Check both connections and free space.",
    "loading": "Shared model load failed. Check power, memory and both connections.",
    "ready": "Shared chat disconnected. Check power, memory and both connections.",
    "incomplete": "Reply incomplete. Shorten your message or start a new shared chat.",
    "stale": "A prior shared session needs cleanup. Use the private launcher’s cleanup option.",
}
_STAGES = {
    "startup": "Starting private chat…",
    "worker1": "Connecting to the GPU PC…",
    "worker2": "Check the laptop for a CPU PC SSH password prompt.",
    "connected": "Freeing both GPUs…",
    "preflight": "Checking memory and power…",
    "starting": "Preparing the two PCs…",
    "loading": "Loading Qwen across all three PCs. This can take several minutes.",
}


class _Unavailable(Exception):
    """Only safe, locally written messages can reach the browser."""


class _Stopped(Exception):
    pass


@dataclass(frozen=True)
class _Binding:
    folder: Path
    role: str
    revision: str
    workers: tuple
    files: tuple
    expires: int
    reasoning_control: bool = False


def _binding(app):
    home = app.agent.settings.home
    if home != Path.home() / ".local/share/jarvis":
        raise _Unavailable(_MISSING)
    folder = home.parent / "jarvis-shared/session.private35"
    if not folder.exists():
        raise _Unavailable(_MISSING)
    if app.team.remote_paused:
        raise _Unavailable("Resume remote AI access in Agents to use shared chat.")
    if not qwen4.assets(qwen4.ABLITERATED_MODEL):
        raise _Unavailable("Install the laptop’s Qwen 4 35B model first.")
    try:
        compute_nodes.private(folder.parent, True)
        compute_nodes.private(folder, True)
        config = folder / "web.json"
        stamp = compute_nodes.private(config)
        plan = json.loads(config.read_bytes())
        files = [stamp]
        for name in _FILES:
            path = folder / name
            files.append(compute_nodes.private(path))
            if hashlib.sha256(path.read_bytes()).hexdigest() != plan["sha256"][name]:
                raise _Unavailable(_MISSING)
        if compute_nodes.private(config) != stamp or plan["version"] != 1:
            raise _Unavailable(_MISSING)
        role = plan["role"]
        pair = compute_roles._pair(app.compute.home, role)
        if pair.mode != "ai":
            raise _Unavailable("Switch the paired GPU PC to AI in Compute before sharing.")
        workers = plan["workers"]
        if len(workers) != 2 or pair.agent["id"] not in workers:
            raise _Unavailable(_CHANGED)
        expires = pair.expires
        revisions = []
        for name, route in workers.items():
            item, stamp = app.team.registry._read(name, with_stamp=True)
            if (
                not item["enabled"]
                or compute_nodes.ssh_target(home, item["target"]) != route
                or app.team.registry._reservation(item)
            ):
                raise _Unavailable(_CHANGED)
            expires = min(expires, item["expires"])
            revisions.append((name, agent_nodes.revision(name, stamp)))
        if expires - time.time() < 180:
            raise _Unavailable("Renew the paired PC permissions before using shared chat.")
        return _Binding(
            folder,
            role,
            pair.revision,
            tuple(revisions),
            tuple(files),
            expires,
            plan.get("reasoning_control") is True,
        )
    except compute_roles.INVALID:
        raise _Unavailable(_CHANGED) from None


def _messages(items):
    if type(items) is not list or len(items) not in range(1, 22, 2):
        raise ValueError("Use a short conversation ending with your own message.")
    total = 0
    for index, item in enumerate(items):
        if (
            type(item) is not dict
            or set(item) != {"role", "content"}
            or item["role"] != ("assistant" if index % 2 else "user")
            or type(item["content"]) is not str
            or not item["content"].strip()
            or "\x00" in item["content"]
        ):
            raise ValueError("Use alternating user and assistant messages.")
        total += len(item["content"])
    if total > 24000:
        raise ValueError("Shorten your message or start a new shared chat.")
    try:
        return json.dumps(items, ensure_ascii=False).encode() + b"\n"
    except UnicodeError:
        raise ValueError("This message contains invalid characters.") from None


@contextmanager
def _process(folder):
    # Keep launcher diagnostics and credentials out of both HTTP and the journal.
    unit = "jarvis-shared-" + secrets.token_hex(12) + ".service"
    flags = (
        "UMask=0077",
        "LimitCORE=0",
        "MemoryHigh=38G",
        "MemoryMax=40G",
        "MemorySwapMax=0",
        "RuntimeMaxSec=7000",
        "KillMode=mixed",
        "TimeoutStopSec=90",
    )
    proc = subprocess.Popen(
        [
            "/usr/bin/systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--wait",
            "--pipe",
            "--unit=" + unit,
            "--working-directory=" + str(folder),
            *("-p" + flag for flag in flags),
            sys.executable,
            "-u",
            str(folder / "web_bridge.py"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        yield proc
    finally:
        proc.stdin.close()
        if proc.poll() is None:
            # Signal only our transient unit. Its Python launcher unwinds the
            # SSH tunnels and scoped remote workers, including during loading.
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["/usr/bin/systemctl", "--user", "stop", "--no-block", unit],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
        try:
            proc.wait(timeout=100)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise _Unavailable("Shared shutdown timed out. " + _RETRY) from None
        finally:
            proc.stdout.close()


@contextmanager
def _reserve(app, binding):
    """Pause only the enrolled idle service, preserving the AI scheduling reservation.

    The same role lock excludes Compute changes for the entire lease. Never
    remove the hub's held-role marker or enable any Compute jobs, even on loss
    of a remote machine. The existing service can then be retried from Compute.
    """
    monitor = app.compute
    name = binding.role
    with compute_roles._interlock(monitor.home):
        with monitor.lock:
            pair = compute_roles._current(monitor, name, binding.revision)
            job = monitor.workers.get(name)
            if (
                monitor.switching
                or monitor.pool.active_device() == name
                or (job and job.active_device())
            ):
                raise _Unavailable("Wait for the paired PC to finish its current job.")
            monitor.switching = name
        handoff = False

        def release():
            nonlocal handoff
            if handoff:
                raise _Unavailable(_CHANGED)
            compute_roles._current(monitor, name, binding.revision)
            app.warm.drop()
            handoff = True
            compute_roles._change_service(monitor, pair, "compute")

        try:
            yield release
        finally:
            try:
                if handoff:
                    compute_roles._current(monitor, name, binding.revision)
                    compute_roles._change_service(monitor, pair, "ai")
                    registry = app.team.registry
                    registry._invalidate_health(pair.agent["id"])
                    # systemd reports start before the weights are ready. Reuse
                    # the original restricted health command without changing
                    # registration files or probing after a remote pause.
                    deadline = time.monotonic() + 35
                    while not app.team.remote_paused and not monitor.closed.is_set():
                        compute_roles._current(monitor, name, binding.revision)
                        if registry._health(pair.agent)["online"]:
                            registry._invalidate_health(pair.agent["id"])
                            break
                        if time.monotonic() >= deadline:
                            raise _Unavailable("The normal PC model is still starting. " + _RETRY)
                        monitor.closed.wait(1)
            except (OSError, ValueError, subprocess.SubprocessError):
                raise _Unavailable(
                    "Could not confirm the normal model restarted. " + _RETRY
                ) from None
            finally:
                with monitor.lock:
                    monitor.switching = None
                    monitor.cache.pop(name, None)


class SharedChat:
    """Single volatile shared session. app.lock owns all visible state."""

    def __init__(self, app):
        self.app = app
        self.ident = self.answer = self.error = self.stage = ""
        self.state = "idle"
        self.thread = None
        self.pending = None
        self.stop = threading.Event()
        self._busy = threading.Event()
        self.closed = False

    def busy(self):
        return self._busy.is_set()

    def _snapshot(self, scoped, why=""):
        return dict(
            available=not why,
            why=why,
            id=self.ident if scoped else "",
            state=self.state,
            stage=self.stage,
            answer=self.answer if scoped else "",
            error=self.error or why,
        )

    def handle(self, method, body):
        if type(body) is not dict or method not in ("status", "ask", "close", "cancel"):
            raise ValueError("Invalid shared chat action.")
        scoped = "id" in body
        fields = {"id"} if scoped else set()
        if method == "ask":
            fields.add("messages")
            if not scoped:
                fields.add("confirmed")
        if set(body) != fields or (method in ("cancel", "close") and not scoped):
            raise ValueError("Confirm the shared chat action first.")
        if method == "ask" and not scoped and body["confirmed"] is not True:
            raise ValueError("Confirm the temporary handoff before sharing.")
        text = _messages(body["messages"]) if method == "ask" else None
        why = ""
        if method in ("status", "ask"):
            try:
                binding = _binding(self.app)
            except _Unavailable as exc:
                if method == "ask":
                    raise ValueError(str(exc)) from None
                why = str(exc)
        if method == "ask" and not scoped:
            self.app.learning.yield_to_chat()
        with self.app.lock:
            if scoped and (
                not self.ident or type(body["id"]) is not str or self.ident != body["id"]
            ):
                raise ValueError("Shared session ended or changed. Start a new chat.")
            if method == "status":
                result = self._snapshot(scoped, why)
                if not why and getattr(binding, "reasoning_control", False) is True:
                    result["reasoning_control"] = True
                return result
            if method in ("close", "cancel"):
                if self.busy():
                    self._stop()
                return self._snapshot(True)
            if scoped:
                if self.state != "ready" or self.closed or binding != self.binding:
                    raise ValueError("This shared session is not ready. Start a new chat.")
                self.pending = text
                self.ident = secrets.token_hex(16)
                self.stage = "Writing a reply…"
                self.state = "running"
                self.answer = ""
            else:
                self._start(binding, text)
            return self._snapshot(True)

    def _start(self, binding, text):
        app = self.app
        team_chat = getattr(app, "team_chat", None)
        with app.team.lock:
            gate = app.team.remote_access()
            if (
                self.closed
                or app.team.closed
                or app.active
                or app.loading
                or app.team.running
                or agent_inventory.power_busy(app.team)
                or self.busy()
                or (team_chat and team_chat.busy())
            ):
                raise ValueError("Finish the current chat, model load or task first.")
            with app.approvals.lock:
                if app.approvals.pending:
                    raise ValueError("Finish the pending approval first.")
            self.binding = binding
            self.ident = secrets.token_hex(16)
            self.pending = text
            self.error = self.answer = ""
            self.state = "starting"
            self.stage = _STAGES["startup"]
            app.active = "shared-chat"
            self.stop.clear()
            self._busy.set()
            self.thread = threading.Thread(
                target=self._session, args=(gate,), name="jarvis-shared", daemon=True
            )
            try:
                self.thread.start()
            except RuntimeError:
                self._clear("Could not start shared chat.")
                raise ValueError(self.error) from None

    def _stop(self):
        self.stop.set()
        self.state = "closing"
        self.stage = "Releasing shared chat and restoring the paired PC…"
        self.answer = ""
        self.pending = None

    def _clear(self, error):
        self.error = error
        self.stage = self.answer = ""
        self.pending = self.thread = None
        self.state = "error" if error else "idle"
        if self.app.active == "shared-chat":
            self.app.active = None
        self._busy.clear()

    def shutdown(self):
        with self.app.lock:
            self.closed = True
            thread = self.thread
            if thread:
                self._stop()
        if thread:
            # Role restore needs Compute still active: the worker re-attaches its
            # session while Compute is live, so wait for the shared cleanup to
            # finish rather than abandoning it after a fixed timeout (the worker
            # enforces its own deadlines). Never join the current thread.
            if thread is not threading.current_thread():
                thread.join()

    def _check(self, gate):
        if self.stop.is_set():
            raise _Stopped
        if gate.is_set() or _binding(self.app) != self.binding:
            raise _Unavailable(_CHANGED)

    def _session(self, gate):
        error = ""
        try:
            self._check(gate)
            with _reserve(self.app, self.binding) as release:
                self._check(gate)
                with _process(self.binding.folder) as proc:
                    try:
                        self._communicate(proc, gate, release)
                    finally:
                        with self.app.lock:
                            self._stop()
        except _Stopped:
            pass
        except _Unavailable as exc:
            error = str(exc)
        except Exception:
            # SSH, runtime and registry failures can contain sensitive details.
            error = "Unable to complete shared chat. Check both PCs and retry."
        finally:
            with self.app.lock:
                self._clear(error)

    def _communicate(self, proc, gate, release):
        stage = "startup"
        checking = 0
        deadline = time.monotonic() + 150
        buffered = bytearray()
        launched = ready = sent = False
        # Separate polls avoid waking the reader continuously on writable stdin.
        # Unlike select(), poll accepts pipe descriptors above 1023.
        readable = select.poll()
        readable.register(proc.stdout, select.POLLIN)
        writable = select.poll()
        writable.register(proc.stdin, select.POLLOUT)
        while True:
            now = time.monotonic()
            if self.stop.is_set():
                raise _Stopped
            if gate.is_set():
                raise _Unavailable(_CHANGED)
            if now >= checking:
                self._check(gate)
                checking = now + 3
            if now >= deadline:
                if ready and not sent:
                    raise _Unavailable(
                        "Shared chat closed after 15 idle minutes. Send again to restart."
                    )
                raise _Unavailable(_ERRORS[stage])
            if ready and not sent:
                with self.app.lock:
                    pending, self.pending = self.pending, None
                if pending is not None:
                    self._check(gate)
                    view = memoryview(pending)
                    while view:
                        if self.stop.is_set() or gate.is_set() or time.monotonic() >= deadline:
                            raise _Unavailable("Could not finish sending the message.")
                        if writable.poll(300):
                            view = view[os.write(proc.stdin.fileno(), view[:4096]) :]
                    with self.app.lock:
                        if not self.stop.is_set():
                            self.state = "running"
                            self.stage = "Writing a reply…"
                    sent = True
                    deadline = time.monotonic() + 600
            if not readable.poll(300):
                continue
            chunk = os.read(proc.stdout.fileno(), 32768)
            if not chunk or len(buffered) + len(chunk) > 196608:
                raise _Unavailable(_ERRORS[stage])
            buffered.extend(chunk)
            while b"\n" in buffered:
                raw, _, buffered = buffered.partition(b"\n")
                record = json.loads(raw)
                self._check(gate)
                event = record["stage"]
                if event == "connected" and not launched:
                    stage = event
                    with self.app.lock:
                        self.stage = _STAGES[stage]
                    release()
                    self._check(gate)
                    proc.stdin.write(b'"continue"\n')
                    launched = True
                    deadline = time.monotonic() + 1200
                elif event == "settling" and launched and not ready:
                    reason = record.get("reason")
                    if reason not in _ERRORS:
                        raise _Unavailable(_ERRORS["preflight"])
                    with self.app.lock:
                        self.stage = "Checking again… " + _ERRORS[reason]
                elif event in _STAGES and not ready and event != "connected":
                    stage = event
                    with self.app.lock:
                        self.stage = _STAGES[stage]
                elif event == "ready" and launched and not ready:
                    ready = True
                    stage = event
                    deadline = time.monotonic() + 600
                elif event == "answer" and sent:
                    answer = record.get("answer")
                    if type(answer) is not str or not answer.strip():
                        raise _Unavailable(_ERRORS["incomplete"])
                    with self.app.lock:
                        if self.stop.is_set() or gate.is_set():
                            raise _Stopped
                        self.answer = answer
                        self.state = "ready"
                        self.stage = "Ready for a follow-up."
                    sent = False
                    deadline = time.monotonic() + _IDLE
                else:
                    raise _Unavailable(_ERRORS.get(event, _ERRORS[stage]))


def route(handler, method, path):
    if not path.startswith("/api/shared-chat/"):
        return False
    if handler.agent_client or method != "POST" or "?" in handler.path:
        raise PermissionError("Use shared chat from the local JARVIS window.")
    action = path.removeprefix("/api/shared-chat/")
    body = handler._body(maximum=150000 if action == "ask" else 1024)
    handler._json(
        handler.server.app.shared_chat.handle(action, body), 202 if action == "ask" else 200
    )
    return True
