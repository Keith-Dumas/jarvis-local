"""Explicit user bookmarks for Agents, separate from chat, tools and learning."""

import fcntl
import json
import os
import re
import secrets
import stat
import time
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone

from . import openai_lead, voice

FILE = "saved-agent-tasks.json"
MAX_TASKS = 100
MAX_BYTES = 4 * 1024 * 1024
_LIMITS = {"title": 100, "prompt": 12000, "answer": 32768}
_ID = re.compile(r"[a-f0-9]{32}")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_POSSIBLE_SECRET = re.compile(
    r"""\b(?:password|passcode|passphrase|api[_ -]?key|(?:access[_ -]?)?token|"""
    r"""client[_ -]?secret|secret)["']?\s*(?:[:=]|is\b)\s*["']?[^\s"'<>]+"""
    r"""|\bauthorization["']?\s*[:=]\s*["']?(?:basic|bearer)\s+\S+""",
    re.I,
)
_UNSAFE = "Saved tasks are unavailable. Check the local file and private permissions."
_FULL = "Saved tasks are full. Delete an older task to make room."


def _validate(fields):
    for name, limit in _LIMITS.items():
        text = fields[name]
        if type(text) is not str or len(text) > limit or _CONTROLS.search(text):
            raise ValueError(f"Use plain text up to {limit:,} characters for the {name}.")
        if name != "answer" and not text.strip():
            raise ValueError(f"Enter a {name}.")
    if not fields["title"].isprintable():
        raise ValueError("Use one line of plain text for the title.")


def _check_secrets(app, fields):
    # Do not store service credentials even if pasted into an otherwise valid title or prompt.
    phone = getattr(app, "_iphone_agent", None)
    session = phone.current() if phone else None
    phone_key = session.connection.get("key") if session else None
    voice.reject_phone_secret(*fields.values())
    voice_key = voice.read_key(app.agent.settings.home)
    for text in fields.values():
        if _POSSIBLE_SECRET.search(text.replace('\\"', '"')) or any(
            key and key in text for key in (app.token, app.agent_token, phone_key, voice_key)
        ):
            raise ValueError("Remove possible credentials before saving.")
        openai_lead.reject_credentials(text)
        app.team.openai.reject_key(text)


@contextmanager
def _locked(settings, *, write):
    # A stable directory lock also serializes writers across local app processes.
    home = settings.home
    if not home.is_absolute() or any(
        home.is_relative_to(root) for root in (settings.inbox, settings.workspace)
    ):
        raise ValueError(_UNSAFE)
    try:
        with ExitStack() as stack:
            parent = folder = None
            for part in home.parts:
                if part == "..":
                    raise ValueError(_UNSAFE)
                parent = folder
                folder = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=folder)
                stack.callback(os.close, folder)
            info = os.fstat(folder)
            if info.st_uid != os.getuid() or info.st_mode & 0o002:
                raise ValueError(_UNSAFE)
            if info.st_mode & 0o020:
                # Some older installations inherited umask 002 under a private
                # data directory. Require that direct parent to exclude all
                # other users, and never change existing directory permissions.
                outer = os.fstat(parent) if parent is not None else None
                if not outer or outer.st_uid != os.getuid() or outer.st_mode & 0o077:
                    raise ValueError(_UNSAFE)
            mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(folder, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ValueError("Saved tasks are busy. Try again in a moment.") from None
                    time.sleep(0.01)
            yield folder
    except OSError:
        raise ValueError(_UNSAFE) from None


def _encode(items):
    return json.dumps(
        {"version": 1, "items": items}, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


def _stamp(info):
    if not (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and 0 < info.st_size <= MAX_BYTES
    ):
        raise ValueError(_UNSAFE)
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def _read(folder):
    try:
        stamp = _stamp(os.stat(FILE, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        return [], None
    fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        if stamp != _stamp(os.fstat(fd)):
            raise ValueError(_UNSAFE)
        raw = stream.read(MAX_BYTES + 1)
        if len(raw) != stamp[-1] or stamp != _stamp(os.fstat(fd)):
            raise ValueError(_UNSAFE)
    try:
        rows = json.loads(raw)["items"]
        if type(rows) is not list or len(rows) > MAX_TASKS or _encode(rows) != raw:
            raise ValueError
        ids = set()
        for row in rows:
            if type(row) is not dict or set(row) != {*_LIMITS, "id", "saved"}:
                raise ValueError
            if not _ID.fullmatch(row["id"]) or row["id"] in ids:
                raise ValueError
            ids.add(row["id"])
            saved = datetime.fromisoformat(row["saved"])
            if saved.tzinfo != timezone.utc or saved.isoformat() != row["saved"]:
                raise ValueError
            _validate(row)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise ValueError(_UNSAFE) from None
    return rows, stamp


def _commit(folder, rows, previous):
    raw = _encode(rows)
    if len(raw) > MAX_BYTES:
        raise ValueError(_FULL)
    temp = ".saved-tasks-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(fd, 0o600)
            os.fsync(fd)
            written = _stamp(os.fstat(fd))
        if _stamp(os.stat(temp, dir_fd=folder, follow_symlinks=False)) != written:
            raise ValueError(_UNSAFE)
        if previous is None:
            os.link(temp, FILE, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            os.unlink(temp, dir_fd=folder)
        else:
            if previous != _stamp(os.stat(FILE, dir_fd=folder, follow_symlinks=False)):
                raise ValueError(_UNSAFE)
            os.replace(temp, FILE, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=folder)


def save(app, fields):
    if set(fields) != set(_LIMITS):
        raise ValueError("Use only a title, task and optional answer.")
    _validate(fields)
    _check_secrets(app, fields)
    with _locked(app.agent.settings, write=True) as folder:
        items, stamp = _read(folder)
        if len(items) >= MAX_TASKS:
            raise ValueError(_FULL)
        key = secrets.token_hex(16)
        if any(row["id"] == key for row in items):
            raise ValueError("Please save the task again.")
        saved = datetime.now(timezone.utc).isoformat()
        items.insert(0, dict(fields, id=key, saved=saved))
        _commit(folder, items, stamp)
    return {"id": key}


def remove(settings, key, confirmed):
    if confirmed is not True or type(key) is not str or not _ID.fullmatch(key):
        raise ValueError("Select a saved task and confirm deletion.")
    with _locked(settings, write=True) as folder:
        items, stamp = _read(folder)
        remaining = [row for row in items if row["id"] != key]
        if len(remaining) == len(items):
            raise ValueError("Task already removed. Reopen Saved tasks.")
        _commit(folder, remaining, stamp)
    return {"deleted": True}


def listing(settings):
    with _locked(settings, write=False) as folder:
        items, _ = _read(folder)
    return {"items": items, "limit": MAX_TASKS}


def route(handler, method, path):
    if path not in {"/api/task-notebook", "/api/task-notebook/delete"}:
        return False
    if handler.agent_client or "?" in handler.path:
        raise PermissionError("Open Saved tasks in the local app.")
    app = handler.server.app
    if path == "/api/task-notebook" and method == "GET":
        handler._json(listing(app.agent.settings))
    elif path == "/api/task-notebook" and method == "POST":
        data = handler._body(maximum=560000)
        handler._keys(data, set(_LIMITS), {"title", "prompt"})
        handler._json(save(app, {"answer": "", **data}), 201)
    elif path == "/api/task-notebook/delete" and method == "POST":
        data = handler._body(maximum=256)
        handler._keys(data, {"id", "confirm"}, {"id", "confirm"})
        handler._json(remove(app.agent.settings, data["id"], data["confirm"]))
    else:
        handler._json({"error": "Not found"}, 404)
    return True
