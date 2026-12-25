"""One hour of explicit, USB or pinned HTTPS text delegation to one foreground iPhone model."""

import hmac
import secrets
import threading
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlsplit

from . import phone, phone_tls
from .runtime import iphone_usb_snapshot

_LIFETIME = 3600
_REFRESH = 15
_JOIN = "Choose Connect iPhone on Home, then authorize the phone for one hour."


class _Guard:
    def __init__(self, session, cancel=None):
        self.session = session
        self.stop = session.stop
        self.cancel = cancel

    def cancelled(self):
        return (
            self.stop.is_set()
            or self.session.expired()
            or (self.cancel is not None and self.cancel.is_set())
        )

    def check(self):
        if self.cancelled():
            raise ValueError("iPhone request cancelled or authorization expired.")

    def pin(self, device, serial):
        # usbmuxd can recycle a numeric connection ID after restarting.
        # Retain only an ephemeral digest. No hardware ID enters an API or log.
        self.check()
        digest = hmac.digest(self.session.salt, f"{device}/{serial}".encode(), "sha256")
        if self.session.pin is None:
            self.session.pin = digest
        elif not hmac.compare_digest(self.session.pin, digest):
            raise ValueError(
                "The USB connection changed. Reconnect and authorize the iPhone again."
            )


class _Session:
    def __init__(self, connection, model):
        self.connection = connection
        self.model = model
        self.salt = secrets.token_bytes(32)
        self.pin = None
        self.stop = threading.Event()
        self.until = monotonic() + _LIFETIME
        self.deadline = datetime.now(timezone.utc) + timedelta(seconds=_LIFETIME)
        self.checked = 0
        self.error = ""
        self.probe_done = threading.Event()
        self.probe_done.set()
        self.timer = None

    def expired(self):
        return monotonic() >= self.until or datetime.now(timezone.utc) >= self.deadline

    def check(self, app, guard):
        models = phone.run(self.connection, False, app, guard=guard)["models"]
        guard.check()
        if self.model not in models or (self.connection["transport"] == "usb" and self.pin is None):
            raise ValueError("Reconnect and authorize the model currently loaded on the iPhone.")


class _State:
    def __init__(self):
        self.lock = threading.RLock()
        self.session = None

    def remove(self, session):
        with self.lock:
            if session is not None and self.session is session:
                session.stop.set()
                session.connection["key"] = ""
                if session.timer:
                    session.timer.cancel()
                self.session = None

    def current(self):
        with self.lock:
            if self.session and self.session.expired():
                self.remove(self.session)
            return self.session


def _state(app):
    return vars(app).setdefault("_iphone_agent", _State())


def authorize(app, body):
    team = getattr(app, "team", None)
    access = team.remote_access() if team else None
    connection = dict(body)
    model = connection.pop("model", None)
    phone._validate(connection, False, app)
    if (
        (connection["transport"] != "usb" and "tls_pin" not in connection)
        or not isinstance(model, str)
        or not 1 <= len(model) <= 240
    ):
        raise ValueError(_JOIN)
    state = _state(app)
    session = _Session(connection, model)
    guard = _Guard(session)
    with state.lock:
        if team:
            team.remote_access(access)
        if app.phone_lock.locked():
            raise ValueError("Another iPhone request is running.")
        state.remove(state.session)
        # A disconnect from another tab can revoke a pending registration.
        state.session = session
    try:
        session.check(app, guard)
        with state.lock:
            if team:
                team.remote_access(access)
            guard.check()
            session.checked = monotonic()
            session.timer = threading.Timer(
                max(0, session.until - monotonic()), state.remove, (session,)
            )
            session.timer.daemon = True
            session.timer.start()
    except Exception:
        state.remove(session)
        raise
    return describe(app)


def forget(app):
    state = _state(app)
    with state.lock:
        state.remove(state.session)
    return describe(app)


def _probe(app, state, session, guard):
    # A health probe checks only the authenticated model list. Do not make
    # the desktop wait on a phone which iOS may have put to sleep.
    error = ""
    try:
        session.check(app, guard)
    except PermissionError:
        # A temporary pause is independent of the pairing and its normal expiry.
        error = None
        return
    except ValueError as exc:
        error = str(exc)
        if isinstance(exc, phone_tls.PairingError):
            state.remove(session)
    finally:
        with state.lock:
            if error is not None and not guard.cancelled():
                session.error = error
                session.checked = monotonic()
            session.probe_done.set()


