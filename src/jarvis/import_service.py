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
from functools import partial
from itertools import islice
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


class _InputChanged(ValueError):
    """The discovered file needs another pair of stable observations."""


class _PollDeferred(Exception):
    """Keep pending watcher state intact when a scan or move is deferred."""


def _retained_fingerprint(signature):
    # Bind the previous SHA-256 verification to one observed regular file
    # without including its device, inode or timestamps in the visible report.
    return hashlib.sha256(signature.encode("ascii")).hexdigest()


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
    def _input(self, path, *, metadata_only=False):
        flags = os.O_PATH if metadata_only else os.O_RDONLY | os.O_NONBLOCK
        if path.is_relative_to(self.settings.inbox):
            name = relative(str(path.relative_to(self.settings.inbox)))
            if name.startswith(self.exclusions()):
                raise ValueError("Private inbox content is excluded")
            with self.inbox_files.opened(name, flags) as fd:
                yield fd
        else:
            fd = os.open(path, flags | os.O_NOFOLLOW)
            try:
                yield fd
            finally:
                os.close(fd)

    def _hash_stream(self, source, size, filename, *, destination=None):
        """Check cancellation and enforce the observed size for copies and rechecks."""
        digest = hashlib.sha256()
        total = 0
        next_update = 0
        phase = "preserving original" if destination is not None else "verifying content"
        block = memoryview(bytearray(min(1024**2, size + 1)))
        while True:
            if self.cancel.is_set():
                raise InterruptedError("Import stopped; original input remains unchanged")
            n = source.readinto(block)
            if not n:
                break
            total += n
            if total > size:
                raise ValueError("File changed during import; wait for the download to finish")
            digest.update(block[:n])
            if destination is not None:
                destination.write(block[:n])
            now = time.monotonic()
            if now >= next_update:
                self.progress = {
                    "filename": filename,
                    "phase": phase,
                    "bytes": total,
                    "size": size,
                }
                next_update = now + 1
        if total != size:
            raise ValueError("File changed during import; wait for the download to finish")
        return digest.hexdigest()

    @contextmanager
    def _open_original(self, path, size, expected_signature=None):
        """Keep the same file pinned across all reads, even if the name is replaced."""
        with Workspace(self.root).opened(str(path.relative_to(self.root))) as fd:
            info = os.fstat(fd)
            signature = self.stat_signature(info)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size != size
                or (expected_signature is not None and signature != expected_signature)
            ):
                raise ValueError("Original storage is inconsistent")
            yield fd, signature
            if self.signature(path) != signature:
                raise ValueError("Original storage changed during import")

    def _verify_original(self, path, digest, size, filename):
        """Do not associate altered bytes with an existing import ID."""
        with self._open_original(path, size) as (fd, signature):
            with os.fdopen(fd, "rb", closefd=False) as stored:
                actual = self._hash_stream(stored, size, filename)
            if actual != digest:
                raise ValueError("Original storage is inconsistent")
            return signature

    def _remember_verified(self, result, signature):
        """Refresh only a restored or reverified copy, without changing import history."""
        fingerprint = _retained_fingerprint(signature)
        if result["report"].get("retained_fingerprint") == fingerprint:
            return
        with self.db.connect() as c:
            c.execute(
                "UPDATE imports SET report=json_set(report,'$.retained_fingerprint',?) WHERE id=?",
                (fingerprint, result["id"]),
            )
        result["report"]["retained_fingerprint"] = fingerprint

    def preserve(self, path: Path, source_fd, expected_sha256=None, *, expected_signature=None):
        temp = None
        try:
            before = os.fstat(source_fd)
            if expected_signature is not None and self.stat_signature(before) != expected_signature:
                raise _InputChanged("File changed before import")
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Import requires a regular file, not a link or device")
            size = before.st_size
            if size > self.settings.import_max_mb * 1024**2:
                raise ValueError(f"Import exceeds {self.settings.import_max_mb} MiB")
            # Check repeated content before allocating another archive-sized temporary.
            with self.db.connect() as c:
                same_size = c.execute(
                    "SELECT 1 FROM imports WHERE size=? LIMIT 1", (size,)
                ).fetchone()
            if same_size or expected_sha256:
                with Path(f"/proc/self/fd/{source_fd}").open("rb") as src:
                    digest = self._hash_stream(src, size, path.name)
                if expected_sha256 and digest != expected_sha256:
                    raise ValueError("File changed since the preview")
                target = self.originals / digest
                if target.exists():
                    signature = self._verify_original(target, digest, size, path.name)
                    if self.stat_signature(os.fstat(source_fd)) != self.stat_signature(before):
                        raise ValueError("File changed during duplicate checking")
                    return digest, target, size, signature
            if shutil.disk_usage(self.originals).free < size + 256 * 1024**2:
                raise ValueError("Not enough free storage to preserve this original")
            # _input owns source_fd, including when opening the temporary file fails.
            with (
                os.fdopen(source_fd, "rb", closefd=False) as src,
                tempfile.NamedTemporaryFile(
                    dir=self.originals, prefix=".incoming-", delete=False
                ) as dst,
            ):
                temp = Path(dst.name)
                key = self._hash_stream(src, size, path.name, destination=dst)
                if self.stat_signature(os.fstat(source_fd)) != self.stat_signature(before):
                    raise ValueError(
                        "File changed while being copied; wait for the download to finish"
                    )
                dst.flush()
                os.fchmod(dst.fileno(), 0o400)
                os.fsync(dst.fileno())
                if expected_sha256 and key != expected_sha256:
                    raise ValueError("File changed since the preview")
                target = self.originals / key
                try:
                    os.link(temp, target)
                except FileExistsError:
                    signature = self._verify_original(target, key, size, path.name)
                else:
                    # Unlinking the temporary name updates ctime. Capture the final
                    # identity from the descriptor we wrote, never the target name.
                    temp.unlink()
                    temp = None
                    signature = self.stat_signature(os.fstat(dst.fileno()))
                return key, target, size, signature
        finally:
            self.progress = {}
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

    def _confirm_input(self, path, source_fd, signature):
        # A downloader can replace the name while the pinned input (or even
        # its parent directory) remains open. Never claim the old import
        # describes the replacement. Check the name under the same path policy.
        changed = "File changed during import. Wait for a stable file and preview it again."
        if self.stat_signature(os.fstat(source_fd)) != signature:
            raise _InputChanged(changed)
        try:
            with self._input(path, metadata_only=True) as current:
                if self.stat_signature(os.fstat(current)) != signature:
                    raise _InputChanged(changed)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise _InputChanged(changed) from exc

    def import_path(
        self,
        path: Path,
        retry=False,
        *,
        _stored=None,
        expected_sha256=None,
        expected_signature=None,
    ):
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
                try:
                    verified_signature = self._verify_original(
                        path, _stored["id"], _stored["size"], _stored["filename"]
                    )
                finally:
                    self.progress = {}
                result = self._process(
                    _stored["id"],
                    path,
                    _stored["size"],
                    _stored["filename"],
                    retry=True,
                    skip_images=_stored["report"].get("skip_images", True),
                    verified_signature=verified_signature,
                )
                if result["status"] in {"complete", "partial"}:
                    self._finish_pending(_stored["id"], restore=True)
                return result
            skip_images = path.is_relative_to(self.settings.inbox)
            with self._input(path) as source_fd:
                signature = self.stat_signature(os.fstat(source_fd))
                if expected_signature is not None and signature != expected_signature:
                    raise _InputChanged("File changed before import")
                if skip_images:
                    check_image(str(path.relative_to(self.settings.inbox)), source_fd)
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
                        if result["status"] in {"complete", "partial", "error", "interrupted"}:
                            try:
                                original = self.originals / result["id"]
                                with self._open_original(original, result["size"]) as (_, saved):
                                    proof = result["report"].get("retained_fingerprint")
                                    # Legacy receipts retain their original size check.
                                    # Only a changed, previously verified copy needs hashing.
                                    if proof is not None and proof != _retained_fingerprint(saved):
                                        try:
                                            self._verify_original(
                                                original, result["id"], result["size"], path.name
                                            )
                                        finally:
                                            self.progress = {}
                                self._confirm_input(path, source_fd, signature)
                                if proof is not None:
                                    self._remember_verified(result, saved)
                                result["duplicate"] = True
                                return result
                            except FileNotFoundError:
                                pass  # Recreate a missing original from the inbox.
                import_id, original, size, verified_signature = self.preserve(
                    path, source_fd, expected_sha256, expected_signature=signature
                )
                if skip_images:
                    self._confirm_input(path, source_fd, signature)
                result = self._process(
                    import_id,
                    original,
                    size,
                    path.name,
                    retry,
                    skip_images=skip_images,
                    verified_signature=verified_signature,
                    pending=(str(path), signature) if skip_images else None,
                )
                self._confirm_input(path, source_fd, signature)
                with self.db.connect() as c:
                    c.execute(
                        "INSERT INTO import_inputs VALUES (?,?,?) ON CONFLICT(path) DO UPDATE SET signature=excluded.signature,import_id=excluded.import_id",
                        (str(path), signature, import_id),
                    )
                if not result.get("duplicate"):
                    self._finish_pending(import_id)
                self.progress = {}
                return result

    def _ensure_pending(self, c):
        c.execute(
            "CREATE TABLE IF NOT EXISTS import_pending ("
            "import_id TEXT PRIMARY KEY REFERENCES imports(id) ON DELETE CASCADE, "
            "inbox_path TEXT, signature TEXT, "
            "stage_name TEXT, stage_dev INTEGER, stage_ino INTEGER)"
        )

    def _remember_stage(self, import_id):
        """Create a private staging directory, register its identity, return it as context manager."""
        temporary = tempfile.TemporaryDirectory(prefix=".stage-", dir=self.root)
        try:
            st = os.stat(temporary.name)
            stage_name = os.path.basename(temporary.name)
            stage_dev = st.st_dev
            stage_ino = st.st_ino
            with self.db.connect() as c:
                self._ensure_pending(c)
                c.execute(
                    "INSERT INTO import_pending "
                    "(import_id, stage_name, stage_dev, stage_ino) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(import_id) DO UPDATE SET "
                    "stage_name = excluded.stage_name, "
                    "stage_dev = excluded.stage_dev, "
                    "stage_ino = excluded.stage_ino",
                    (import_id, stage_name, stage_dev, stage_ino),
                )
        except BaseException:
            temporary.cleanup()
            raise
        return temporary

    def _finish_pending(self, import_id, *, restore=False):
        with self.db.connect() as c:
            self._ensure_pending(c)
            row = c.execute(
                "SELECT inbox_path, signature FROM import_pending WHERE import_id = ?",
                (import_id,),
            ).fetchone()
            if row is None:
                return
            inbox_path_str = row["inbox_path"]
            signature = row["signature"]
            if restore and inbox_path_str:
                path = Path(inbox_path_str)
                if path.is_absolute():
                    try:
                        relative = path.relative_to(self.settings.inbox)
                    except ValueError:
                        relative = None
                    if relative is not None:
                        try:
                            with self._input(path) as fd:
                                check_image(str(relative), fd)
                                self._confirm_input(path, fd, signature)
                                c.execute(
                                    "INSERT INTO import_inputs "
                                    "(path, signature, import_id) VALUES (?, ?, ?) "
                                    "ON CONFLICT(path) DO UPDATE SET "
                                    "signature = excluded.signature, "
                                    "import_id = excluded.import_id",
                                    (str(path), signature, import_id),
                                )
                        except (ValueError, OSError):
                            pass
            c.execute(
                "DELETE FROM import_pending WHERE import_id = ?",
                (import_id,),
            )

    def _cleanup_stage(self, connection, import_id):
        self._ensure_pending(connection)
        row = connection.execute(
            "SELECT stage_name, stage_dev, stage_ino FROM import_pending WHERE import_id = ?",
            (import_id,),
        ).fetchone()
        if row is None:
            return
        name, dev, ino = row["stage_name"], row["stage_dev"], row["stage_ino"]
        if not isinstance(name, str) or not name:
            return
        if "/" in name or name in (".", "..") or not name.startswith(".stage-"):
            return
        stage = self.root / name
        try:
            fd = os.open(str(stage), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if st.st_dev != dev or st.st_ino != ino:
                return
            if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                return
            try:
                entries = os.listdir(fd)
            except OSError:
                return
            if entries not in ([], ["records.jsonl"]):
                return
            for entry in entries:
                try:
                    est = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISREG(est.st_mode) and est.st_nlink == 1:
                        os.unlink(entry, dir_fd=fd)
                except OSError:
                    pass
            try:
                lst = os.stat(str(stage), follow_symlinks=False)
                if lst.st_dev == dev and lst.st_ino == ino:
                    os.rmdir(str(stage))
            except OSError:
                pass
        finally:
            os.close(fd)

    def _process(
        self,
        import_id,
        original,
        size,
        filename,
        retry=False,
        *,
        skip_images=False,
        verified_signature=None,
        pending=None,
    ):
        with self.db.connect() as c:
            existing = c.execute("SELECT status FROM imports WHERE id=?", (import_id,)).fetchone()
            if (
                existing
                and existing["status"] in {"complete", "partial", "error", "interrupted"}
                and not retry
            ):
                result = self.store.batch(import_id)
                if verified_signature is not None:
                    with self._open_original(original, size, verified_signature):
                        self._remember_verified(result, verified_signature)
                result["duplicate"] = True
                return result
            suggestions = InboxSuggestions.start(c)
            now = utc_now()
            c.execute(
                """INSERT INTO imports(id,filename,blob_path,size,status,created_at,updated_at) VALUES (?,?,?,?,'processing',?,?)
                    ON CONFLICT(id) DO UPDATE SET status='processing',blob_path=excluded.blob_path,updated_at=excluded.updated_at""",
                (import_id, filename, str(original), size, now, now),
            )
            if pending is not None:
                self._ensure_pending(c)
                c.execute(
                    """INSERT INTO import_pending(import_id,inbox_path,signature)
                       VALUES (?,?,?)
                       ON CONFLICT(import_id) DO UPDATE SET
                           inbox_path=excluded.inbox_path,
                           signature=excluded.signature""",
                    (import_id, pending[0], pending[1]),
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
        if verified_signature is not None:
            report["retained_fingerprint"] = _retained_fingerprint(verified_signature)
        try:
            private = self.exclusions()
            with self._remember_stage(import_id) as temporary:

                def progress(info):
                    if self.cancel.is_set():
                        raise InterruptedError(
                            "Import stopped; retry resumes without duplicate records"
                        )
                    self.progress = {"filename": filename, **info}

                with (
                    self._open_original(original, size, verified_signature) as (fd, _),
                    self.db.connect() as reader,
                ):
                    source = Path(f"/proc/self/fd/{fd}")
                    report["file_metadata"] = inspect_file(source, filename, private=private)
                    reuse = (
                        ArchiveReuse(reader, filename, skip_images, private)
                        if filename.lower().endswith(".zip")
                        else None
                    )
                    spool, parsed = stage(
                        source,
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
                    self._cleanup_stage(connection, row["id"])
                    report = json.loads(row["report"])
                    report.update(
                        phase="interrupted",
                        error="Interrupted by shutdown; retry from the retained original. Existing records are deduplicated.",
                    )
                    connection.execute(
                        "UPDATE imports SET status='interrupted',report=?,updated_at=? WHERE id=?",
                        (json.dumps(report), utc_now(), row["id"]),
                    )
                self._ensure_pending(connection)
                pending = connection.execute(
                    "SELECT p.import_id FROM import_pending p JOIN imports i ON i.id=p.import_id WHERE i.status IN ('complete','partial')"
                ).fetchall()
            for item in pending:
                self._finish_pending(item["import_id"], restore=True)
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

    def eligible_paths(self, *, checkpoint=None):
        """Enumerate regular inbox inputs without following links or mount boundaries."""
        private = self.exclusions()
        pending = [Path(".")]
        while pending:
            if checkpoint:
                checkpoint()
            directory = pending.pop()
            try:
                with (
                    self.inbox_files.opened(str(directory), os.O_RDONLY | os.O_DIRECTORY) as fd,
                    os.scandir(fd) as entries,
                ):
                    device = os.fstat(fd).st_dev
                    for entry in entries:
                        if checkpoint:
                            checkpoint()
                        if not visible(entry.name):
                            continue
                        try:
                            if image_name(entry.name) and not entry.is_dir(follow_symlinks=False):
                                continue
                            info = entry.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        path = directory / entry.name
                        if not self.inbox_files.same_mount_entry(path, info, device):
                            continue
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

    def _defer(self):
        return self.stop.is_set() or self.paused() or self.model_busy()

    def _guard_move(self, expected_signature, info=None):
        if self._defer():
            raise _PollDeferred
        if info is not None and self.service.stat_signature(info) != expected_signature:
            raise _InputChanged("File changed before automatic move")

    def poll(self):
        try:
            self._poll()
        except _PollDeferred:
            # A partial walk says nothing about paths we have not visited yet.
            return

    def _resume_receipts(self, entries, scope, checkpoint):
        """Restore unchanged receipts after restart without consuming import slots."""
        pending = {}
        baseline = {}
        for path, _ in entries:
            previous = self.seen.get(path)
            if not previous or previous[1] or path in self.retry_after:
                continue
            if scope and path.relative_to(self.service.settings.inbox).parts[0] != "Sorted":
                if scope != "new":
                    continue
                # Only paths present when new-arrivals sorting was enabled
                # are exempt from a pending move. Content hashes are not enough.
                baseline[InboxOrganizer._baseline_key(path)] = str(path)
            pending[str(path)] = path
        if not pending:
            return
        with self.service.db.connect() as connection:
            if baseline:
                slots = ",".join("?" for _ in baseline)
                keys = connection.execute(
                    f"SELECT name FROM app_settings WHERE name IN ({slots})", tuple(baseline)
                )
                # Leave any potential move to the guarded import and sort path,
                # including files already ingested before an interrupted move.
                for key in baseline.keys() - {row["name"] for row in keys}:
                    pending.pop(baseline[key])
                if not pending:
                    return
            slots = ",".join("?" for _ in pending)
            receipts = connection.execute(
                f"""SELECT i.path,i.signature,b.id,b.size,
                       json_extract(b.report,'$.retained_fingerprint') AS proof
                    FROM import_inputs i JOIN imports b ON b.id=i.import_id
                    WHERE i.path IN ({slots}) AND b.status IN ('complete','partial')""",
                tuple(pending),
            ).fetchall()
        for receipt in receipts:
            checkpoint()
            path = pending[receipt["path"]]
            signature = self.seen[path][0]
            if receipt["signature"] != json.dumps(signature):
                continue
            try:
                original = self.service.originals / receipt["id"]
                with self.service._open_original(original, receipt["size"]) as (_, saved):
                    if receipt["proof"] is not None and receipt["proof"] != _retained_fingerprint(
                        saved
                    ):
                        continue  # Verification uses a normal import slot, never the resume pass.
            except (OSError, ValueError):
                continue  # The normal importer restores missing originals or reports damage.
            self.seen[path] = (signature, True)

    def _poll(self):
        if self._defer():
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
        # paused() opens SQLite. Check it periodically on long directory walks,
        # and immediately before every import or automatic move.
        next_check = time.monotonic() + 0.5

        def checkpoint():
            nonlocal next_check
            if self.stop.is_set():
                raise _PollDeferred
            now = time.monotonic()
            if now >= next_check:
                if self._defer():
                    raise _PollDeferred
                next_check = now + 0.5

        def walk():
            inputs = iter(self.service.eligible_paths(checkpoint=checkpoint))
            # Bound the SQLite lookup, close its reader before any import, and
            # keep discovering new paths after this poll's budget runs out.
            while remaining and (entries := list(islice(inputs, 128))):
                self._resume_receipts(entries, scope, checkpoint)
                yield from entries
            yield from inputs

        for path, info in walk():
            current.add(path)
            signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            previous = self.seen.get(path)
            if not previous or previous[0] != signature:
                self.seen[path] = (signature, False)
                self.retry_after.pop(path, None)
            elif (
                remaining and not previous[1] and self.retry_after.get(path, 0) <= time.monotonic()
            ):
                if self._defer():
                    return
                remaining -= 1
                try:
                    expected = self.service.stat_signature(info)
                    result = self.service.import_path(path, expected_signature=expected)
                    if limits["auto_sort"] and result["status"] in {"complete", "partial"}:
                        if self._defer():
                            return
                        organizer.auto_move(
                            str(path.relative_to(self.service.settings.inbox)),
                            result["id"],
                            guard=partial(self._guard_move, expected),
                        )
                    self.seen[path] = (signature, True)
                    self.retry_after.pop(path, None)
                    self.error = None
                except _PollDeferred:
                    return
                except _InputChanged:
                    # A replacement must pass its own two stable polls.
                    self.seen.pop(path, None)
                    self.retry_after.pop(path, None)
                except Exception as exc:
                    self.error = f"{path.name}: {exc}"[:500]
                    self.retry_after[path] = time.monotonic() + 30
        self.retry_after = {p: t for p, t in self.retry_after.items() if p in current}
        self.seen = {p: v for p, v in self.seen.items() if p in current}
