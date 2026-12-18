"""Portable snapshots of the database and retained import originals."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import time
from contextlib import closing, contextmanager

from .database import Database
from .import_service import ImportService
from .streaming import Cancelled


def no_links(path):
    """Do not follow a backup tree redirected through symbolic links."""
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Backup paths must not contain symbolic links")


def check_cancel(cancel, deadline=None):
    if cancel is not None and cancel.is_set():
        raise Cancelled("Backup cancelled")
    if deadline is not None and time.monotonic() > deadline:
        raise ValueError("Backup exceeded its two-hour limit")


def original_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid original identifier in backup")
    return value


@contextmanager
def original_stream(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Invalid original file in library")
        yield stream


def copy_original(source, target, key, *, cancel=None, progress=None, deadline=None):
    digest = hashlib.sha256()
    with original_stream(source) as src, target.open("xb") as dst:
        os.fchmod(dst.fileno(), 0o600)
        while chunk := src.read(1024**2):
            check_cancel(cancel, deadline)
            digest.update(chunk)
            dst.write(chunk)
            if progress is not None:
                progress(len(chunk))
        dst.flush()
        os.fsync(dst.fileno())
    if digest.hexdigest() != key:
        raise ValueError("Original failed checksum verification")
    target.chmod(0o400)


def rebuild_views(database, root):
    """Rebuild disposable views one record at a time from the restored database."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with database.connect() as c:
        for row in c.execute(
            "SELECT id,platform,kind,title,author,occurred_at,content FROM import_records"
        ):
            key = original_id(row["id"])
            if any(
                not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", row[field])
                for field in ("platform", "kind")
            ):
                raise ValueError("Invalid organized record category in backup")
            folder = root / row["platform"] / row["kind"]
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (folder / (key + ".md")).open("x", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(
                    f"# {row['title']}\n\nRecord: {key}\nAuthor: {row['author']}\n"
                    f"Time: {row['occurred_at'] or 'unknown'}\n\n{row['content']}\n"
                )


def backup_library(settings, destination, *, cancel=None, progress=None, timeout=7200):
    deadline = time.monotonic() + timeout
    check_cancel(cancel, deadline)
    service = ImportService(settings, Database(settings.database))
    destination = destination.expanduser().absolute()
    if destination.is_symlink():
        raise FileExistsError("Backup destination already exists")
    no_links(destination)
    destination = destination.resolve()
    if any(
        destination.is_relative_to(path.resolve())
        for path in (service.root, settings.inbox, settings.workspace)
    ):
        raise ValueError(
            "Backup destination must be outside the import library, inbox and tool workspace"
        )
    with (service.root / "import.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with service.db.connect() as c:
            needed = (
                c.execute("SELECT coalesce(sum(size),0) FROM imports").fetchone()[0]
                + max(
                    settings.database.stat().st_size,
                    c.execute("PRAGMA page_count").fetchone()[0]
                    * c.execute("PRAGMA page_size").fetchone()[0],
                )
                + 256 * 1024**2
            )
        parent = destination.parent
        while not parent.exists():
            parent = parent.parent
        if shutil.disk_usage(parent).free < needed:
            raise ValueError("Not enough free storage for database and retained-original backup")
        destination.mkdir(parents=True, exist_ok=False, mode=0o700)
        service.db.backup(
            destination / "jarvis.sqlite3", cancel=cancel, progress=progress, timeout=timeout
        )
        originals = destination / "originals"
        originals.mkdir(mode=0o700)
        count, copied_bytes = 0, 0
        with service.db.connect() as c:
            original_bytes, total = c.execute(
                "SELECT coalesce(sum(size),0),count(*) FROM imports"
            ).fetchone()

        def copied(size):
            nonlocal copied_bytes
            copied_bytes += size
            if progress is not None:
                progress(
                    phase="originals",
                    completed_bytes=copied_bytes,
                    total_bytes=original_bytes,
                    originals_completed=count,
                    originals_total=total,
                )

        with closing(
            sqlite3.connect((destination / "jarvis.sqlite3").as_uri() + "?mode=ro", uri=True)
        ) as c:
            for row in c.execute("SELECT id FROM imports"):
                check_cancel(cancel, deadline)
                key = original_id(row[0])
                copy_original(
                    service.originals / key,
                    originals / key,
                    key,
                    cancel=cancel,
                    progress=copied,
                    deadline=deadline,
                )
                count += 1
        check_cancel(cancel, deadline)
        (destination / "manifest.json").write_text(
            json.dumps(
                {"format": "jarvis-library-1", "originals": count, "verified": True},
                indent=2,
            )
        )
        (destination / "manifest.json").chmod(0o600)
    return destination


def restore_library(backup, destination):
    backup = backup.expanduser().absolute()
    no_links(backup)
    backup = backup.expanduser().resolve(strict=True)
    destination = destination.expanduser().absolute()
    no_links(destination)
    no_links(backup / "jarvis.sqlite3")
    no_links(backup / "originals")
    # SQLite opens the database itself, so reject pipes/devices before asking it
    # to inspect an untrusted restore source. O_NONBLOCK keeps this probe bounded.
    with original_stream(backup / "jarvis.sqlite3"):
        pass
    with original_stream(backup / "manifest.json") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Library backup manifest is too large")
    manifest = json.loads(raw)
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != "jarvis-library-1"
        or destination.exists()
        or destination.is_symlink()
    ):
        raise ValueError("Use a library backup and a NEW destination directory")
    # Verify all originals before creating the destination.
    with closing(sqlite3.connect((backup / "jarvis.sqlite3").as_uri() + "?mode=ro", uri=True)) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup database failed its integrity check")
        if c.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Backup database contains broken references")
        if c.execute("PRAGMA user_version").fetchone()[0] > 7:
            raise ValueError("Backup requires a newer JARVIS release")
        if not {"imports", "import_records"} <= {
            row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }:
            raise ValueError("This is not a JARVIS library database")
        if (
            manifest.get("verified") is not True
            or type(manifest.get("originals")) is not int
            or manifest.get("originals") != c.execute("SELECT count(*) FROM imports").fetchone()[0]
        ):
            raise ValueError("Library backup manifest does not match its database")
        expected = manifest.get("database_sha256")
        if expected is not None:
            with original_stream(backup / "jarvis.sqlite3") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Backup database failed checksum verification")
        for row in c.execute("SELECT id FROM imports"):
            key = original_id(row[0])
            with original_stream(backup / "originals" / key) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != key:
                    raise ValueError("Backup original failed checksum verification")
        needed = (
            (backup / "jarvis.sqlite3").stat().st_size
            + c.execute("SELECT coalesce(sum(size),0) FROM imports").fetchone()[0]
            + c.execute(
                "SELECT coalesce(sum(length(CAST(content AS BLOB))+1024),0) FROM import_records"
            ).fetchone()[0]
            + 256 * 1024**2
        )
        parent = destination.parent
        while not parent.exists():
            parent = parent.parent
        if shutil.disk_usage(parent).free < needed:
            raise ValueError("Not enough free storage to restore the library")
    restored = Database.restore(backup / "jarvis.sqlite3", destination)
    originals = destination / "imports" / "originals"
    originals.mkdir(parents=True, mode=0o700)
    with Database(restored).connect() as c:
        for row in c.execute("SELECT id FROM imports"):
            key = original_id(row[0])
            target = originals / key
            copy_original(backup / "originals" / key, target, key)
            c.execute("UPDATE imports SET blob_path=? WHERE id=?", (str(target.absolute()), key))
    rebuild_views(Database(restored), destination / "imports" / "organized")
    return restored