def describe(app):
    state = _state(app)
    info = dict(
        id="iphone",
        label="iPhone",
        kind="phone",
        capabilities=["review", "summarize", "text"],
        enabled=False,
        online=False,
        busy=False,
        model="",
        expires_at=None,
        reason=_JOIN,
    )
    with state.lock:
        s = state.current()
        if s is None or s.timer is None:
            return info
        info["label"] = "iPhone · HTTPS" if s.connection["transport"] == "wifi" else "iPhone · USB"
        team = getattr(app, "team", None)
        if team and team.remote_paused:
            return dict(
                info,
                model=s.model,
                expires_at=s.deadline.isoformat(),
                reason="Remote AI tasks paused. Resume access in Security.",
            )
        # The health check uses the same connection lock as inference. An
        # immediate Run after Refresh must be able to wait for that probe in
        # ask(). A real scratchpad or agent request is still exclusive.
        busy = app.phone_lock.locked() and s.probe_done.is_set()
        enabled = not s.stop.is_set()
        if enabled and s.probe_done.is_set() and not busy and monotonic() - s.checked >= _REFRESH:
            s.probe_done.clear()
            threading.Thread(target=_probe, args=(app, state, s, _Guard(s)), daemon=True).start()
        reason = s.error if enabled else "Paused until resumed or authorization expires."
        if enabled and not reason and monotonic() - s.checked >= _REFRESH * 2:
            reason = "Checking the iPhone connection."
        return dict(
            info,
            enabled=enabled,
            online=enabled and not reason,
            busy=busy,
            model=s.model,
            expires_at=s.deadline.isoformat(),
            reason=reason,
        )


def configure(app, enabled):
    if type(enabled) is not bool:
        raise ValueError("Choose whether to enable the iPhone.")
    state = _state(app)
    with state.lock:
        s = state.current()
        if s is None or s.timer is None:
            if enabled:
                raise ValueError(_JOIN)
            state.remove(s)
        elif not enabled:
            s.stop.set()
        elif s.stop.is_set():
            # Old requests hold the old Event, so resuming cannot revive them.
            s.stop = threading.Event()
            s.checked = monotonic() - _REFRESH * 2
            s.error = ""
    return describe(app)


def ask(app, prompt, cancel, *, expected_expiry=None):
    state = _state(app)
    with state.lock:
        s = state.current()
        if s is None or s.timer is None or s.stop.is_set():
            raise ValueError(_JOIN)
        if expected_expiry is not None and s.deadline.isoformat() != expected_expiry:
            raise ValueError(_JOIN)
        guard = _Guard(s, cancel)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12000:
            raise ValueError("Use 1 to 12,000 characters for an iPhone task.")
        if any(
            key and key in prompt
            for key in (
                s.connection["key"],
                app.token,
                getattr(app, "agent_token", None),
            )
        ):
            raise ValueError("Remove connection keys before sending this task.")
    while not s.probe_done.wait(0.1):
        guard.check()
    guard.check()
    try:
        result = phone.run(
            {**s.connection, "text": prompt, "task": "ask", "model": s.model},
            True,
            app,
            guard=guard,
        )
        guard.check()
    except phone_tls.PairingError:
        state.remove(s)
        raise
    except ValueError as exc:
        guard.check()
        with state.lock:
            if not app.phone_lock.locked():
                s.error = str(exc)
                s.checked = monotonic()
        raise
    with state.lock:
        s.error = ""
        s.checked = monotonic()
    if result["truncated"]:
        raise ValueError("The iPhone hit its output limit. Send a shorter task.")
    # OpenAI-compatible usage counts omit decode time. Do not present
    # transfers and prompt evaluation as generation speed.
    return {"answer": result["answer"], "tokens_per_second": None}


def route(handler, method):
    app = handler.server.app
    if urlsplit(handler.path).query:
        raise ValueError("Send iPhone settings only in a POST body.")
    if method == "GET":
        result = describe(app)
    elif method == "POST":
        body = handler._body(maximum=4096)
        if body == {"action": "forget"}:
            result = forget(app)
        elif body.pop("action", None) == "authorize":
            result = authorize(app, body)
        else:
            raise ValueError("Choose authorize or forget.")
    else:
        raise ValueError("Use GET or POST.")
    handler._json(dict(result, usb=iphone_usb_snapshot()))
    return True
