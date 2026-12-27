"""Private push-to-talk turns. The shortcut can ask, never act as the owner UI."""

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ASK = "/api/voice/ask"
WAIT = 15
SESSION = 24 * 60 * 60  # Keep short follow-ups working throughout the day.
PAGE = 720
KEY = re.compile(r"[A-Za-z0-9_-]{43}")
BUSY = "Still working. Ask Jarvis for status in a moment."
REVIEW = "This needs your approval. Open Voice in your private JARVIS to review it."


def _private(folder):
    info = folder.lstat()
    if (
        folder.resolve(strict=True) != folder
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Voice needs a private JARVIS folder.")


def _read(path, limit):
    _private(path.parent)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            or not 0 < info.st_size <= limit
        ):
            raise ValueError("Check the private voice configuration.")
        raw = f.read(limit + 1)
        if len(raw) != info.st_size or os.fstat(f.fileno()).st_ctime_ns != info.st_ctime_ns:
            raise ValueError("Voice configuration changed.")
        return raw.decode("ascii")


def phone_url():
    """Display only a validated Tailscale address. Never use a browser-supplied host."""
    network = ipaddress.ip_network("100.64.0.0/10")
    try:
        pairs = json.loads(
            _read(Path.home() / ".config/jarvis-phone/config.json", 2048), object_pairs_hook=tuple
        )
        data = dict(pairs)
        if (
            type(pairs) is tuple
            and len(pairs) == 4
            and set(data) == {"address", "peer", "port", "stable_id"}
            and all(
                type(data[k]) is str and ipaddress.IPv4Address(data[k]) in network
                for k in ("address", "peer")
            )
            and data["peer"] != data["address"]
            and type(data["port"]) is int
            and data["port"] == 8787
            and re.fullmatch(r"[\w.-]{3,128}", data["stable_id"], re.ASCII)
        ):
            return f"http://{data['address']}:8787{ASK}"
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return ""


def reject_phone_secret(*values):
    """Avoid saving or forwarding exact paired-phone credentials pasted by mistake."""
    candidates = [v for v in values if isinstance(v, str) and re.search(r"[A-Za-z0-9_~-]{24}", v)]
    if not candidates:
        return
    for name in ("key", "call-password"):
        try:
            secret = _read(Path.home() / ".config/jarvis-phone" / name, 256).strip()
        except FileNotFoundError:
            continue
        except (ValueError, OSError):
            raise ValueError("Cannot verify the private phone setup.") from None
        if secret and any(secret in value for value in candidates):
            raise ValueError("Remove your phone key or call password from the message.")


def read_key(home):
    if not isinstance(home, Path):
        return ""
    try:
        value = _read(home / "voice-key", 256).removesuffix("\n")
        if KEY.fullmatch(value):
            return value
    except (OSError, ValueError):
        pass
    return ""


@contextmanager
def _exclusive(home):
    # Serialize with the private phone gateway's "Replace key" control.
    _private(home)
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _spoken(answer):
    # Do not dictate source code, long URLs, or raw markup into the listener's ear.
    text = re.sub(r"```.*?(?:```|$)", " Code is in your chat. ", answer, flags=re.S)
    text = re.sub(r"https?://\S+", "link in chat", text)
    text = re.sub(r"<[^<>\n]{1,512}>", "", text)
    return " ".join(re.sub(r"[`*#]", "", text).split()) or "The answer is in your private chat."


