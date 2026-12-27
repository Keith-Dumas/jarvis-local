from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import stat
import struct
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .continuity_schema import CONTINUITY_SCHEMA
from .import_schema import IMPORT_SCALE_SCHEMA, IMPORT_SCHEMA
from .ocr_schema import OCR_SCHEMA
from .project_schema import PROJECT_SCHEMA
from .proposal_schema import PROPOSAL_SCHEMA
from .streaming import Cancelled


def _only_build_calls(group):
    """Check every assistant call against its corresponding deferred result."""
    middle = iter(reversed(group[1:-1]))
    wrote = False
    for item in middle:
        calls = item.get("tool_calls")
        if item["role"] != "assistant" or item["content"] or not calls:
            return False
        for call in calls:
            name = call.get("function", {}).get("name")
            result = next(middle, None)
            if (
                name not in {"list_files", "code_map", "read_file", "write_file", "run_command"}
                or not result
                or result["role"] != "tool"
                or result.get("tool_name") != name
            ):
                return False
            wrote |= name == "write_file"
    return wrote


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


# INTEGER PRIMARY KEY normally reuses a deleted maximum rowid. Remember only
# the greatest deleted IDs, so old links and ratings cannot target new chats.
# Until the first delete the subquery returns NULL and SQLite assigns the ID.
def insert_conversation(connection: sqlite3.Connection, title: str, now: str) -> int:
    cursor = connection.execute(
        """
        INSERT INTO conversations(id, title, created_at, updated_at) VALUES (
            (SELECT 1 + max(CAST(value AS INTEGER), coalesce((SELECT max(id) FROM conversations), 0))
             FROM app_settings WHERE name='chat.deleted_conversation_id'), ?, ?, ?)
        """,
        (title, now, now),
    )
    return int(cursor.lastrowid)


