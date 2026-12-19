"""Preserve originals, normalize evidence, atomically index, then propose reviewed memory."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from .archive_privacy import private_prefixes
from .config import Settings
from .database import Database, utc_now
from .import_reuse import ArchiveReuse
from .import_staging import batches, stage
from .import_store import ImportStore
from .inbox_classification import inspect_file
from .inbox_images import check_image, ignored_image, image_name, instagram_image_path
from .inbox_memory import InboxSuggestions
from .inbox_organizer import InboxOrganizer, relative, visible
from .ingestion import iter_chunks
from .read_snapshot import snapshot
from .semantic import pending_embeddings, store_embeddings
from .warm_runner import release_idle
from .workspace import Workspace


class ImportService:
    def __init__(self, settings: Settings, database: Database):
        self.settings = settings
        self.db = database
        self.store = ImportStore(database)
        self.root = settings.home / "imports"
        self.originals = self.root / "originals"
        self.organized = self.root / "organized"
        self.progress = {}
        self.cancel = threading.Event()
        # The writable workspace and managed library must never become import roots.
        inbox = settings.inbox
        if inbox.absolute() != inbox.resolve():
            raise ValueError("The configured inbox must not use symlinks")
        for protected in (settings.workspace.resolve(), self.root.resolve()):
            if inbox.is_relative_to(protected) or protected.is_relative_to(inbox):
                raise ValueError(
                    "Import inbox, managed imports and tool workspace must be separate directories"
                )
        for path in (self.root, self.originals, self.organized, inbox):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.inbox_files = Workspace(inbox)

    def exclusions(self):
        with snapshot(self.db, "privacy") as (connection, cache):
            if "prefixes" not in cache:
                cache["prefixes"] = private_prefixes(connection)
            return cache["prefixes"]

    @contextmanager
    def _input(self, path):
        if path.is_relative_to(self.settings.inbox):
            name = relative(str(path.relative_to(self.settings.inbox)))
            if name.startswith(self.exclusions()):
                raise ValueError("Private inbox content is excluded")
            with self.inbox_files.opened(name) as fd:
                yield fd
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                yield fd
            finally:
                os.close(fd)

    def preserve(self, path: Path, source_fd, expected_sha256=None):
        fd = os.dup(source_fd)
        temp = None
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Import requires a regular file, not a link or device")
            if before.st_size > self.settings.import_max_mb * 1024**2:
                raise ValueError(f"Import exceeds {self.settings.import_max_mb} MiB")
            # Check repeated content before allocating another archive-sized temporary.
            with self.db.connect() as c:
                same_size = c.execute(
                    "SELECT 1 FROM imports WHERE size=? LIMIT 1", (before.st_size,)
                ).fetchone()
            if same_size or expected_sha256:
                with Path(f"/proc/self/fd/{fd}").open("rb") as src:
                    digest = hashlib.file_digest(src, "sha256").hexdigest()
                if expected_sha256 and digest != expected_sha256:
                    raise ValueError("File changed since the preview")
                target = self.originals / digest
                if target.exists():
                    with target.open("rb") as existing:
                        if (
                            target.is_symlink()
                            or hashlib.file_digest(existing, "sha256").hexdigest() != digest
                        ):
                            raise ValueError("Original storage is inconsistent")
                    if self.stat_signature(os.fstat(fd)) != self.stat_signature(before):
                        raise ValueError("File changed during duplicate checking")
                    return digest, target, before.st_size
            if shutil.disk_usage(self.originals).free < before.st_size + 256 * 1024**2:
                raise ValueError("Not enough free storage to preserve this original")
            digest = hashlib.sha256()
            size = 0
            updated = 0
            with (
                os.fdopen(fd, "rb") as src,
                tempfile.NamedTemporaryFile(
                    dir=self.originals, prefix=".incoming-", delete=False
                ) as dst,
            ):
                fd = -1
                temp = Path(dst.name)
                while chunk := src.read(1024**2):
                    if self.cancel.is_set():
                        raise InterruptedError(
                            "Import stopped; original input remains in the inbox"
                        )
                    size += len(chunk)
                    if size > self.settings.import_max_mb * 1024**2:
                        raise ValueError("Import grew beyond the size limit")
                    digest.update(chunk)
                    dst.write(chunk)
                    if time.monotonic() - updated > 1:
                        self.progress = {
                            "filename": path.name,
                            "phase": "preserving original",
                            "bytes": size,
                            "size": before.st_size,
                        }
                        updated = time.monotonic()
                after = os.fstat(src.fileno())
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError(
                        "File changed while being copied; wait for the download to finish"
                    )
                dst.flush()
                os.fsync(dst.fileno())
            key = digest.hexdigest()
            if expected_sha256 and key != expected_sha256:
                raise ValueError("File changed since the preview")
            target = self.originals / key
            try:
                os.link(temp, target)
            except FileExistsError:
                with target.open("rb") as existing:
                    valid_hash = hashlib.file_digest(existing, "sha256").hexdigest() == key
                if target.is_symlink() or target.stat().st_size != size or not valid_hash:
                    raise ValueError("Original storage is inconsistent")
            target.chmod(0o400)
            return key, target, size
        finally:
            if fd >= 0:
                os.close(fd)
            if temp is not None:
                temp.unlink(missing_ok=True)

    @staticmethod
    def signature(path):
        return ImportService.stat_signature(path.stat(follow_symlinks=False))

    @staticmethod
    def stat_signature(info):
        return json.dumps(
            [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        )

    def import_path(self, path: Path, retry=False, *, _stored=None, expected_sha256=None):
        path = path.expanduser().absolute()
        if path.is_symlink():
            raise ValueError("Importing symlinks is not allowed")
        if path.is_relative_to(self.root) and _stored is None:
            raise ValueError(
                "Managed originals and organized records cannot be re-imported as new inputs"
            )
        with (self.root / "import.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Another import is running; this file will be retried") from exc
            if _stored is not None:
                return self._process(
                    _stored["id"],
                    path,
                    _stored["size"],
                    _stored["filename"],
                    retry=True,
                    skip_images=_stored["report"].get("skip_images", True),
                )
            skip_images = path.is_relative_to(self.settings.inbox)
            with self._input(path) as source_fd:
                if skip_images:
                    check_image(str(path.relative_to(self.settings.inbox)), source_fd)
                signature = self.stat_signature(os.fstat(source_fd))
                if not retry:
                    with self.db.connect() as c:
                        receipt = c.execute(
                            "SELECT import_id FROM import_inputs WHERE path=? AND signature=?",
                            (str(path), signature),
                        ).fetchone()
                    if receipt and (
                        expected_sha256 is None or receipt["import_id"] == expected_sha256
                    ):
                        result = self.store.batch(receipt["import_id"])
                        if (
                            result["status"] in {"complete", "partial", "error", "interrupted"}
                            and (self.originals / result["id"]).is_file()
                        ):
                            result["duplicate"] = True
                            return result
                import_id, original, size = self.preserve(path, source_fd, expected_sha256)
                result = self._process(
                    import_id, original, size, path.name, retry, skip_images=skip_images
                )
                if (
                    self.stat_signature(os.fstat(source_fd)) == signature
                    and self.signature(path) == signature
                ):
                    with self.db.connect() as c:
                        c.execute(
                            "INSERT INTO import_inputs VALUES (?,?,?) ON CONFLICT(path) DO UPDATE SET signature=excluded.signature,import_id=excluded.import_id",
                            (str(path), signature, import_id),
                        )
                self.progress = {}
                return result

    def _process(self, import_id, original, size, filename, retry=False, *, skip_images=False):
        with self.db.connect() as c:
            existing = c.execute("SELECT status FROM imports WHERE id=?", (import_id,)).fetchone()
            if (
                existing
                and existing["status"] in {"complete", "partial", "error", "interrupted"}
                and not retry
            ):
                result = self.store.batch(import_id)
                result["duplicate"] = True
                return result
            suggestions = InboxSuggestions.start(c)
            now = utc_now()
            c.execute(
                """INSERT INTO imports(id,filename,blob_path,size,status,created_at,updated_at) VALUES (?,?,?,?,'processing',?,?)
                    ON CONFLICT(id) DO UPDATE SET status='processing',blob_path=excluded.blob_path,updated_at=excluded.updated_at""",
                (import_id, filename, str(original), size, now, now),
            )
        report = {
            "skip_images": skip_images,
            "records": 0,
            "new_records": 0,
            "duplicates": 0,
            "categories": {},
            "view_errors": [],
            "original_preserved": True,
            "index": "lexical; embeddings optional",
        }
        try:
            private = self.exclusions()
            report["file_metadata"] = inspect_file(original, filename, private=private)
            with tempfile.TemporaryDirectory(prefix=".stage-", dir=self.root) as temporary:

                def progress(info):
                    if self.cancel.is_set():
                        raise InterruptedError(
                            "Import stopped; retry resumes without duplicate records"
                        )
                    self.progress = {"filename": filename, **info}

                with self.db.connect() as reader:
                    reuse = (
                        ArchiveReuse(reader, filename, skip_images, private)
                        if filename.lower().endswith(".zip")
                        else None
                    )
                    spool, parsed = stage(
                        original,
                        filename,
                        Path(temporary),
                        progress,
                        skip_images=skip_images,
                        private=private,
                        reuse=reuse,
                    )
                report.update(parsed)
                report["records"] = 0
                for batch in batches(spool):
                    if self.cancel.is_set():
                        raise InterruptedError(
                            "Import stopped; retry resumes without duplicate records"
                        )
                    result = self._commit(
                        import_id, batch, parsed["entries"], [], [], reuse, suggestions
                    )
                    del batch  # Release this batch before the reader assembles the next one.
                    for key in ("records", "new_records", "duplicates"):
                        report[key] += result[key]
                    categories = Counter(report["categories"])
                    categories.update(result["categories"])
                    report["categories"] = dict(categories)
                    report["view_errors"] = (report["view_errors"] + result["view_errors"])[:10]
                    report["phase"] = "indexing"
                    self.progress = {
                        "filename": filename,
                        "phase": "indexing",
                        "records": report["records"],
                        "total_records": parsed["records"],
                    }
                    self._report(import_id, "processing", report)
            # Proposals never become memory without an explicit review transaction.
            report["proposals_created"] = self.store.propose_for_identity(import_id=import_id)
            report["phase"] = "finished"
            self._report(
                import_id,
                "partial"
                if report["errors"] or report["warnings"] or report["view_errors"]
                else "complete",
                report,
                reuse,
                suggestions,
            )
        except Exception as exc:
            report["error"] = str(exc)[:1000]
            report["phase"] = "interrupted" if isinstance(exc, InterruptedError) else "failed"
            self._report(
                import_id, "interrupted" if isinstance(exc, InterruptedError) else "error", report
            )
        finally:
            self.progress = {}
        return self.store.batch(import_id)

    def embed(self, provider):
        """Optional resumable semantic index. Serialize model use with chat turns."""
        with open(str(self.settings.database) + ".agent.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(
                    "JARVIS is using a model; try again when the current task finishes"
                ) from exc
            model = self.settings.embed_model
            count = after = 0
            while rows := pending_embeddings(self.db, model, after, 16, imports_only=True):
                if not after:
                    release_idle(self.settings.database)
                vectors = provider.embed(model, [r["text"] for r in rows])
                count += store_embeddings(self.db, model, rows, vectors)
                after = rows[-1]["id"]
            return {"embedded_chunks": count, "model": model}

    def retry(self, import_id):
        batch = self.store.batch(import_id)
        return self.import_path(self.originals / batch["id"], retry=True, _stored=batch)

    def recover_interrupted(self):
        """Mark crashed imports for review without racing another importer."""
        with (self.root / "import.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            with self.db.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                rows = connection.execute(
                    "SELECT id,report FROM imports WHERE status='processing'"
                ).fetchall()
                for row in rows:
                    report = json.loads(row["report"])
                    report.update(
                        phase="interrupted",
                        error="Interrupted by shutdown; retry from the retained original. Existing records are deduplicated.",
                    )
                    connection.execute(
                        "UPDATE imports SET status='interrupted',report=?,updated_at=? WHERE id=?",
                        (json.dumps(report), utc_now(), row["id"]),
                    )
                return len(rows)

    def _commit(self, import_id, records, entries, warnings, errors, reuse=None, suggestions=None):
        new = 0
        duplicate = 0
        categories = Counter()
        views = {}
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            for record, member in records:
                record_id = record.id
                categories[f"{record.platform}/{record.kind}"] += 1
                existing = c.execute(
                    "SELECT id FROM import_records WHERE id=?", (record_id,)
                ).fetchone()
                if existing:
                    duplicate += 1
                else:
                    new += 1
                    text = f"Title: {record.title}\nPlatform: {record.platform}\nKind: {record.kind}\nAuthor: {record.author}\nRole: {record.role}\nTime: {record.occurred_at or 'unknown'}\n\n{record.content}"
                    cursor = c.execute(
                        "INSERT INTO documents(path,sha256,mime_type,ingested_at) VALUES (?,?,?,?)",
                        (
                            f"import://{record.platform}/{record_id}",
                            hashlib.sha256(text.encode()).hexdigest(),
                            "text/plain",
                            utc_now(),
                        ),
                    )
                    document_id = cursor.lastrowid
                    c.execute(
                        """INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,occurred_at,content,metadata,document_id,created_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            record_id,
                            record.platform,
                            record.kind,
                            record.native_id,
                            record.thread_id,
                            record.title,
                            record.author,
                            record.role,
                            record.occurred_at,
                            record.content,
                            json.dumps(record.metadata),
                            document_id,
                            utc_now(),
                        ),
                    )
                    if suggestions is not None:
                        suggestions.consider(c, record, record_id)
                    c.executemany(
                        "INSERT INTO chunks(document_id,ordinal,start_line,end_line,text) VALUES (?,?,?,?,?)",
                        (
                            (
                                document_id,
                                ch["ordinal"],
                                ch["start_line"],
                                ch["end_line"],
                                ch["text"],
                            )
                            for ch in iter_chunks(text)
                        ),
                    )
                origin = c.execute(
                    "INSERT OR IGNORE INTO record_origins(import_id,record_id,member,locator) VALUES (?,?,?,?)",
                    (import_id, record_id, member, record.locator),
                )
                if reuse:
                    reuse.linked(member, origin)
                # A repeated sighting still receives its own origin above.
                views.setdefault((record.platform, record.kind), {}).setdefault(record_id, record)
            c.execute(
                "INSERT INTO import_events(import_id,action,detail,created_at) VALUES (?,?,?,?)",
                (
                    import_id,
                    "indexed",
                    json.dumps({"new": new, "duplicates": duplicate}),
                    utc_now(),
                ),
            )
        # Views are disposable; the database and retained originals are authoritative.
        view_errors = self._write_views(views)
        return {
            "entries": entries,
            "records": len(records),
            "new_records": new,
            "duplicates": duplicate,
            "categories": dict(categories),
            "warnings": warnings,
            "errors": errors,
            "view_errors": view_errors[:10],
            "original_preserved": True,
            "index": "lexical; embeddings optional",
        }

    def _write_views(self, views):
        """Create private mirrors once per record, reusing each safe directory per batch."""
        errors = []
        workspace = Workspace(self.root)
        for (platform, kind), records in views.items():
            try:
                folder = self.organized.relative_to(self.root)
                for part in (platform, kind):
                    if not part or part in {".", ".."} or "/" in part or "\x00" in part:
                        raise PermissionError("Invalid view directory")
                    with workspace.opened(str(folder), os.O_RDONLY | os.O_DIRECTORY) as fd:
                        try:
                            os.mkdir(part, mode=0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                    folder /= part
                with workspace.opened(str(folder), os.O_RDONLY | os.O_DIRECTORY) as fd:
                    for key, record in records.items():
                        try:
                            self._write_view(fd, key, record)
                        except OSError as exc:
                            if len(errors) < 10:
                                errors.append(str(exc))
            except OSError as exc:
                if len(errors) < 10:
                    errors.append(str(exc))
        return errors

    @staticmethod
    def _write_view(fd, key, record):
        # Exclusive creation prevents overwriting an existing view or following
        # a link. Set permissions at creation, never chmod a subsequently reused path.
        name = key + ".md"
        try:
            output = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
        except FileExistsError:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("Unsafe record view") from None
            return
        with os.fdopen(output, "w", encoding="utf-8") as stream:
            stream.write(
                f"# {record.title}\n\nRecord: {key}\nAuthor: {record.author}\nTime: {record.occurred_at or 'unknown'}\n\n{record.content}\n"
            )

    def _report(self, import_id, status, report, reuse=None, suggestions=None):
        with self.db.connect() as c:
            if suggestions is not None and status == "complete":
                c.execute("BEGIN IMMEDIATE")
                report["memory_preview"] = suggestions.enqueue(c, import_id)
            c.execute(
                "UPDATE imports SET status=?,report=?,updated_at=? WHERE id=?",
                (status, json.dumps(report), utc_now(), import_id),
            )
            if reuse and status == "complete":
                reuse.publish(c, import_id)

    def eligible_paths(self):
        """Enumerate regular inbox inputs without following links or mount boundaries."""
        private = self.exclusions()
        pending = [Path(".")]
        while pending:
            directory = pending.pop()
            try:
                with (
                    self.inbox_files.opened(str(directory), os.O_RDONLY | os.O_DIRECTORY) as fd,
                    os.scandir(fd) as entries,
                ):
                    device = os.fstat(fd).st_dev
                    for entry in entries:
                        if not visible(entry.name):
                            continue
                        try:
                            if image_name(entry.name) and not entry.is_dir(follow_symlinks=False):
                                continue
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if info.st_dev != device:
                            continue
                        path = directory / entry.name
                        is_dir = stat.S_ISDIR(info.st_mode)
                        if (str(path) + ("/" if is_dir else "")).startswith(private):
                            continue
                        if is_dir:
                            # Prune entire Meta photo trees before visiting any child entries.
                            if not instagram_image_path(str(path) + "/"):
                                pending.append(path)
                        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                            if not ignored_image(self.inbox_files, str(path), info):
                                yield self.settings.inbox / path, info
            except (FileNotFoundError, NotADirectoryError, PermissionError):
                continue

    def scan(self):
        results = []
        for path, _ in self.eligible_paths():
            try:
                results.append(self.import_path(path))
            except (ValueError, OSError) as exc:
                results.append({"filename": path.name, "status": "error", "error": str(exc)})
        return results


class InboxWatcher:
    def __init__(self, service: ImportService, interval=None):
        self.service = service
        self.interval = interval
        self.poll_seconds = 3
        self.stop = threading.Event()
        self.seen = {}
        self.retry_after = {}
        self.error = None
        self.thread = None
        self.paused = lambda: False
        self.auto_sort_scope = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, daemon=True, name="jarvis-inbox")
            self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                self.poll()
            except Exception as exc:
                self.error = str(exc)[:500]
            # Reuse the last good setting. A second unguarded DB read here could
            # terminate the watcher during a transient failure or shutdown.
            self.stop.wait(self.interval or self.poll_seconds)

    def model_busy(self):
        # Probe, then release immediately. Archive processing never owns the call's lock.
        with open(str(self.service.settings.database) + ".agent.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def poll(self):
        if self.paused() or self.model_busy():
            return
        current = set()
        organizer = InboxOrganizer(self.service)
        limits = organizer.limits()
        self.poll_seconds = limits["poll_seconds"]
        scope = limits["auto_sort_scope"] if limits["auto_sort"] else None
        if scope == "all" and self.auto_sort_scope != scope:
            # Already ingested paths need a pass when the user includes the backlog.
            self.seen.clear()
            self.retry_after.clear()
        self.auto_sort_scope = scope
        remaining = limits["files_per_poll"]
        for path, info in self.service.eligible_paths():
            if self.paused() or self.stop.is_set():
                return
            current.add(path)
            signature = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            previous = self.seen.get(path)
            if not previous or previous[0] != signature:
                self.seen[path] = (signature, False)
                self.retry_after.pop(path, None)
            elif (
                remaining and not previous[1] and self.retry_after.get(path, 0) <= time.monotonic()
            ):
                if self.model_busy():
                    return
                remaining -= 1
                try:
                    result = self.service.import_path(path)
                    if limits["auto_sort"] and result["status"] in {"complete", "partial"}:
                        if self.model_busy():
                            return
                        organizer.auto_move(
                            str(path.relative_to(self.service.settings.inbox)), result["id"]
                        )
                    self.seen[path] = (signature, True)
                    self.retry_after.pop(path, None)
                    self.error = None
                except Exception as exc:
                    self.error = f"{path.name}: {exc}"[:500]
                    self.retry_after[path] = time.monotonic() + 30
        self.retry_after = {p: t for p, t in self.retry_after.items() if p in current}
        self.seen = {p: v for p, v in self.seen.items() if p in current}
