"""Page extraction queue, previews and explicit publication into shared evidence."""

import base64
import hashlib
import json
import re
import tempfile
from pathlib import Path

from .archive_privacy import private_prefixes
from .database import utc_now
from .evidence import identifier
from .import_store import ImportStore
from .importers.formats import Record, digest
from .ingestion import iter_chunks
from .ocr_engine import MAX_TEXT, SUFFIXES, OcrEngine
from .ocr_sources import copy_source


def _visibility(c):
    """Filter before pagination or loading a preview. Any private origin protects the record."""
    prefixes = private_prefixes(c)
    if not prefixes:
        return "1", ()
    # instr treats underscores, percent signs, case and Unicode literally.
    return (
        "NOT EXISTS (SELECT 1 FROM record_origins o JOIN json_each(?) prefix "
        "ON instr(o.member,prefix.value)=1 WHERE o.record_id=r.id)",
        (json.dumps(prefixes),),
    )


def _visible_page(c, page_id):
    visible, args = _visibility(c)
    return c.execute(
        "SELECT p.* FROM ocr_pages p JOIN import_records r ON r.id=p.parent_record_id "
        f"WHERE p.id=? AND {visible}",
        (page_id, *args),
    ).fetchone()


class OcrService:
    def __init__(self, settings, database):
        self.settings, self.db = settings, database
        self.store = ImportStore(database)
        self.engine = OcrEngine(settings)

    def candidates(self, query="", after=""):
        if (
            not isinstance(query, str)
            or len(query) > 200
            or not isinstance(after, str)
            or (after and not re.fullmatch("[0-9a-f]{64}", after))
        ):
            raise ValueError("Invalid image/document search")
        suffixes = " OR ".join("lower(r.title) LIKE ?" for _ in SUFFIXES)
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self.db.connect() as c:
            visible, args = _visibility(c)
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT r.id,r.title,r.kind,r.platform FROM import_records r WHERE "
                    "((r.platform='files' AND r.kind IN ('media','attachment')) OR (r.platform='documents' AND r.kind='document')) "
                    "AND ("
                    + suffixes
                    + ") AND r.title LIKE ? ESCAPE '\\' AND r.id>? "
                    + f"AND {visible} ORDER BY r.id LIMIT 51",
                    [
                        *("%" + suffix for suffix in sorted(SUFFIXES)),
                        "%" + escaped + "%",
                        after,
                        *args,
                    ],
                )
            ]
        return {"records": rows[:50], "next": rows[49]["id"] if len(rows) > 50 else ""}

    def source(self, record_id, import_id=None, member=None):
        identifier(record_id, "record ID")
        # Also check previously queued jobs, including retries with an explicit original.
        with self.db.connect() as c:
            visible, args = _visibility(c)
            if not c.execute(
                f"SELECT 1 FROM import_records r WHERE r.id=? AND {visible}", (record_id, *args)
            ).fetchone():
                raise ValueError("Imported record not found or excluded from OCR")
        record = self.store.record(record_id)
        if record["kind"] == "ocr_page" or Path(record["title"]).suffix.lower() not in SUFFIXES:
            raise ValueError("Choose a supported image or PDF record")
        origins = record["origins"]
        origin = next(
            (
                o
                for o in origins
                if (import_id is None or o["import_id"] == import_id)
                and (member is None or o["member"] == member)
            ),
            None,
        )
        if origin is None:
            raise ValueError("Original evidence is missing")
        expected = record["metadata"].get("sha256", record["native_id"])
        if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
            raise ValueError("This record has no verifiable file source")
        return record, origin, expected

    def validate(self, scope, options):
        if not isinstance(scope, dict) or set(scope) != {"record_id"}:
            raise ValueError("Choose one imported image or PDF")
        record, origin, _ = self.source(scope["record_id"])
        if not isinstance(options, dict) or set(options) - {
            "first_page",
            "last_page",
            "language",
            "layout",
            "force_ocr",
        }:
            raise ValueError("Invalid extraction options")
        first, last = options.get("first_page", 1), options.get("last_page", 10)
        if (
            type(first) is not int
            or type(last) is not int
            or not 1 <= first <= last <= 1000
            or last - first >= 50
        ):
            raise ValueError("Choose a range of at most 50 pages, between 1 and 1000")
        layout, language = options.get("layout", 3), options.get("language", "eng")
        force = options.get("force_ocr", False)
        if (
            type(layout) is not int
            or layout not in {3, 6}
            or type(force) is not bool
            or not isinstance(language, str)
        ):
            raise ValueError("Invalid OCR language or layout")
        status = self.engine.doctor()
        if not status["available"]:
            raise ValueError(status["detail"])
        if language not in status["languages"]:
            raise ValueError("Choose an installed OCR language")
        return {
            "record_id": record["id"],
            "import_id": origin["import_id"],
            "member": origin["member"],
            "title": record["title"],
        }, {
            "first_page": first,
            "last_page": last,
            "language": language,
            "layout": layout,
            "force_ocr": force,
            "cooldown": 1,
        }

    def step(self, job, cancel):
        scope, options, progress = job["scope"], job["options"], job["progress"]
        record, origin, expected = self.source(
            scope["record_id"], scope["import_id"], scope["member"]
        )
        page = progress.get("next_page", options["first_page"])
        if page > progress.get("range_end", options["last_page"]):
            return True
        page_id = digest(
            [
                "ocr-v1",
                record["id"],
                origin["import_id"],
                origin["member"],
                page,
                options["language"],
                options["layout"],
                options["force_ocr"],
            ]
        )
        with self.db.connect() as c:
            existing = c.execute("SELECT id FROM ocr_pages WHERE id=?", (page_id,)).fetchone()
        if not existing:
            with tempfile.TemporaryDirectory(prefix="jarvis-ocr-") as temp:
                directory = Path(temp)
                source = directory / "source"
                copy_source(
                    self.settings.home / "imports/originals",
                    self.store.batch(origin["import_id"]),
                    origin["member"],
                    expected,
                    source,
                    cancel,
                )
                pages = self.engine.pages(
                    source, Path(record["title"]).suffix.lower(), directory, cancel
                )
                progress["total_pages"] = pages
                progress["range_end"] = min(options["last_page"], pages)
                if page > pages:
                    raise ValueError(
                        f"Source has only {pages} pages; choose an earlier starting page"
                    )
                result = self.engine.extract(
                    source,
                    Path(record["title"]).suffix.lower(),
                    page,
                    options["language"],
                    options["layout"],
                    directory,
                    cancel,
                    force_ocr=options["force_ocr"],
                )
                if cancel.is_set():
                    return False
                with self.db.connect() as c:
                    c.execute("BEGIN IMMEDIATE")
                    if (
                        c.execute(
                            "SELECT status FROM background_jobs WHERE id=?", (job["id"],)
                        ).fetchone()[0]
                        != "running"
                    ):
                        return False
                    now = utc_now()
                    c.execute(
                        """INSERT OR IGNORE INTO ocr_pages
                        (id,job_id,parent_record_id,import_id,member,page,language,layout,method,raw_text,text,confidence,preview,created_at,updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            page_id,
                            job["id"],
                            record["id"],
                            origin["import_id"],
                            origin["member"],
                            page,
                            options["language"],
                            options["layout"],
                            result["method"],
                            result["text"],
                            result["text"],
                            result["confidence"],
                            result["preview"],
                            now,
                            now,
                        ),
                    )
                    self._checkpoint(c, job, page)
        else:
            # Stable page IDs make retries and overlapping requests idempotent.
            if "range_end" not in progress:
                with tempfile.TemporaryDirectory(prefix="jarvis-ocr-") as temp:
                    directory = Path(temp)
                    source = directory / "source"
                    copy_source(
                        self.settings.home / "imports/originals",
                        self.store.batch(origin["import_id"]),
                        origin["member"],
                        expected,
                        source,
                        cancel,
                    )
                    pages = self.engine.pages(
                        source, Path(record["title"]).suffix.lower(), directory, cancel
                    )
                    progress.update(total_pages=pages, range_end=min(options["last_page"], pages))
            with self.db.connect() as c:
                self._checkpoint(c, job, page)
        return page >= progress["range_end"]

    @staticmethod
    def _checkpoint(c, job, page):
        job["progress"].update(
            next_page=page + 1, completed=job["progress"].get("completed", 0) + 1
        )
        c.execute(
            "UPDATE background_jobs SET progress=?,updated_at=? WHERE id=?",
            (json.dumps(job["progress"]), utc_now(), job["id"]),
        )

    def pages(self, parent=None, status="pending", after=""):
        if status not in {"pending", "indexed", "discarded", "withdrawn", "all"} or (
            after and not re.fullmatch("[0-9a-f]{64}", after)
        ):
            raise ValueError("Invalid extraction filter")
        with self.db.connect() as c:
            visible, args = _visibility(c)
            cursor = ("", 0, "")
            if after:
                row = c.execute(
                    "SELECT parent_record_id,page,id FROM ocr_pages WHERE id=?", (after,)
                ).fetchone()
                if row is None:
                    raise ValueError("Page cursor no longer exists; refresh the list")
                cursor = tuple(row)
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT p.id,p.parent_record_id,p.page,p.method,p.status,p.confidence,p.revision,p.record_id,r.title FROM ocr_pages p JOIN import_records r ON r.id=p.parent_record_id "
                    "WHERE (? IS NULL OR p.parent_record_id=?) AND (?='all' OR p.status=?) AND (p.parent_record_id,p.page,p.id)>(?,?,?) "
                    f"AND {visible} ORDER BY p.parent_record_id,p.page,p.id LIMIT 51",
                    (parent, parent, status, status, *cursor, *args),
                )
            ]
        return {"pages": rows[:50], "next": rows[49]["id"] if len(rows) > 50 else ""}

    def page(self, page_id):
        identifier(page_id, "page ID")
        with self.db.connect() as c:
            row = _visible_page(c, page_id)
        if row is None:
            raise ValueError("Extracted page not found")
        result = dict(row)
        result["preview"] = base64.b64encode(result["preview"]).decode()
        result["parent"] = self.store.record(result["parent_record_id"])["title"]
        with self.db.connect() as c:
            result["history"] = [
                dict(r)
                for r in c.execute(
                    "SELECT action,detail,created_at FROM ocr_events WHERE page_id=? ORDER BY id DESC LIMIT 50",
                    (page_id,),
                )
            ]
        return result

    def review(self, page_id, revision, action, text=None):
        identifier(page_id, "page ID")
        if (
            action not in {"save", "publish", "discard", "restore", "withdraw"}
            or type(revision) is not int
        ):
            raise ValueError("Invalid page review")
        if text is not None and (
            not isinstance(text, str) or len(text) > MAX_TEXT or "\x00" in text
        ):
            raise ValueError("Page text must contain at most 50,000 characters")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            # Withdrawing an old publication remains possible without fetching its preview.
            if action == "withdraw":
                row = c.execute(
                    "SELECT revision,status,text,record_id FROM ocr_pages WHERE id=?", (page_id,)
                ).fetchone()
            else:
                row = _visible_page(c, page_id)
            if row is None or row["revision"] != revision:
                raise ValueError("Page changed; reopen it before reviewing")
            allowed = {
                "indexed": {"withdraw"},
                "pending": {"save", "publish", "discard"},
                "withdrawn": {"save", "publish", "discard"},
                "discarded": {"restore"},
            }
            if action not in allowed.get(row["status"], set()):
                raise ValueError(
                    "Withdraw an indexed page before correcting it; only pending or withdrawn previews can be published"
                )
            content = text if text is not None else row["text"]
            if action == "withdraw":
                content = row["text"]
                c.execute(
                    "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true'),'$.withdrawn_at',?) WHERE id=?",
                    (utc_now(), row["record_id"]),
                )
            if action == "publish" and not content.strip():
                raise ValueError("No text to publish; discard this empty page")
            record_id = row["record_id"]
            if action == "publish":
                parent = c.execute(
                    "SELECT * FROM import_records WHERE id=?", (row["parent_record_id"],)
                ).fetchone()
                metadata = json.loads(parent["metadata"])
                metadata = {
                    k: metadata[k] for k in ("repository", "active_branch") if k in metadata
                }
                metadata.update(
                    ocr_page_id=page_id,
                    parent_record_id=parent["id"],
                    page=row["page"],
                    extraction=row["method"],
                    language=row["language"],
                    user_corrected=content != row["raw_text"],
                    ocr_revision=revision,
                )
                record = Record(
                    parent["platform"],
                    "ocr_page",
                    page_id,
                    parent["thread_id"],
                    parent["title"] + f" · page {row['page']}",
                    parent["author"],
                    parent["role"],
                    parent["occurred_at"],
                    content,
                    f"page {row['page']} · {row['method']} · reviewed extraction",
                    metadata,
                )
                record_id, now = record.id, utc_now()
                source_text = f"Title: {record.title}\nExtraction: {row['method']} (reviewed; may contain recognition errors)\n\n{content}"
                document_id = c.execute(
                    "INSERT INTO documents(path,sha256,mime_type,ingested_at) VALUES (?,?,?,?)",
                    (
                        f"import://{record.platform}/{record_id}",
                        hashlib.sha256(source_text.encode()).hexdigest(),
                        "text/plain",
                        now,
                    ),
                ).lastrowid
                c.execute(
                    "INSERT INTO import_records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                        content,
                        json.dumps(metadata),
                        document_id,
                        now,
                    ),
                )
                c.executemany(
                    "INSERT INTO chunks(document_id,ordinal,start_line,end_line,text) VALUES (?,?,?,?,?)",
                    (
                        (document_id, ch["ordinal"], ch["start_line"], ch["end_line"], ch["text"])
                        for ch in iter_chunks(source_text)
                    ),
                )
                c.execute(
                    "INSERT INTO record_origins VALUES (?,?,?,?)",
                    (row["import_id"], record_id, row["member"], record.locator),
                )
                if row["record_id"]:
                    from .projects import ProjectService

                    pins = c.execute(
                        "SELECT project_id FROM project_records WHERE record_id=?",
                        (row["record_id"],),
                    ).fetchall()
                    for pin in pins:
                        c.execute(
                            "INSERT OR IGNORE INTO project_records VALUES (?,?,?)",
                            (pin[0], record_id, now),
                        )
                        c.execute(
                            "DELETE FROM project_records WHERE project_id=? AND record_id=?",
                            (pin[0], row["record_id"]),
                        )
                        ProjectService._event(
                            c,
                            pin[0],
                            "page_corrected",
                            {"before": row["record_id"], "after": record_id},
                        )
            status = {"publish": "indexed", "discard": "discarded", "withdraw": "withdrawn"}.get(
                action, "withdrawn" if row["record_id"] else "pending"
            )
            c.execute(
                "UPDATE ocr_pages SET text=?,status=?,record_id=?,revision=revision+1,updated_at=? WHERE id=?",
                (content, status, record_id, utc_now(), page_id),
            )
            c.execute(
                "INSERT INTO ocr_events(page_id,action,detail,created_at) VALUES (?,?,?,?)",
                (
                    page_id,
                    action,
                    json.dumps(
                        {
                            "before_text": row["text"],
                            "before_status": row["status"],
                            "revision": revision,
                            "before_record_id": row["record_id"],
                            "after_record_id": record_id,
                        }
                    ),
                    utc_now(),
                ),
            )
        return {"ok": True, "record_id": record_id}
