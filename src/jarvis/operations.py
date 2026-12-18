"""Explicit, bounded backup jobs; restore remains a separate new-directory action."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime

from .database import utc_now
from .library_backup import backup_library, check_cancel, no_links, original_stream


class RecoveryService:
    def __init__(self, settings, database):
        self.settings, self.db = settings, database
        self.root = settings.home / "backups"

    @staticmethod
    def validate(scope, options):
        if (
            not isinstance(scope, dict)
            or set(scope) != {"mode"}
            or not isinstance(scope["mode"], str)
            or scope["mode"] not in {"database", "library"}
            or options not in (None, {}, {"cooldown": 1})
        ):
            raise ValueError("Choose a database or portable-library backup")
        return scope, {"cooldown": 1}

    def plan(self, mode):
        self.validate({"mode": mode}, None)
        reason, free, database_bytes, originals_bytes = None, None, 0, 0
        estimates_available = False
        try:
            database_bytes = self.settings.database.stat().st_size
            with self.db.connect() as connection:
                database_bytes = max(
                    database_bytes,
                    connection.execute("PRAGMA page_count").fetchone()[0]
                    * connection.execute("PRAGMA page_size").fetchone()[0],
                )
                originals_bytes = connection.execute(
                    "SELECT coalesce(sum(size),0) FROM imports"
                ).fetchone()[0]
            if type(originals_bytes) is not int or originals_bytes < 0:
                raise ValueError("Invalid storage estimate")
            estimates_available = True
        except (OSError, sqlite3.Error, ValueError):
            reason = "Database backup size could not be estimated"
        if mode == "database":
            originals_bytes = 0
        required = database_bytes + originals_bytes + 256 * 1024**2
        try:
            no_links(self.root)
            if any(
                self.root.resolve().is_relative_to(path.resolve())
                for path in (
                    self.settings.home / "imports",
                    self.settings.inbox,
                    self.settings.workspace,
                )
            ):
                raise ValueError("Backup root must be outside imports, inbox and tool workspace")
            parent = self.root
            while not parent.exists():
                parent = parent.parent
            free = shutil.disk_usage(parent).free
            if free < required and reason is None:
                reason = "Not enough free storage for this backup"
        except (OSError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "Backup storage is unavailable"
        return {
            "mode": mode,
            "label": "Database checkpoint" if mode == "database" else "Portable library",
            "originals_included": mode == "library",
            "database_bytes": database_bytes,
            "originals_bytes": originals_bytes,
            "required_bytes": required,
            "free_bytes": free,
            "estimates_available": estimates_available,
            "can_start": reason is None,
            "unavailable_reason": reason,
        }

    def _manifest(self, directory):
        no_links(directory)
        with original_stream(directory / "manifest.json") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Backup manifest is too large")
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise ValueError("Invalid backup manifest")
        ident, mode = manifest.get("id", ""), manifest.get("mode", "")
        created_at, originals = manifest.get("created_at"), manifest.get("originals")
        checksum = manifest.get("database_sha256")
        if (
            not isinstance(ident, str)
            or not re.fullmatch(r"[0-9a-f]{32}", ident)
            or not isinstance(mode, str)
            or mode not in {"database", "library"}
            or directory.name != f"{mode}-{ident}"
            or manifest.get("verified") is not True
            or manifest.get("format")
            != ("jarvis-checkpoint-1" if mode == "database" else "jarvis-library-1")
            or not isinstance(created_at, str)
            or len(created_at) > 40
            or type(originals) is not int
            or not 0 <= originals <= 2**63 - 1
            or (mode == "database" and originals != 0)
            or manifest.get("originals_included") is not (mode == "library")
            or not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        ):
            raise ValueError("Invalid backup manifest")
        try:
            if datetime.fromisoformat(created_at).tzinfo is None:
                raise ValueError("Missing time zone")
        except ValueError:
            raise ValueError("Invalid backup creation time") from None
        no_links(directory / "jarvis.sqlite3")
        with original_stream(directory / "jarvis.sqlite3"):
            pass
        if mode == "library":
            no_links(directory / "originals")
            if not (directory / "originals").is_dir():
                raise ValueError("Backup originals directory is missing")
        return {
            "id": ident,
            "mode": mode,
            "path": str(directory),
            "verified": True,
            "verification": "verified_at_creation",
            "created_at": manifest["created_at"],
            "originals_included": mode == "library",
            "originals": manifest.get("originals", 0),
        }

    def snapshot(self):
        backups, incomplete, limited = [], [], False
        try:
            no_links(self.root)
            candidates = []
            with os.scandir(self.root) as entries:
                for index, entry in enumerate(entries):
                    if index >= 1000:
                        limited = True
                        break
                    if re.fullmatch(
                        r"(?:database|library)-[0-9a-f]{32}", entry.name
                    ) and entry.is_dir(follow_symlinks=False):
                        candidates.append((entry.stat(follow_symlinks=False).st_mtime, entry.name))
                    elif re.fullmatch(r"\.partial-(?:database|library)-[0-9a-f]{32}", entry.name):
                        if len(incomplete) < 20:
                            incomplete.append(
                                {"path": str(self.root / entry.name), "verified": False}
                            )
            limited = limited or len(candidates) > 100
            for _, name in sorted(candidates, reverse=True)[:100]:
                try:
                    backups.append(self._manifest(self.root / name))
                except (OSError, ValueError, TypeError):
                    if len(incomplete) < 20:
                        incomplete.append({"path": str(self.root / name), "verified": False})
                    continue
                if len(backups) == 20:
                    break
        except (OSError, ValueError):
            pass
        return {
            "backup_root": str(self.root),
            "modes": [self.plan(mode) for mode in ("database", "library")],
            "backups": backups,
            "incomplete_backups": incomplete,
            "listing_limited": limited,
            "restore": {
                "available_in_ui": False,
                "policy": "new_directory_only",
                "instructions": "Use jarvis restore BACKUP --destination-home NEW_UNUSED_DIRECTORY. "
                "For a database checkpoint choose its jarvis.sqlite3 file; for a portable library "
                "choose its directory. Restore never overwrites the active library.",
            },
        }

    def execute(self, job, cancel, progress):
        mode, ident = job["scope"]["mode"], job["id"]
        self.validate(job["scope"], job["options"])
        if not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError("Invalid backup job identifier")
        plan = self.plan(mode)
        if not plan["can_start"]:
            raise ValueError(plan["unavailable_reason"])
        no_links(self.root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination = self.root / f"{mode}-{ident}"
        staging = self.root / f".partial-{mode}-{ident}"
        if destination.exists() or destination.is_symlink():
            # A process can stop after publication but before its job status commits.
            try:
                artifact = self._manifest(destination)
            except (OSError, ValueError, TypeError):
                raise ValueError(
                    "Backup destination already exists without a valid manifest; "
                    "it was preserved. Cancel this job and start a new backup."
                ) from None
            progress(phase="complete", completed=1, **artifact)
            return
        no_links(staging)
        if staging.exists():
            if not staging.is_dir():
                raise ValueError("Incomplete backup staging is not a directory")
            shutil.rmtree(staging)
        deadline, last_saved = time.monotonic() + 7200, 0.0

        def update(**changes):
            nonlocal last_saved
            check_cancel(cancel, deadline)
            now = time.monotonic()
            # Copy loops check cancellation every chunk; disk progress is saved at
            # most twice a second so the snapshot does not flood the live database.
            if changes.get("phase") != job["progress"].get("phase") or now - last_saved >= 0.5:
                if shutil.disk_usage(self.root).free < 16 * 1024**2:
                    raise ValueError("Backup stopped because free storage is too low")
                progress(**changes)
                last_saved = now

        progress(
            phase="preparing",
            path=str(destination),
            originals_included=mode == "library",
            verified=False,
            completed_bytes=0,
            total_bytes=plan["required_bytes"] - 256 * 1024**2,
        )
        try:
            if mode == "library":
                backup_library(self.settings, staging, cancel=cancel, progress=update, timeout=7200)
                manifest = json.loads((staging / "manifest.json").read_text())
            else:
                staging.mkdir(mode=0o700)
                self.db.backup(staging / "jarvis.sqlite3", cancel=cancel, progress=update)
                manifest = {"format": "jarvis-checkpoint-1", "originals": 0, "verified": True}
            update(phase="checksumming_database")
            digest = hashlib.sha256()
            with original_stream(staging / "jarvis.sqlite3") as stream:
                while chunk := stream.read(1024**2):
                    check_cancel(cancel, deadline)
                    digest.update(chunk)
            manifest.update(
                id=ident,
                mode=mode,
                created_at=utc_now(),
                database_sha256=digest.hexdigest(),
                originals_included=mode == "library",
            )
            with (staging / "manifest.json").open("w") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(manifest, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            check_cancel(cancel, deadline)
            # Reserve the new destination exclusively. Publish its manifest last,
            # so a crash while moving files cannot create a verified-looking backup.
            # Directory rename alone could replace an existing empty directory.
            destination.mkdir(mode=0o700, exist_ok=False)
            for entry in staging.iterdir():
                if entry.name != "manifest.json":
                    entry.rename(destination / entry.name)
            (staging / "manifest.json").rename(destination / "manifest.json")
            staging.rmdir()
            progress(phase="complete", completed=1, **self._manifest(destination))
        except BaseException:
            if staging.exists() and not staging.is_symlink():
                shutil.rmtree(staging)
            raise
