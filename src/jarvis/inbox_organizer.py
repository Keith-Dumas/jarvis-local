"""Inspect, index and reversibly sort files inside the configured local inbox."""

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import threading
import unicodedata
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

from .archive_privacy import private_prefixes, public_members
from .database import utc_now
from .inbox_classification import inspect_file
from .inbox_images import check_image, ignored_image, image_name, instagram_image_path
from .workspace import Workspace

PARTIAL = (".part", ".crdownload", ".tmp", ".download")
DIR = os.O_RDONLY | os.O_DIRECTORY
LIMIT_KEY = "inbox_processing_limits"
BASELINE_PREFIX = "inbox_auto_sort_baseline:"


# Pre-classifier receipts already carry a content hash. Avoid decoding large
# ZIP directories on every preview. Keep no file handles or message bodies.
_preview_lock = threading.Lock()
_preview_headers = OrderedDict()


def _receipt_metadata(receipt, pinned, filename, private):
    if not receipt:
        return inspect_file(pinned, filename, private=private)
    if receipt["metadata"] and receipt["filename"] == filename:
        metadata = json.loads(receipt["metadata"])
        if "sample_members" in metadata:
            metadata["sample_members"] = public_members(metadata["sample_members"], private)
        return metadata
    key = (receipt["import_id"], filename, private)
    with _preview_lock:
        cached = _preview_headers.get(key)
        if cached is not None:
            _preview_headers.move_to_end(key)
            return json.loads(cached)
    return inspect_file(pinned, filename, private=private)


class InboxBusy(ValueError):
    pass


def visible(name):
    # Linux directory entries may have undecodable bytes represented as
    # surrogates. They cannot be opened by Workspace or stored as SQLite TEXT.
    return not (
        name.startswith(".")
        or name.endswith(PARTIAL)
        or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in name)
    )


def relative(path, directory=False):
    if not isinstance(path, str) or not path or len(path) > 4000 or Path(path).is_absolute():
        raise ValueError("A relative inbox path is required")
    if path == "." and directory:
        return path
    if not all(part and visible(part) for part in path.split("/")):
        raise ValueError("Hidden, partial and escaping inbox paths are blocked")
    return path


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Expected an integer from {minimum} through {maximum}")
    return value