class Turn:
    """A single sink in place of a browser stream. A lost HTTP reply cannot stop a job."""

    def __init__(self, question, key, *, previous=None, spoken=True):
        self.spoken = spoken
        self.request_id = None
        # The mobile view never lists unrelated personal chats or tool events.
        # Bound old previews even for models with a very large reply budget.
        self.history = []
        if previous is not None:
            self.history = previous.history[-14:]
            if previous.state == "done":
                self.history.append({"role": "user", "content": previous.question})
                answer = previous.answer
                if len(answer) > 4096:
                    answer = answer[:4096] + "… (full answer in Personal Chat)"
                self.history.append({"role": "assistant", "content": answer})
        self.question = question
        self.credential = hashlib.sha256(key.encode()).digest()
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.state = "working"
        self.answer = self.speech = ""
        self.offset = 0
        self.approval = None
        self.updated = time.monotonic()
        self.job = None

    def emit(self, event):
        kind = event["type"]
        if kind not in ("approval", "approval_closed", "done", "error"):
            return
        with self.lock:
            self.updated = time.monotonic()
            self.approval = None
            if self.job.cancel.is_set():
                self.state = "cancelled"
            elif kind == "approval":
                self.approval = dict(event)
                self.state = "approval"
            elif kind == "approval_closed":
                self.state = "working"
                self.ready.clear()
                return
            elif kind == "done":
                self.state = "done"
                self.answer = event["answer"]
                self.speech = _spoken(self.answer)
            else:
                self.state = "error"
            self.ready.set()

    def stop(self):
        with self.lock:
            self.job.request_cancel()
            if self.job.cancel.is_set():
                self.state = "cancelled"
                self.approval = None
                self.ready.set()

    def speak(self, more=False):
        with self.lock:
            if self.state == "approval":
                return REVIEW
            if self.state == "working":
                return BUSY
            if self.state == "cancelled":
                return "Voice request cancelled."
            if self.state == "error":
                return "I couldn't finish that request. Check your private JARVIS chat."
            start = self.offset if more else 0
            if start >= len(self.speech):
                return "That's the end of the answer."
            end = start + PAGE
            if end >= len(self.speech):
                self.offset = len(self.speech)
                return self.speech[start:]
            split = self.speech.rfind(" ", start + PAGE // 2, end)
            self.offset = split + 1 if split > start else end
            return self.speech[start : self.offset].strip() + " Say read more to continue."


class VoiceSession:
    def __init__(self, app):
        self.app = app
        self.home = app.agent.settings.home
        self.lock = threading.Lock()
        self.turn = None

    def authenticate(self, value):
        if (
            not isinstance(value, str)
            or not KEY.fullmatch(value)
            or not secrets.compare_digest(read_key(self.home), value)
        ):
            raise PermissionError("Voice access requires a valid shortcut key.")

    def _forget(self):
        if self.turn:
            self.turn.stop()
            self.turn = None

    def deleted(self, conversation_id):
        with self.lock:
            if self.turn and self.turn.job.conversation_id == conversation_id:
                self._forget()

    def change(self, action):
        if action not in ("enable", "rotate", "disable"):
            raise ValueError("Choose enable, rotate or disable.")
        dest = self.home / "voice-key"
        try:
            with self.lock, _exclusive(self.home):
                if action == "disable":
                    dest.unlink(missing_ok=True)
                    self._forget()
                    return ""
                if not phone_url():
                    raise ValueError("Set up the private JARVIS phone gateway first.")
                if action == "enable" and os.path.lexists(dest):
                    raise ValueError("Voice already has a key. Choose Replace to change it.")
                if action == "rotate" and not read_key(self.home):
                    raise ValueError("Enable voice first.")
                key = secrets.token_urlsafe(32)
                with tempfile.NamedTemporaryFile(
                    dir=self.home, prefix=".voice-", delete=False
                ) as f:
                    tmp = Path(f.name)
                    try:
                        f.write((key + "\n").encode("ascii"))
                        f.flush()
                        os.fsync(f.fileno())
                        os.replace(tmp, dest)
                    finally:
                        tmp.unlink(missing_ok=True)
                self._forget()
                return key
        except OSError:
            raise ValueError(
                "Could not change the voice key. Check the private folder and retry."
            ) from None

    def _current(self, key):
        turn = self.turn
        if turn:
            with turn.lock:
                ended = turn.job.done.is_set()
                stale = (
                    turn.job.discarded.is_set()
                    or not secrets.compare_digest(
                        turn.credential, hashlib.sha256(key.encode()).digest()
                    )
                    or (ended and time.monotonic() - turn.updated >= SESSION)
                )
            if not stale and ended:
                try:
                    self.app.agent.database.conversation(turn.job.conversation_id)
                except ValueError:
                    stale = True
            if stale:
                self._forget()
        return self.turn

    def snapshot(self):
        url = phone_url()
        with self.lock:
            key = read_key(self.home)
            state = dict(
                available=bool(url),
                url=url,
                enabled=bool(key),
                keep_ready=self.app.warm.keep_ready,
                state="idle",
                id="",
                question="",
                answer="",
                approval=None,
                conversation_id=None,
                history=[],
            )
            turn = self._current(key)
            if turn:
                with turn.lock:
                    state.update(
                        id=turn.job.id,
                        state=turn.state,
                        conversation_id=turn.job.conversation_id,
                        question=turn.question,
                        history=turn.history,
                        answer=turn.answer,
                        approval=turn.approval,
                    )
            return state

    def cancel(self, job_id):
        with self.lock:
            turn = self._current(read_key(self.home))
            if not turn or job_id != turn.job.id or turn.job.done.is_set():
                raise ValueError("Voice request changed or already finished.")
            turn.stop()

    def ask(self, key, text, request_id=None):
        if request_id is not None and (
            not isinstance(request_id, str) or not KEY.fullmatch(request_id)
        ):
            raise ValueError("Invalid voice request ID.")
        return self._send(text, key=key, owner=False, request_id=request_id)

    def message(self, text):
        """Authenticated owner UI. Use the same thread without requiring Siri setup."""
        return self._send(text, key=None, owner=True)

    def _send(self, text, *, key, owner, request_id=None):
        if (
            not isinstance(text, str)
            or not 1 <= len(text.strip()) <= 2000
            or any(not c.isprintable() and c not in "\r\n\t" for c in text)
        ):
            raise ValueError("Enter one question of up to 2,000 characters.")
        question = text.strip()
        command = " ".join(question.casefold().split()).rstrip(" .!?,")
        with self.lock:
            if owner:
                key = read_key(self.home)
            else:
                self.authenticate(key)
            turn = self._current(key)
            if request_id is not None and command in (
                "status",
                "check progress",
                "read more",
                "repeat answer",
                "cancel request",
                "cancel voice request",
            ):
                if not turn or turn.request_id != request_id:
                    return "The voice request has changed."
            if command in ("connection test", "test connection"):
                return "Connected. Your question reached JARVIS on your computer."
            if command in ("voice help", "help with voice"):
                return (
                    "Ask a question or give me a task. Say ask Codex to request a review. "
                    "Say search the web for, then your query, "
                    "to use the web. Say status, read more, cancel request, or new chat. "
                    "Review protected actions in the private Voice window."
                )
            if command == "model status":
                state = self.app.model_state()
                if state["loading"]:
                    return "The laptop is loading a model."
                if state["active"]:
                    return "A chat is running on your laptop."
                if state["agent_running"]:
                    return "An agent task is in progress."
                if state["idle"]:
                    return "The laptop model is loaded and idle."
                if state["installed"]:
                    return "The laptop model is unloaded. I'll load it when needed."
                return "No laptop chat is running."
            if command in ("status", "check progress", "read more", "repeat answer"):
                return turn.speak(command == "read more") if turn else "No recent voice request."
            if command in ("cancel request", "cancel voice request"):
                if not turn or turn.job.done.is_set():
                    return "No voice request is running."
                turn.stop()
                return "Cancelling the voice request."
            if command in ("new chat", "start a new chat"):
                if turn and not turn.job.done.is_set():
                    return "Wait for the current request or say cancel request."
                self._forget()
                return "Ready. Your next question will start a new chat."
            if turn and not turn.job.done.is_set():
                if owner:
                    raise ValueError("Wait for this request or cancel it before sending another.")
                if request_id is not None and turn.request_id != request_id:
                    return "JARVIS is busy with another task. Try again shortly."
                return turn.speak()
            if (
                turn
                and turn.state == "done"
                and turn.question == question
                and time.monotonic() - turn.updated < 20
            ):
                return turn.speak()
            query = re.match(r"(?is)^search the web for\s+(.+)", question)
            fresh = Turn(question, key, previous=turn, spoken=not owner)
            fresh.request_id = request_id
            try:
                self.app.start(
                    question,
                    turn.job.conversation_id if turn else None,
                    web_query=query[1] if query else None,
                    voice_turn=fresh,
                )
            except (ValueError, PermissionError):
                if owner:
                    raise
                if self.app.active or self.app.team.running:
                    return "JARVIS is busy with another task. Try again shortly."
                return "I couldn't start that request. Check your private JARVIS chat."
            self.turn = fresh
            if owner:
                return ""
        # No application or credential lock while the model works.
        fresh.ready.wait(WAIT)
        with self.lock:
            self.authenticate(key)
            if self._current(key) is not fresh:
                return "The voice request has changed."
            return fresh.speak()


def guard(handler):
    headers = handler.headers
    values = headers.get_all("X-Jarvis-Voice", [])
    if (
        handler.command != "POST"
        or handler.path != ASK
        or handler.raw_requestline.split()[1] != ASK.encode("ascii")
        or len(values) != 1
        or any(
            h in headers
            for h in ("Authorization", "Cookie", "Cookie2", "Origin", "Content-Encoding")
        )
        or any(k.lower().startswith("sec-fetch-") for k in headers)
    ):
        raise PermissionError("Invalid shortcut request.")
    handler.server.app.voice.authenticate(values[0])


def route(handler, method, path):
    voice = handler.server.app.voice
    if path == ASK:
        body = handler._body(maximum=8192)
        handler._keys(body, {"text", "request_id"}, {"text"})
        if "request_id" in body and body["request_id"] is None:
            raise ValueError("Invalid voice request ID.")
        answer = voice.ask(handler.headers["X-Jarvis-Voice"], body["text"], body.get("request_id"))
        raw = answer.encode("utf-8")
        handler._headers(content_type="text/plain; charset=utf-8", length=len(raw))
        handler.wfile.write(raw)
    elif path == "/api/voice" and method == "GET":
        handler._json(voice.snapshot())
    elif path == "/api/voice/ready" and method == "POST":
        body = handler._body(maximum=128)
        handler._keys(body, {"enabled"}, {"enabled"})
        handler.server.app.set_keep_ready(body["enabled"])
        handler._json({"ok": True})
    elif path == "/api/voice/message" and method == "POST":
        body = handler._body(maximum=16384)
        handler._keys(body, {"text"}, {"text"})
        handler._json({"reply": voice.message(body["text"])})
    elif path == "/api/voice/key" and method == "POST":
        body = handler._body(maximum=128)
        handler._keys(body, {"action"}, {"action"})
        handler._json({"key": voice.change(body["action"])})
    elif path == "/api/voice/cancel" and method == "POST":
        body = handler._body(maximum=128)
        handler._keys(body, {"id"}, {"id"})
        voice.cancel(body["id"])
        handler._json({"ok": True})
    else:
        return False
    return True