def insert_message(
    connection: sqlite3.Connection,
    conversation_id: int,
    role: str,
    content: str,
    now: str,
    metadata: dict | None = None,
    turn_id: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO messages(id, conversation_id, role, content, created_at, metadata, turn_id)
        VALUES (
            (SELECT 1 + max(CAST(value AS INTEGER), coalesce((SELECT max(id) FROM messages), 0))
             FROM app_settings WHERE name='chat.deleted_message_id'), ?, ?, ?, ?, ?, ?)
        """,
        (conversation_id, role, content, now, json.dumps(metadata or {}), turn_id),
    )
    connection.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id))


def conversation_project(connection: sqlite3.Connection, conversation_id: int) -> dict | None:
    """Read the project in the caller's transaction, including archived projects."""
    row = connection.execute(
        "SELECT p.* FROM projects p JOIN conversation_projects cp ON cp.project_id=p.id "
        "WHERE cp.conversation_id=?",
        (conversation_id,),
    ).fetchone()
    return dict(row) if row else None


CURRENT_MEMORY_SQL = """(source NOT LIKE 'approved_import:%' OR EXISTS(
 SELECT 1 FROM effective_memory_proposals p JOIN import_records r ON r.id=p.record_id
 WHERE p.id=substr(memories.source,17) AND p.status='approved'
 AND p.key=memories.key AND p.value=memories.value
 AND length(p.quote)>0 AND instr(r.content,p.quote)>0
 AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0
 AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0))"""


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'tool', 'system')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding TEXT,
    embedding_model TEXT,
    UNIQUE(document_id, ordinal)
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    content='chunks',
    content_rowid='id',
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text)
    VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text)
    VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL,
    approved INTEGER NOT NULL,
    success INTEGER NOT NULL,
    result_preview TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path) + ".migration.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._migrate()
            # Older releases can read the same database with these optional indexes.
            with self.connect() as connection:
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS import_records_platform_recent "
                    "ON import_records(platform,created_at DESC,id)"
                )
                # The existing records_thread_time index already indexes this date expression.
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS import_records_event_date "
                    "ON import_records(julianday(occurred_at)) WHERE occurred_at IS NOT NULL"
                )
                # Foreign-key checks otherwise scan both tables once per deleted turn.
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS messages_by_turn "
                    "ON messages(turn_id) WHERE turn_id IS NOT NULL"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS audit_by_turn "
                    "ON audit_log(turn_id) WHERE turn_id IS NOT NULL"
                )
        os.chmod(self.path, 0o600)

    def _migrate(self) -> None:
        with self.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 7:
                raise RuntimeError(f"Database schema {version} is newer than this JARVIS release")
            if version == 7:
                return
            if version == 6:
                self.backup(self.path.parent / "backups" / f"schema-6-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript("BEGIN IMMEDIATE;\n" + PROPOSAL_SCHEMA + "\nCOMMIT;")
                except BaseException:
                    connection.rollback()
                    raise
                return
            if version == 5:
                self.backup(self.path.parent / "backups" / f"schema-5-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n" + OCR_SCHEMA + PROPOSAL_SCHEMA + "\nCOMMIT;"
                    )
                except BaseException:
                    connection.rollback()
                    raise
                return
            if version == 4:
                self.backup(self.path.parent / "backups" / f"schema-4-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + PROJECT_SCHEMA
                        + OCR_SCHEMA
                        + PROPOSAL_SCHEMA
                        + "\nCOMMIT;"
                    )
                except BaseException:
                    connection.rollback()
                    raise
                return
            if version == 3:
                self.backup(self.path.parent / "backups" / f"schema-3-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + CONTINUITY_SCHEMA
                        + PROJECT_SCHEMA
                        + OCR_SCHEMA
                        + PROPOSAL_SCHEMA
                        + "\nCOMMIT;"
                    )
                except BaseException:
                    connection.rollback()
                    raise
                return
            if version == 2:
                self.backup(self.path.parent / "backups" / f"schema-2-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + IMPORT_SCALE_SCHEMA
                        + CONTINUITY_SCHEMA
                        + PROJECT_SCHEMA
                        + OCR_SCHEMA
                        + PROPOSAL_SCHEMA
                        + "\nCOMMIT;"
                    )
                except BaseException:
                    connection.rollback()
                    raise
                return
            if version == 1:
                self.backup(self.path.parent / "backups" / f"schema-1-{uuid.uuid4().hex}.sqlite3")
                try:
                    connection.executescript(
                        "BEGIN IMMEDIATE;\n"
                        + IMPORT_SCHEMA
                        + CONTINUITY_SCHEMA
                        + PROJECT_SCHEMA
                        + OCR_SCHEMA
                        + PROPOSAL_SCHEMA
                        + "\nCOMMIT;"
                    )
                except BaseException:
                    connection.rollback()
                    raise
                return
            existing = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            if existing:
                self.backup(self.path.parent / "backups" / f"schema-0-{uuid.uuid4().hex}.sqlite3")
            connection.execute("PRAGMA journal_mode=WAL")
            try:
                connection.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + SCHEMA.replace("PRAGMA journal_mode=WAL;", "").replace(
                        "PRAGMA foreign_keys=ON;", ""
                    )
                    + """
                    CREATE TABLE turns (
                        id TEXT PRIMARY KEY,
                        conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                        status TEXT NOT NULL,
                        route TEXT NOT NULL DEFAULT '{}',
                        sources TEXT NOT NULL DEFAULT '[]',
                        error TEXT,
                        created_at TEXT NOT NULL,
                        finished_at TEXT
                    );
                    ALTER TABLE messages ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}';
                    ALTER TABLE messages ADD COLUMN turn_id TEXT REFERENCES turns(id);
                    ALTER TABLE audit_log ADD COLUMN conversation_id INTEGER REFERENCES conversations(id);
                    ALTER TABLE audit_log ADD COLUMN turn_id TEXT REFERENCES turns(id);
                    CREATE INDEX messages_conversation ON messages(conversation_id, id);
                    CREATE INDEX turns_conversation ON turns(conversation_id, created_at);
                    CREATE INDEX chunks_model ON chunks(embedding_model);
                """
                    + IMPORT_SCHEMA
                    + CONTINUITY_SCHEMA
                    + PROJECT_SCHEMA
                    + OCR_SCHEMA
                    + PROPOSAL_SCHEMA
                    + "\nCOMMIT;"
                )
            except BaseException:
                connection.rollback()
                raise

    def backup(self, target: Path, *, cancel=None, progress=None, timeout=7200) -> Path:
        """Copy a coherent snapshot; cancelled or failed copies never retain a target."""
        deadline = time.monotonic() + timeout

        def interrupted():
            return (cancel is not None and cancel.is_set()) or time.monotonic() > deadline

        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled("Backup cancelled")
            if time.monotonic() > deadline:
                raise ValueError("Backup exceeded its two-hour limit")

        def copied(_status, remaining, total):
            check()
            if progress is not None:
                progress(
                    phase="database",
                    completed_bytes=(total - remaining) * page_size,
                    total_bytes=total * page_size,
                )

        check()
        target = target.expanduser().absolute()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        try:
            with self.connect() as source, closing(sqlite3.connect(target)) as destination:
                # Hold the source snapshot while progress is recorded through a different
                # WAL connection. Otherwise each progress write can restart SQLite's copy.
                source.execute("BEGIN")
                page_size = source.execute("PRAGMA page_size").fetchone()[0]
                source.execute("SELECT count(*) FROM sqlite_master").fetchone()
                source.backup(destination, pages=256, progress=copied, sleep=0.01)
                destination.set_progress_handler(lambda: int(interrupted()), 10000)
                try:
                    if progress is not None:
                        progress(phase="checking_database")
                    if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("Backup integrity check failed")
                    if destination.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError("Backup contains broken data references")
                except sqlite3.OperationalError:
                    check()
                    raise
                check()
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target

    @staticmethod
    def restore(source: Path, destination_home: Path) -> Path:
        """Restore into a new directory, leaving every existing database untouched."""
        source = source.expanduser().absolute()
        if any(p.is_symlink() for p in (source, *source.parents)) or not stat.S_ISREG(
            source.stat().st_mode
        ):
            raise ValueError("Restore requires a regular backup file without symbolic links")
        source = source.expanduser().resolve(strict=True)
        destination_home = destination_home.expanduser().absolute()
        if any(p.is_symlink() for p in (destination_home, *destination_home.parents)):
            raise ValueError("Restore destination must not contain symbolic links")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            if original.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup failed its integrity check")
            if original.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Backup contains broken data references")
            if original.execute("PRAGMA user_version").fetchone()[0] > 7:
                raise ValueError("Backup requires a newer JARVIS release")
            tables = {
                r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if (
                not {"conversations", "messages", "memories", "documents", "chunks", "audit_log"}
                <= tables
            ):
                raise ValueError("This is not a JARVIS database")
            parent = destination_home.parent
            while not parent.exists():
                parent = parent.parent
            if shutil.disk_usage(parent).free < source.stat().st_size + 256 * 1024**2:
                raise ValueError("Not enough free storage to restore the database")
            destination_home.mkdir(parents=True, exist_ok=False, mode=0o700)
            target = destination_home / "jarvis.sqlite3"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(target)) as restored:
                original.backup(restored)
        restored_database = Database(target)
        # Queued work in a snapshot belongs to its former process. A restored
        # library must never automatically replay it when its server is started.
        with restored_database.connect() as connection:
            connection.execute(
                "UPDATE background_jobs SET status='paused',"
                "error='Interrupted by restore; review and resume when ready',updated_at=? "
                "WHERE status IN ('queued','running')",
                (utc_now(),),
            )
        return target

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def create_conversation(self, title: str) -> int:
        now = utc_now()
        with self.connect() as connection:
            return insert_conversation(connection, title[:120] or "New conversation", now)

    def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        metadata: dict | None = None,
        turn_id: str | None = None,
    ) -> None:
        now = utc_now()
        with self.connect() as connection:
            insert_message(connection, conversation_id, role, content, now, metadata, turn_id)

    def rate_response(self, message_id: int, rating: str | None) -> dict:
        """Store the user's reversible rating on a completed assistant answer."""
        if type(message_id) is not int or not 1 <= message_id < 2**63:
            raise ValueError("Invalid message ID")
        if rating not in ("good", "bad", None):
            raise ValueError("Choose a good or bad rating, or clear the rating")
        with self.connect() as connection:
            updated = connection.execute(
                """
                UPDATE messages SET metadata=json_patch(metadata, ?)
                WHERE id=? AND role='assistant' AND trim(content)!=''
                AND coalesce(json_extract(metadata,'$.partial'),0)=0
                AND coalesce(json_array_length(metadata,'$.tool_calls'),0)=0
                AND EXISTS (SELECT 1 FROM turns WHERE turns.id=messages.turn_id
                            AND turns.conversation_id=messages.conversation_id
                            AND turns.status='complete')
                """,
                (json.dumps({"rating": rating}), message_id),
            )
            if updated.rowcount != 1:
                raise ValueError("Choose a completed assistant response")
        return {"message_id": message_id, "rating": rating}

    def history(self, conversation_id: int, limit: int = 20) -> list[dict[str, str]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def upsert_memory(self, key: str, value: str, source: str = "user") -> None:
        if not isinstance(key, str) or not key.strip() or len(key) > 120:
            raise ValueError("Memory key must contain 1–120 characters")
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("Memory value must contain 1–4000 characters")
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO memories(key, value, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (key.strip(), value.strip(), source, now, now),
            )

    def list_memories(self, limit: int = 100, current_only=False) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT id, key, value, source, updated_at FROM memories "
                + ("WHERE " + CURRENT_MEMORY_SQL + " " if current_only else "")
                + "ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_memory(self, key: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM memories WHERE key=?", (key,))
            return cursor.rowcount > 0

    def replace_document(
        self,
        path: str,
        sha256: str,
        mime_type: str,
        chunks: Iterable[dict[str, Any]],
        *,
        encoded_embeddings: Iterable[str] | None = None,
    ) -> int:
        # A staged embedding stream is consumed inside the same transaction.
        # Strict pairing makes a missing or extra vector roll back the replacement.
        if encoded_embeddings is None:
            rows = (
                (
                    chunk,
                    json.dumps(chunk["embedding"]) if chunk.get("embedding") is not None else None,
                )
                for chunk in chunks
            )
        else:
            rows = zip(chunks, encoded_embeddings, strict=True)
        now = utc_now()
        with self.connect() as connection:
            existing = connection.execute(
                "SELECT id FROM documents WHERE path=?", (path,)
            ).fetchone()
            if existing:
                document_id = int(existing["id"])
                connection.execute("DELETE FROM chunks WHERE document_id=?", (document_id,))
                connection.execute(
                    "UPDATE documents SET sha256=?, mime_type=?, ingested_at=? WHERE id=?",
                    (sha256, mime_type, now, document_id),
                )
            else:
                cursor = connection.execute(
                    "INSERT INTO documents(path, sha256, mime_type, ingested_at) "
                    "VALUES (?, ?, ?, ?)",
                    (path, sha256, mime_type, now),
                )
                document_id = int(cursor.lastrowid)

            connection.executemany(
                """
                INSERT INTO chunks(
                    document_id, ordinal, start_line, end_line, text,
                    embedding, embedding_model
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        document_id,
                        chunk["ordinal"],
                        chunk["start_line"],
                        chunk["end_line"],
                        chunk["text"],
                        embedding,
                        chunk.get("embedding_model"),
                    )
                    for chunk, embedding in rows
                ),
            )
        return document_id

    def document_hash(self, path: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT sha256 FROM documents WHERE path=?", (path,)
            ).fetchone()
        return str(row["sha256"]) if row else None

    @staticmethod
    def _fts_query(query: str) -> str:
        from .search_query import expression

        return expression(query)

    def lexical_search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        fts_query = self._fts_query(query)
        if not fts_query:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT c.id, c.ordinal, c.start_line, c.end_line, c.text,
                       d.path, d.sha256, d.mime_type, r.id AS record_id, r.title, r.platform, r.author, r.role, bm25(chunks_fts) AS rank
                FROM chunks_fts
                JOIN chunks c ON c.id=chunks_fts.rowid
                JOIN documents d ON d.id=c.document_id
                LEFT JOIN import_records r ON r.document_id=d.id
                WHERE chunks_fts MATCH ?
                  AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0
                  AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0
                ORDER BY rank LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def embedded_chunks(self, model: str) -> list[dict[str, Any]]:
        # Compatibility reader for older callers. Retrieval uses semantic.search
        # to stream and rank vectors without materializing this list.
        from .knowledge import JOINS, filters_sql

        where, _ = filters_sql()
        results = []
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT c.id, c.ordinal, c.start_line, c.end_line, c.text,
                       c.embedding, d.path, d.sha256, d.mime_type, r.id AS record_id,
                       r.title, r.platform, r.author, r.role, v.vector, v.dimensions"""
                + JOINS
                + " LEFT JOIN semantic_vectors v ON v.chunk_id=c.id AND v.model=? "
                "WHERE (v.chunk_id IS NOT NULL OR (c.embedding IS NOT NULL AND c.embedding_model=?)) AND "
                + where,
                (model, model),
            )
            for row in rows:
                item = dict(row)
                blob, dim = item.pop("vector"), item.pop("dimensions")
                if blob is None:
                    item["embedding"] = json.loads(item["embedding"])
                elif type(dim) is int and 0 < dim <= 16384 and len(blob) == dim * 4:
                    item["embedding"] = list(struct.unpack(f"<{dim}f", blob))
                else:
                    continue
                results.append(item)
        return results

    def log_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        approved: bool,
        success: bool,
        result_preview: str,
        conversation_id: int | None = None,
        turn_id: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO audit_log(
                    tool_name, arguments, approved, success, result_preview, created_at,
                    conversation_id, turn_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tool_name,
                    json.dumps(arguments, sort_keys=True),
                    int(approved),
                    int(success),
                    result_preview[:1000],
                    utc_now(),
                    conversation_id,
                    turn_id,
                ),
            )

    def recent_audit(self, limit: int = 25) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT tool_name, arguments, approved, success, result_preview, created_at, conversation_id, turn_id "
                "FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def conversations(self) -> list[dict]:
        with self.connect() as connection:
            return [
                dict(r)
                for r in connection.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC, id DESC LIMIT 500"
                )
            ]

    def conversation_page(
        self, *, limit: int = 40, before: int | None = None, query: str = ""
    ) -> dict:
        """Browse stable creation IDs without loading every chat or private tool text."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Conversation page limit must be between 1 and 100")
        if before is not None and (type(before) is not int or not 1 <= before <= 2**63 - 1):
            raise ValueError("Invalid conversation cursor")
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Conversation search must contain at most 200 characters")
        query = query.strip()
        clauses, arguments = [], []
        if before is not None:
            clauses.append("c.id < ?")
            arguments.append(before)
        if query:
            # LIKE metacharacters are literal. Only the user's words and titles are searchable.
            pattern = (
                "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            )
            clauses.append(
                "(c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages m "
                "WHERE m.conversation_id=c.id AND m.role='user' "
                "AND m.content LIKE ? ESCAPE '\\'))"
            )
            arguments.extend((pattern, pattern))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT c.* FROM conversations c" + where + " ORDER BY c.id DESC LIMIT ?",
                (*arguments, limit + 1),
            ).fetchall()
        items = [dict(row) for row in rows[:limit]]
        has_more = len(rows) > limit
        return {
            "items": items,
            "has_more": has_more,
            "next_before": items[-1]["id"] if items and has_more else None,
            "search": query,
            "order": "created_desc",
        }

    @staticmethod
    def _conversation(connection: sqlite3.Connection, conversation_id: int) -> dict:
        row = connection.execute(
            "SELECT * FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Conversation not found")
        return dict(row)

    def conversation(self, conversation_id: int) -> dict:
        with self.connect() as connection:
            return self._conversation(connection, conversation_id)

    def rename_conversation(self, conversation_id: int, title: str) -> None:
        self.conversation(conversation_id)
        if not isinstance(title, str) or not title.strip() or len(title) > 120:
            raise ValueError("Title must contain 1–120 characters")
        with self.connect() as connection:
            connection.execute(
                "UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                (title.strip(), utc_now(), conversation_id),
            )

    def delete_conversation(
        self,
        conversation_id: int,
        *,
        updated_at: str,
        last_message_id: int,
        allow_orphaned: bool = False,
    ) -> dict:
        """Erase the reviewed local transcript, retaining independent memories and files."""
        if type(conversation_id) is not int or not 1 <= conversation_id < 2**63:
            raise ValueError("Invalid conversation ID")
        if (
            type(last_message_id) is not int
            or not 0 <= last_message_id < 2**63
            or not isinstance(updated_at, str)
            or not updated_at
        ):
            raise ValueError("Open the latest chat before deleting it")
        with self.connect() as connection:
            connection.execute("PRAGMA secure_delete=ON")
            connection.execute("BEGIN IMMEDIATE")
            chat = self._conversation(connection, conversation_id)
            latest = connection.execute(
                "SELECT coalesce(max(id), 0) FROM messages WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()[0]
            if chat["updated_at"] != updated_at or latest != last_message_id:
                raise ValueError("This chat changed. Reopen it before deleting it")
            # Only the owner endpoint holding both the application and agent
            # locks can establish that an unfinished turn has no live writer.
            if (
                allow_orphaned is not True
                and connection.execute(
                    "SELECT 1 FROM turns WHERE conversation_id=? AND status='running' LIMIT 1",
                    (conversation_id,),
                ).fetchone()
            ):
                raise ValueError("Stop the active reply before deleting this chat")

            # Older tool records can carry just one of the two references.
            connection.execute(
                """
                UPDATE audit_log SET arguments='{}', result_preview='',
                    conversation_id=NULL, turn_id=NULL
                WHERE conversation_id=? OR turn_id IN (
                    SELECT id FROM turns WHERE conversation_id=?
                )
                """,
                (conversation_id, conversation_id),
            )
            connection.executemany(
                """
                INSERT INTO app_settings(name, value) VALUES (?, ?)
                ON CONFLICT(name) DO UPDATE SET value=max(
                    CAST(app_settings.value AS INTEGER), CAST(excluded.value AS INTEGER)
                )
                """,
                (
                    ("chat.deleted_conversation_id", conversation_id),
                    ("chat.deleted_message_id", latest),
                ),
            )
            # Remove message references before cascading to turns and project links.
            connection.execute("DELETE FROM messages WHERE conversation_id=?", (conversation_id,))
            connection.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            connection.commit()
            # Avoid waiting for active readers or copying the full library with VACUUM.
            # Readers may retain older pages until they release their snapshots.
            try:
                connection.execute("PRAGMA busy_timeout=0")
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            except sqlite3.Error:
                pass
        return {"deleted": True, "conversation_id": conversation_id}

    def transcript(self, conversation_id: int, *, include_project: bool = False) -> dict:
        with self.connect() as connection:
            connection.execute("BEGIN")
            result = self._conversation(connection, conversation_id)
            result["messages"] = [
                dict(r)
                for r in connection.execute(
                    "SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conversation_id,)
                )
            ]
            result["turns"] = [
                dict(r)
                for r in connection.execute(
                    "SELECT * FROM turns WHERE conversation_id=? ORDER BY created_at, rowid",
                    (conversation_id,),
                )
            ]
            if include_project:
                result["project"] = conversation_project(connection, conversation_id)
        for message in result["messages"]:
            message["metadata"] = json.loads(message["metadata"])
        for turn in result["turns"]:
            turn["route"] = json.loads(turn["route"])
            turn["sources"] = json.loads(turn["sources"])
        return result

    def transcript_page(
        self,
        conversation_id: int,
        *,
        limit: int = 80,
        before: int | None = None,
        after: int | None = None,
        include_project: bool = False,
    ) -> dict:
        """Return a bounded message page and the immutable evidence for its turns.

        Normal turns remain adjacent. A very large tool turn can span pages; its evidence
        snapshot is included on both pages instead of expanding the message limit.
        Full transcript exports deliberately continue to use transcript().
        """
        if type(conversation_id) is not int or not 1 <= conversation_id <= 2**63 - 1:
            raise ValueError("Invalid conversation ID")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Transcript page limit must be between 1 and 200")
        if before is not None and after is not None:
            raise ValueError("Choose one transcript cursor")
        for cursor in (before, after):
            if cursor is not None and (type(cursor) is not int or not 1 <= cursor <= 2**63 - 1):
                raise ValueError("Invalid message cursor")
        where, arguments = "conversation_id=?", [conversation_id]
        if before is not None:
            where += " AND id < ?"
            arguments.append(before)
        if after is not None:
            # A browser that already has the conversation only needs new turns.
            where += " AND id > ?"
            arguments.append(after)
        with self.connect() as connection:
            # Give metadata, messages, evidence and project scope one consistent snapshot.
            connection.execute("BEGIN")
            result = self._conversation(connection, conversation_id)
            rows = connection.execute(
                "SELECT * FROM messages WHERE " + where + " ORDER BY id DESC LIMIT ?",
                (*arguments, limit + 1),
            ).fetchall()
            messages = [dict(row) for row in reversed(rows[:limit])]
            turn_ids = {message["turn_id"] for message in messages if message["turn_id"]}
            turns = []
            if turn_ids:
                # Drive from the page's IDs. SQLite otherwise favors a scan of
                # every turn in conversation order to avoid sorting this small page.
                turns = [
                    dict(row)
                    for row in connection.execute(
                        "WITH page(id) AS (VALUES " + ",".join("(?)" for _ in turn_ids) + ") "
                        "SELECT t.* FROM page CROSS JOIN turns t ON t.id=page.id "
                        "WHERE t.conversation_id=? ORDER BY t.created_at, t.rowid",
                        (*turn_ids, conversation_id),
                    )
                ]
            project = conversation_project(connection, conversation_id) if include_project else None
        for message in messages:
            message["metadata"] = json.loads(message["metadata"])
        for turn in turns:
            turn["route"] = json.loads(turn["route"])
            turn["sources"] = json.loads(turn["sources"])
        has_older = len(rows) > limit
        result.update(
            messages=messages,
            turns=turns,
            page={
                "has_older": has_older,
                "next_before": messages[0]["id"] if messages and has_older else None,
                "limit": limit,
                "continues_turn": bool(
                    has_older
                    and messages
                    and messages[0]["turn_id"]
                    and rows[limit]["turn_id"] == messages[0]["turn_id"]
                ),
            },
        )
        if include_project:
            result["project"] = project
        return result

    def context_history(
        self,
        conversation_id: int,
        limit: int,
        budget: int,
        *,
        compact=None,
        compact_builds=False,
        minify_tools=(),
        group_sizes: list[tuple[int, int]] | None = None,
    ) -> list[dict]:
        """Return whole user-led groups within the serialized prompt budget.

        A prompt compactor sees each complete group, with tool bodies deferred.
        Retrieve kept results from the same snapshot, and never edit the transcript.
        Optionally report (messages, serialized characters) newest group first.
        The caller can evict entire groups later without re-encoding history.
        """
        if limit <= 0 or budget <= 0:
            return []
        selected, group = [], []
        group_budget = budget
        encode = json.JSONEncoder(ensure_ascii=False).encode
        with self.connect() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                """
                SELECT m.id, m.turn_id, m.role, m.metadata,
                       CASE WHEN ? AND m.role='tool' THEN NULL ELSE m.content END AS content
                FROM messages m LEFT JOIN turns t ON t.id=m.turn_id
                WHERE m.conversation_id=? AND (m.turn_id IS NULL OR t.status='complete')
                ORDER BY m.id DESC LIMIT ?
                """,
                (compact is not None, conversation_id, limit),
            )
            web_turn = None
            for row in rows:
                if web_turn and row["turn_id"] == web_turn:
                    continue
                if not group:
                    turn_id, same_turn, has_tools = row["turn_id"], True, False
                    has_build_receipt = False
                if row["turn_id"] != turn_id:
                    same_turn = False
                item = {"role": row["role"], "content": row["content"]}
                if row["metadata"] != "{}":
                    metadata = json.loads(row["metadata"])
                    # Isolated web replies may repeat third-party instructions.
                    # Keep the pair visible, out of later tools-enabled prompts.
                    if row["role"] == "assistant" and (
                        metadata.get("web_search") is True
                        or metadata.get("external_answer") is True
                    ):
                        web_turn = row["turn_id"]
                        continue
                    if compact_builds and compact and not group and row["role"] == "assistant":
                        has_build_receipt = bool(
                            turn_id
                            and row["content"]
                            and metadata.get("build_checks")
                            and not metadata.get("tool_calls")
                        )
                    for key, value in metadata.items():
                        # Keep legacy reasoning metadata out of future prompts.
                        if key in {"tool_calls", "tool_name"}:
                            item[key] = value
                if compact is not None and (item["role"] == "tool" or item.get("tool_calls")):
                    has_tools = True
                    if item["role"] == "tool":
                        item["_deferred"] = row["id"]
                else:
                    # Stop early on long user messages and final answers. Their
                    # size cannot change during tool compaction.
                    budget -= len(encode(item)) + 2
                    if budget < 0:
                        break
                group.append(item)
                if item["role"] != "user":
                    continue
                if has_tools:
                    # Only skip complete, host-receipted build batches. The stored
                    # final answer contains exact paths and real check outcomes.
                    if same_turn and has_build_receipt and _only_build_calls(group):
                        group = [group[0], group[-1]]
                    if same_turn:
                        group = compact(group[::-1])[::-1]
                    minify = same_turn and all(
                        message.get("tool_name") in minify_tools
                        for message in group
                        if message["role"] == "tool"
                    )
                    for message in group:
                        if "_deferred" in message:
                            # SQLite json() strips separators' whitespace while
                            # preserving labels, strings and numeric literals.
                            # Non-JSON and mutating tool results stay verbatim.
                            query = (
                                "SELECT CASE WHEN json_valid(content) THEN json(content) ELSE content END"
                                if minify
                                else "SELECT content"
                            )
                            message["content"] = connection.execute(
                                query + " FROM messages WHERE conversation_id=? AND id=?",
                                (conversation_id, message.pop("_deferred")),
                            ).fetchone()[0]
                        elif not message.get("tool_calls"):
                            continue
                        budget -= len(encode(message)) + 2
                        if budget < 0:
                            break
                    if budget < 0:
                        break
                if group_sizes is not None:
                    group_sizes.append((len(group), group_budget - budget))
                    group_budget = budget
                selected.extend(group)
                group.clear()
        selected.reverse()
        return selected

    def start_turn(self, conversation_id: int, route: dict, sources: list) -> str:
        self.conversation(conversation_id)
        turn_id = uuid.uuid4().hex
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO turns(id, conversation_id, status, route, sources, created_at) "
                "VALUES (?, ?, 'running', ?, ?, ?)",
                (turn_id, conversation_id, json.dumps(route), json.dumps(sources), utc_now()),
            )
        return turn_id

    def finish_turn(self, turn_id: str, status: str, error: str | None = None) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE turns SET status=?, error=?, finished_at=? WHERE id=?",
                (status, error, utc_now(), turn_id),
            )

    def documents(self) -> list[dict]:
        with self.connect() as connection:
            return [
                dict(r)
                for r in connection.execute(
                    "SELECT d.*, r.title, r.id AS record_id, r.platform, "
                    "(SELECT count(*) FROM chunks c WHERE c.document_id=d.id) AS chunks "
                    "FROM documents d LEFT JOIN import_records r ON r.document_id=d.id "
                    "ORDER BY d.path LIMIT 50"
                )
            ]

    def embeddings_complete(self, path: str, model: str) -> bool:
        from .semantic import MISSING_VECTOR

        with self.connect() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM chunks c JOIN documents d ON d.id=c.document_id "
                    "WHERE d.path=? AND " + MISSING_VECTOR + " LIMIT 1",
                    (path, model, model),
                ).fetchone()
                is None
            )