def digest_arg(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("A SHA-256 digest from an inbox preview is required")
    return value


def no_replace(source_fd, source, dest_fd, destination):
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise ValueError("Safe inbox moves require Linux renameat2")
    if rename(source_fd, os.fsencode(source), dest_fd, os.fsencode(destination), 1) != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise FileExistsError("Destination already exists")
        raise OSError(code, os.strerror(code))
    os.fsync(dest_fd)
    os.fsync(source_fd)


class InboxOrganizer:
    def __init__(self, service):
        self.service = service
        self.db = service.db
        self.root = service.settings.inbox
        self.files = service.inbox_files

    def discover(self, path=".", limit=100, offset=0):
        path = relative(path, directory=True)
        integer(limit, 1, 100)
        integer(offset, 0, 1_000_000)
        items = []
        seen = 0
        private = self.service.exclusions()
        if (path + "/").startswith(private) or instagram_image_path(path + "/"):
            raise ValueError("Private inbox content is excluded")
        with self.files.opened(path, DIR) as fd, os.scandir(fd) as entries:
            device = os.fstat(fd).st_dev
            for entry in entries:
                if not visible(entry.name):
                    continue
                try:
                    if image_name(entry.name) and not entry.is_dir(follow_symlinks=False):
                        continue
                    s = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                is_dir = stat.S_ISDIR(s.st_mode)
                child = str(Path(path) / entry.name)
                if not self.files.same_mount_entry(child, s, device) or not (
                    is_dir or stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                ):
                    continue
                if (child + ("/" if is_dir else "")).startswith(private):
                    continue
                if is_dir and instagram_image_path(child + "/"):
                    continue
                if not is_dir and ignored_image(self.files, child, s):
                    continue
                if seen >= offset:
                    items.append(
                        {
                            "path": child,
                            "type": "directory" if is_dir else "file",
                            "size": s.st_size,
                        }
                    )
                    if len(items) > limit:
                        break
                seen += 1
        return {
            "path": path,
            "items": items[:limit],
            "offset": offset,
            "has_more": len(items) > limit,
        }

    def manifest(self, query="", limit=50, offset=0):
        integer(limit, 1, 100)
        integer(offset, 0, 1_000_000)
        if not isinstance(query, str) or len(query) > 4000:
            raise ValueError("Invalid inbox manifest query")
        prefix = str(self.root) + "/"

        def folded(text):
            return unicodedata.normalize("NFC", text.casefold())

        with self.db.connect() as c:
            # Receipts can predate image skipping or a new directory exclusion.
            # Apply the current policy to search matches before pagination.
            c.execute("BEGIN")
            private = private_prefixes(c)
            needle = folded(query)

            def matches(path, sha256, category, status):
                if private and path.startswith(private):
                    return False
                if needle and needle not in folded(f"{path} {sha256} {category} {status}"):
                    return False
                return not image_name(path) and all(visible(part) for part in path.split("/"))

            c.create_function("manifest_matches", 4, matches)
            # The slash and its successor bound exactly this root in the binary
            # path index. Keep the original column for ordered, early-stop paging.
            rows = c.execute(
                """
                WITH scoped AS (
                  SELECT i.path AS full_path, substr(i.path, length(:prefix)+1) AS path,
                    b.id AS sha256, b.size,
                    b.status, b.updated_at, coalesce(json_extract(b.report,'$.file_metadata.category'),
                      (SELECT substr(key,1,instr(key,'/')-1) FROM json_each(b.report,'$.categories') LIMIT 1),
                      'other') AS category
                  FROM import_inputs i JOIN imports b ON b.id=i.import_id
                  WHERE i.path>=:prefix AND i.path<:end)
                SELECT path, sha256, size, status, updated_at, category FROM scoped
                WHERE manifest_matches(path, sha256, category, status)
                ORDER BY full_path LIMIT :limit OFFSET :offset
            """,
                {
                    "prefix": prefix,
                    "end": str(self.root) + chr(ord("/") + 1),
                    "limit": limit + 1,
                    "offset": offset,
                },
            ).fetchall()
        return {
            "items": [{**dict(r), "filename": Path(r["path"]).name} for r in rows[:limit]],
            "has_more": len(rows) > limit,
            "offset": offset,
        }

    def _snapshot(self, path, fd, *, reuse_receipt=False, deadline=None, cancel=None):
        private = self.service.exclusions()
        if path.startswith(private):
            raise ValueError("Private inbox content is excluded")
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Choose a regular inbox file")
        check_image(path, fd)
        if before.st_size > self.service.settings.import_max_mb * 1024**2:
            raise ValueError("File exceeds the configured import size limit")
        receipt = None
        if reuse_receipt:
            with self.db.connect() as c:
                receipt = c.execute(
                    """SELECT import_id,b.filename, json_extract(b.report,'$.file_metadata') AS metadata
                       FROM import_inputs i JOIN imports b ON b.id=i.import_id
                       WHERE i.path=? AND i.signature=? AND b.status IN ('complete','partial')""",
                    (str(self.root / path), self.service.stat_signature(before)),
                ).fetchone()
        # Reopening the pinned descriptor gives each reader its own cursor.
        pinned = Path(f"/proc/self/fd/{fd}")
        if receipt:
            digest = receipt["import_id"]
        else:
            with pinned.open("rb") as stream:
                if deadline is None and cancel is None:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                else:
                    # A model should never spend the rest of its answer hashing
                    # a new multi-gigabyte export. The watcher will finish it.
                    hasher = hashlib.sha256()
                    while True:
                        if cancel and cancel.is_set():
                            raise ValueError("Inbox inspection cancelled")
                        if deadline is not None and monotonic() >= deadline:
                            raise ValueError(
                                "This file needs more time. Check the manifest after the inbox scan."
                            )
                        block = stream.read(1024 * 1024)
                        if not block:
                            break
                        hasher.update(block)
                    digest = hasher.hexdigest()
        # Old reports may predate the content classifier.
        filename = Path(path).name
        meta = _receipt_metadata(receipt, pinned, filename, private)
        after = os.fstat(fd)
        if self.service.stat_signature(before) != self.service.stat_signature(after):
            raise ValueError("Inbox file changed during inspection")
        if receipt and (not receipt["metadata"] or receipt["filename"] != filename):
            # Cache only after confirming the descriptor stayed unchanged.
            key = (digest, filename, private)
            with _preview_lock:
                if key not in _preview_headers:
                    _preview_headers[key] = json.dumps(meta, ensure_ascii=False)
                    if len(_preview_headers) > 128:
                        _preview_headers.popitem(last=False)
        with self.db.connect() as c:
            batch = c.execute("SELECT status FROM imports WHERE id=?", (digest,)).fetchone()
            receipt = c.execute(
                "SELECT 1 FROM import_inputs WHERE path=? AND import_id=? AND signature=?",
                (str(self.root / path), digest, self.service.stat_signature(after)),
            ).fetchone()
        meta["duplicate"] = bool(batch)
        meta["in_manifest"] = bool(receipt)
        meta["archive_validated"] = bool(
            batch
            and batch["status"] in {"complete", "partial"}
            and not meta["archive_scan_complete"]
        )
        return digest, meta, after

    def preview(self, path, *, reuse_receipt=True, deadline=None, cancel=None):
        # Read-only previews may reuse a completed receipt for this exact file
        # and signature. Moves still check the full hash. Ingestion checks its own receipt.
        path = relative(path)
        with self.files.opened(path) as fd:
            digest, meta, info = self._snapshot(
                path, fd, reuse_receipt=reuse_receipt, deadline=deadline, cancel=cancel
            )
        destination = str(Path("Sorted") / meta["category"] / Path(path).name)
        available = False
        try:
            with self.files.opened(destination) as _:
                pass
        except FileNotFoundError:
            available = True
        except (PermissionError, NotADirectoryError):
            pass
        return {
            "path": path,
            "destination": destination,
            "sha256": digest,
            "size": info.st_size,
            "destination_available": available,
            "can_move": available
            and path != destination
            and (meta["archive_scan_complete"] or meta["archive_validated"]),
            **meta,
        }

    def ingest(self, path, sha256):
        path = relative(path)
        result = self.service.import_path(self.root / path, expected_sha256=digest_arg(sha256))
        return {
            "path": path,
            "sha256": result["id"],
            "status": result["status"],
            "records": result["report"].get("records", 0),
            "ignored_images": result["report"].get("ignored_images", 0),
            "ignored_private": result["report"].get("ignored_private", 0),
            "duplicate": bool(result.get("duplicate")),
            "error": result["report"].get("error"),
        }

    @staticmethod
    def _saved_limits(connection):
        row = connection.execute(
            "SELECT value FROM app_settings WHERE name=?", (LIMIT_KEY,)
        ).fetchone()
        saved = json.loads(row["value"]) if row else {}
        return {
            "poll_seconds": 3,
            "files_per_poll": 2,
            "auto_sort": False,
            # Preserve an existing all-files opt-in saved before scopes were available.
            "auto_sort_scope": "all" if saved.get("auto_sort") else "new",
            **saved,
        }

    def limits(self):
        with self.db.connect() as connection:
            saved = self._saved_limits(connection)
        saved.pop("baseline_root", None)
        return saved

    @staticmethod
    def _baseline_key(path):
        return BASELINE_PREFIX + hashlib.sha256(os.fsencode(path)).hexdigest()

    def set_limits(self, poll_seconds, files_per_poll, auto_sort=None, auto_sort_scope=None):
        limits = {
            "poll_seconds": integer(poll_seconds, 1, 3600),
            "files_per_poll": integer(files_per_poll, 1, 100),
        }
        if auto_sort is not None and type(auto_sort) is not bool:
            raise ValueError("auto_sort must be true or false")
        if auto_sort_scope is not None and auto_sort_scope not in ("new", "all"):
            raise ValueError("Choose new arrivals or the entire inbox")
        with self._locked(), self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            previous = self._saved_limits(c)
            limits["auto_sort"] = previous["auto_sort"] if auto_sort is None else auto_sort
            limits["auto_sort_scope"] = auto_sort_scope or previous["auto_sort_scope"]
            if limits["auto_sort"] and limits["auto_sort_scope"] == "new":
                if (
                    not previous["auto_sort"]
                    or previous["auto_sort_scope"] != "new"
                    or previous.get("baseline_root") != str(self.root)
                ):
                    # A restart or polling change must not turn the backlog into new arrivals.
                    c.execute(
                        "DELETE FROM app_settings WHERE name GLOB ?", (BASELINE_PREFIX + "*",)
                    )
                    c.executemany(
                        "INSERT OR IGNORE INTO app_settings VALUES (?,'1')",
                        ((self._baseline_key(path),) for path, _ in self.service.eligible_paths()),
                    )
                limits["baseline_root"] = str(self.root)
            c.execute(
                "INSERT INTO app_settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (LIMIT_KEY, json.dumps(limits)),
            )
        limits.pop("baseline_root", None)
        return limits

    @contextmanager
    def _locked(self):
        with (self.service.root / "import.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InboxBusy("Inbox is busy; retry when the active operation finishes") from exc
            yield

    def _mkdirs(self, parent):
        directory = Path(".")
        for part in parent.parts:
            with self.files.opened(str(directory), DIR) as fd:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            directory /= part

    def _journal(self, path, dest, digest, info, batch_id=None):
        now = utc_now()
        detail = {
            "root": str(self.root),
            "path": path,
            "destination": dest,
            "sha256": digest,
            "inode": info.st_ino,
            "device": info.st_dev,
            "state": "moving",
            "batch_id": batch_id,
            "created_at": now,
            "updated_at": now,
        }
        with self.db.connect() as c:
            index = c.execute(
                "INSERT INTO import_events(action,detail,created_at) VALUES ('inbox-move',?,?)",
                (json.dumps(detail), now),
            ).lastrowid
        return {**detail, "id": index}

    def _update(self, entry, state, moved=None):
        entry.update(state=state, updated_at=utc_now())
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_events SET detail=? WHERE id=? AND action='inbox-move'",
                (json.dumps(entry), entry["id"]),
            )
            c.execute(
                "INSERT INTO import_events(action,detail,created_at) VALUES ('inbox-transition',?,?)",
                (json.dumps({"move_id": entry["id"], "state": state}), entry["updated_at"]),
            )
            if moved:
                source, dest, signature = moved
                receipt = c.execute(
                    "DELETE FROM import_inputs WHERE path=? AND import_id=? RETURNING import_id",
                    (str(self.root / source), entry["sha256"]),
                ).fetchone()
                if receipt:
                    c.execute(
                        """INSERT INTO import_inputs VALUES (?,?,?) ON CONFLICT(path) DO UPDATE SET
                                signature=excluded.signature,import_id=excluded.import_id""",
                        (str(self.root / dest), signature, receipt["import_id"]),
                    )

    @staticmethod
    def _public(entry):
        return {
            k: entry[k]
            for k in ("id", "path", "destination", "sha256", "state", "created_at", "updated_at")
        }

    def history(self, limit=30):
        with self.db.connect() as c:
            rows = c.execute(
                """SELECT id,detail FROM import_events WHERE action='inbox-move'
                        AND json_extract(detail,'$.root')=? ORDER BY id DESC LIMIT ?""",
                (str(self.root), integer(limit, 1, 100)),
            ).fetchall()
        return [self._public({**json.loads(r["detail"]), "id": r["id"]}) for r in rows]

    def _finish(self, entry, undo=False, verified=None):
        source, dest = (
            (entry["destination"], entry["path"]) if undo else (entry["path"], entry["destination"])
        )
        src, dst = Path(source), Path(dest)
        with (
            self.files.opened(str(src.parent), DIR) as sf,
            self.files.opened(str(dst.parent), DIR) as df,
        ):
            try:
                info = os.stat(src.name, dir_fd=sf, follow_symlinks=False)
            except FileNotFoundError:
                info = None
            # Recover if rename succeeded before the database transaction committed.
            location = source if info is not None else dest
            with self.files.opened(location) as fd:
                s = os.fstat(fd)
                if (s.st_dev, s.st_ino) != (entry["device"], entry["inode"]):
                    raise ValueError("The original inbox file was replaced; operation stopped")
                if verified is None or self.service.stat_signature(
                    verified
                ) != self.service.stat_signature(s):
                    with Path(f"/proc/self/fd/{fd}").open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                            raise ValueError("File changed since the preview; operation stopped")
                if info is not None:
                    if (
                        not os.path.samestat(os.stat(src.name, dir_fd=sf, follow_symlinks=False), s)
                        or os.fstat(fd).st_ctime_ns != s.st_ctime_ns
                    ):
                        raise ValueError("Inbox source changed during the operation")
                    no_replace(sf, src.name, df, dst.name)
                with self.files.opened(dest) as current:
                    # A writer can keep its handle across the rename. Never
                    # bind the old digest to a later edit of that same inode.
                    # Rename changes ctime, but preserves mtime and size.
                    after = os.fstat(current)
                    if (
                        not os.path.samestat(after, s)
                        or after.st_size != s.st_size
                        or after.st_mtime_ns != s.st_mtime_ns
                        or (info is None and after.st_ctime_ns != s.st_ctime_ns)
                    ):
                        raise ValueError("Inbox destination changed during the operation")
                    signature = self.service.stat_signature(after)
        self._update(entry, "undone" if undo else "moved", (source, dest, signature))
        return self._public(entry)

    def _auto_move_allowed(self, path, sha256):
        with self.db.connect() as c:
            limits = self._saved_limits(c)
            if not limits["auto_sort"] or Path(path).parts[0] == "Sorted":
                return False
            if limits["auto_sort_scope"] == "new" and (
                limits.get("baseline_root") != str(self.root)
                or c.execute(
                    "SELECT 1 FROM app_settings WHERE name=?",
                    (self._baseline_key(self.root / path),),
                ).fetchone()
            ):
                return False
            # A restored path stays put, including after restart.
            return (
                c.execute(
                    """SELECT 1 FROM import_events WHERE action='inbox-move'
                AND json_extract(detail,'$.root')=? AND json_extract(detail,'$.path')=?
                AND json_extract(detail,'$.sha256')=? AND json_extract(detail,'$.state') IN ('undone','undoing') LIMIT 1""",
                    (str(self.root), path, sha256),
                ).fetchone()
                is None
            )

    def auto_move(self, path, sha256, *, guard=None):
        if not self._auto_move_allowed(path, sha256):
            return
        review = self.preview(path, reuse_receipt=True)
        if review["can_move"] and review["category"] != "other":
            self.move(
                path,
                sha256,
                expected_destination=review["destination"],
                automatic=True,
                guard=guard,
            )

    def _previous_move(self, path, digest, batch_id):
        with self.db.connect() as c:
            row = c.execute(
                """SELECT id,detail FROM import_events WHERE action='inbox-move'
                   AND json_extract(detail,'$.root')=? AND json_extract(detail,'$.path')=?
                   AND json_extract(detail,'$.sha256')=?
                   AND (? IS NULL OR json_extract(detail,'$.batch_id')=?)
                   ORDER BY id DESC LIMIT 1""",
                (str(self.root), path, digest, batch_id, batch_id),
            ).fetchone()
        return {**json.loads(row["detail"]), "id": row["id"]} if row else None

    def move(
        self, path, sha256, *, expected_destination=None, batch_id=None, automatic=False, guard=None
    ):
        path = relative(path)
        digest = digest_arg(sha256)
        with self._locked():
            if guard:
                guard()
            if automatic and not self._auto_move_allowed(path, digest):
                return
            previous = self._previous_move(path, digest, batch_id)
            if previous:
                if previous["state"] == "moving":
                    return self._finish(previous)
                if previous["state"] == "moved" and (batch_id or not (self.root / path).exists()):
                    return self._public(previous)
            with self.files.opened(path) as fd:
                actual, meta, info = self._snapshot(path, fd)
                if actual != digest:
                    raise ValueError("File changed since the preview")
                if not meta["archive_scan_complete"] and not meta["archive_validated"]:
                    raise ValueError("Archive preview exceeded its inspection budget")
                dest = Path("Sorted") / meta["category"] / Path(path).name
                if expected_destination is not None and str(dest) != expected_destination:
                    raise ValueError("The proposed destination changed; preview the file again")
                if str(dest) == path:
                    raise ValueError("File is already sorted")
                self._mkdirs(dest.parent)
                with self.files.opened(str(dest.parent), DIR) as df:
                    if Workspace._exists(df, dest.name):
                        raise FileExistsError("Destination already exists")
                # Once the journal is created the move must finish or be recovered.
                if guard:
                    guard(os.fstat(fd))
                entry = self._journal(path, str(dest), digest, info, batch_id)
                return self._finish(entry, verified=info)

    def undo(self, id):
        index = integer(id, 1, 2**63 - 1)
        with self._locked():
            with self.db.connect() as c:
                row = c.execute(
                    """SELECT detail FROM import_events WHERE id=? AND action='inbox-move'
                    AND json_extract(detail,'$.root')=?""",
                    (index, str(self.root)),
                ).fetchone()
            if not row:
                raise ValueError("Unknown inbox move")
            entry = {**json.loads(row["detail"]), "id": index}
            if entry["state"] == "undone":
                return self._public(entry)
            if entry["state"] == "moving":
                # A move interrupted before rename may already be at its original path.
                # A destination collision must not prevent closing that journal entry.
                try:
                    with self.files.opened(entry["path"]) as fd:
                        s = os.fstat(fd)
                        if (s.st_dev, s.st_ino) == (entry["device"], entry["inode"]):
                            self._update(entry, "undone")
                            return self._public(entry)
                except FileNotFoundError:
                    pass
                return self._finish(entry, undo=True)
            if entry["state"] == "moved":
                if (self.root / entry["path"]).exists():
                    raise FileExistsError("Original path is occupied")
                self._update(entry, "undoing")
            self._mkdirs(Path(entry["path"]).parent)
            return self._finish(entry, undo=True)
