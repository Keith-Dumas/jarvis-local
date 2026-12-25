"""Private, offline community issue reports, independent of library and search."""

import fcntl
import hashlib
import heapq
import json
import os
import re
import secrets
import stat
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .bounty_privacy import redact

_LIMITS = {
    "title": 140,
    "program": 120,
    "scope": 2000,
    "contact": 200,
    "observed": 4000,
    "impact": 2000,
    "evidence": 4000,
    "mitigation": 2000,
}
_FIELDS = set(_LIMITS) | {"id", "revision", "valid_until", "status"}
_SUMMARY = ("id", "title", "program", "status", "updated", "revision")
_ID = re.compile("[a-f0-9]{32}")
_REVISION = re.compile("[a-f0-9]{64}")
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_MAX_BYTES = 65536
_UNSAFE = "Check ownership and private permissions on the report folder and files."
_CHANGED = "This report has changed. Reopen it before saving."


def _validate(data, *, preview=False):
    if set(data) != _FIELDS or any(type(v) is not str for v in data.values()):
        raise ValueError("Use the complete report form with plain text fields.")
    if (data["id"] or data["revision"]) and not (
        _ID.fullmatch(data["id"]) and _REVISION.fullmatch(data["revision"])
    ):
        raise ValueError("Invalid report ID or revision.")
    if data["status"] not in {"draft", "ready", "submitted", "resolved"}:
        raise ValueError("Choose a report status.")
    for key, limit in _LIMITS.items():
        if len(data[key]) > limit or _CONTROLS.search(data[key]):
            raise ValueError(f"Use plain text up to {limit} characters for {key}.")
    if not preview and (not data["title"].strip() or not data["program"].strip()):
        raise ValueError("Enter a title and program.")
    if (
        not preview
        and data["status"] in ("ready", "submitted")
        and not all(data[k].strip() for k in ("scope", "observed", "impact"))
    ):
        raise ValueError("Describe the scope, observation and impact before marking ready.")
    until = data["valid_until"]
    if until:
        try:
            if len(until) != 10 or date.fromisoformat(until).isoformat() != until:
                raise ValueError
        except ValueError:
            raise ValueError("Use YYYY-MM-DD or leave the date empty.") from None


def clean(record, *, preview=False):
    """Mask all free text without opening a report or writing a preview to disk."""
    if type(record) is not dict or type(preview) is not bool:
        raise ValueError("Use the complete report form.")
    data = record.copy()
    data.pop("updated", None)
    _validate(data, preview=preview)
    for key in _LIMITS:
        data[key] = redact(data[key])
    _validate(data, preview=preview)
    return data


def _encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _revision(data):
    return hashlib.sha256(_encode({k: v for k, v in data.items() if k != "revision"})).hexdigest()


@contextmanager
def _directory(root, *, create=False):
    # Walk one component per descriptor. O_NOFOLLOW on a full path would
    # protect only the leaf, leaving an intermediate symlink unchecked.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with ExitStack() as stack:
        fd = None
        for index, part in enumerate(root.parts):
            if part == "..":
                raise ValueError(_UNSAFE)
            if create and index >= len(root.parts) - 2:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError(_UNSAFE)
        yield fd


def _stamp(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or not 0 < info.st_size <= _MAX_BYTES
    ):
        raise ValueError(_UNSAFE)
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def _read(folder, key):
    name = key + ".json"
    try:
        before = _stamp(os.stat(name, dir_fd=folder, follow_symlinks=False))
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as stream:
            if before != _stamp(os.fstat(fd)):
                raise ValueError
            raw = stream.read(_MAX_BYTES + 1)
            if len(raw) != before[-1] or before != _stamp(os.fstat(fd)):
                raise ValueError
        data = json.loads(raw.decode())
        if type(data) is not dict or data.get("id") != key:
            raise ValueError
        updated = data.pop("updated")
        _validate(data)
        when = datetime.fromisoformat(updated)
        if when.tzinfo != timezone.utc or when.isoformat(timespec="microseconds") != updated:
            raise ValueError
        data["updated"] = updated
        if _revision(data) != data["revision"] or _encode(data) != raw:
            raise ValueError
        return data, before
    except (OSError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("Report missing, unsafe or changed outside JARVIS.") from None


def _publish(root, folder, data, previous):
    name = data["id"] + ".json"
    stage = "." + secrets.token_hex(16) + ".tmp"
    fd = os.open(stage, os.O_EXCL | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_encode(data))
            stream.flush()
            os.fsync(fd)
            stamp = _stamp(os.fstat(fd))
        with _directory(root) as current:
            if not os.path.samestat(os.fstat(folder), os.fstat(current)):
                raise ValueError(_CHANGED)
        if _stamp(os.stat(stage, dir_fd=folder, follow_symlinks=False)) != stamp:
            raise ValueError(_CHANGED)
        if previous is None:
            # Do not replace anything on an ID collision.
            os.link(stage, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        else:
            if _stamp(os.stat(name, dir_fd=folder, follow_symlinks=False)) != previous:
                raise ValueError(_CHANGED)
            os.replace(stage, name, src_dir_fd=folder, dst_dir_fd=folder)
            stage = None
    finally:
        if stage is not None:
            os.unlink(stage, dir_fd=folder)
    os.fsync(folder)


class Cases:
    def __init__(self, home):
        self.root = Path(home).absolute() / "bounty-reports"

    @contextmanager
    def _locked(self, write=False):
        try:
            with _directory(self.root, create=True) as folder:
                fcntl.flock(folder, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
                yield folder
        except OSError:
            raise ValueError(_UNSAFE) from None

    def list(self):
        def summaries(folder):
            with os.scandir(folder) as entries:
                for entry in entries:
                    key, ext = os.path.splitext(entry.name)
                    if ext != ".json" or not _ID.fullmatch(key):
                        continue
                    try:
                        data, _ = _read(folder, key)
                    except ValueError:
                        continue
                    yield {k: data[k] for k in _SUMMARY}

        with self._locked() as folder:
            return heapq.nlargest(200, summaries(folder), key=lambda r: (r["updated"], r["id"]))

    def get(self, id):
        if type(id) is not str or not _ID.fullmatch(id):
            raise ValueError("Invalid report ID.")
        with self._locked() as folder:
            return _read(folder, id)[0]

    def save(self, record):
        data = clean(record)
        with self._locked(write=True) as folder:
            now = datetime.now(timezone.utc)
            previous = None
            if data["id"]:
                stored, previous = _read(folder, data["id"])
                if stored["revision"] != data["revision"]:
                    raise ValueError(_CHANGED)
                # A repeated save still gets a fresh revision on a coarse clock.
                last = datetime.fromisoformat(stored["updated"])
                if now <= last:
                    now = last + timedelta(microseconds=1)
            else:
                data["id"] = secrets.token_hex(16)
            data["updated"] = now.isoformat(timespec="microseconds")
            data["revision"] = _revision(data)
            _publish(self.root, folder, data, previous)
            return data
