"""Local hints for replaying previously validated message JSON from changed ZIPs.

The archive reader always validates and hashes the actual member. A receipt holds
no message text. SQLite rowids are only seek hints: a missing or relocated row,
a changed title, a stale locator or any other discrepancy forces a normal parse.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass

from .archive_privacy import visible_origins_sql
from .importers.formats import Record, digest

# Bump on changes to the JSON guard, message normalizers or filename semantics.
PARSER_REVISION = 1
_TABLE = """
CREATE TABLE IF NOT EXISTS import_member_receipts (
 key TEXT PRIMARY KEY,
 source TEXT NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
 first_origin INTEGER NOT NULL,
 last_origin INTEGER NOT NULL,
 count INTEGER NOT NULL,
 proof TEXT NOT NULL,
 filename_bound TEXT NOT NULL
) WITHOUT ROWID
"""


@dataclass
class Receipt:
    key: str
    count: int
    proof: str
    filename_bound: bool
    first: int = 0
    last: int = 0
    linked: int = 0


class MemberProof:
    def __init__(self, key, name):
        self.key = key
        self.root = "/" not in name
        self.valid = True
        self.filename_bound = False
        self.hash = hashlib.sha256()

    def add(self, record, line):
        if record.kind != "message" or record.platform not in {"chatgpt", "meta", "instagram"}:
            self.valid = False
            return
        # Bare Meta members can inherit their title from the archive name.
        if self.root and record.platform != "chatgpt":
            self.filename_bound = True
        self.hash.update(line)


class ArchiveReuse:
    """One import's optional receipt reader and pending successful observations."""

    def __init__(self, connection, filename, skip_images, private):
        from .importers import streaming

        self.connection = connection
        self.filename = filename
        self.filename_hash = digest(filename)
        self.policy = digest(
            [
                PARSER_REVISION,
                skip_images,
                sorted(private),
                streaming.MAX_DEPTH,
                streaming.MAX_TOKEN_BYTES,
                streaming.MAX_VALUE_BYTES,
                streaming.MAX_METADATA_BYTES,
                streaming.MAX_VALUE_EVENTS,
                streaming.MAX_ROOT_FIELDS,
            ]
        )
        self.available = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='import_member_receipts'"
        ).fetchone()
        self.visible = visible_origins_sql(connection) if self.available else "1"
        self.pending = {}
        self.reused = self.reused_records = 0

    def proof(self, member, sha256):
        # Meta classification looks for 'instagram' in the combined path.
        instagram = "instagram" in (self.filename + "/" + member).lower()
        return MemberProof(digest([self.policy, member, sha256, instagram]), member)

    def replay(self, member, proof, append):
        if not self.available:
            return False
        try:
            return self._replay(member, proof, append)
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise InterruptedError("Import stopped during archive verification") from exc
            return False
        except OverflowError:
            # Stale hints can exceed today's caps. The fresh parser enforces
            # all caps again after the provisional rows have been discarded.
            return False

    def _replay(self, member, proof, append):
        receipt = self.connection.execute(
            """SELECT h.* FROM import_member_receipts h JOIN imports i ON i.id=h.source
            WHERE h.key=? AND i.status='complete' AND (h.filename_bound='' OR h.filename_bound=?)""",
            (proof.key, self.filename_hash),
        ).fetchone()
        if not receipt:
            return False
        rows = self.connection.execute(
            f"""SELECT r.platform,r.kind,r.native_id,r.thread_id,r.title,r.author,r.role,
                      r.occurred_at,r.content,o.locator,r.metadata
               FROM record_origins o NOT INDEXED CROSS JOIN import_records r ON r.id=o.record_id
               WHERE o.rowid BETWEEN ? AND ? AND o.import_id=? AND o.member=?
                 AND {self.visible}
               ORDER BY o.rowid""",
            (receipt["first_origin"], receipt["last_origin"], receipt["source"], member),
        )
        count = 0
        for row in rows:
            try:
                record = Record(*row[:-1], json.loads(row[-1]))
                if not isinstance(record.content, str):
                    return False
                append(record, member)
            except (TypeError, ValueError, RecursionError):
                # SQLite can hold blobs even in TEXT columns. Never drop the
                # original member just because a cached row cannot serialize.
                return False
            count += 1
        if (
            not proof.valid
            or count != receipt["count"]
            or proof.hash.hexdigest() != receipt["proof"]
        ):
            return False
        self.reused += 1
        self.reused_records += count
        return True

    def remember(self, member, proof, count):
        if count and proof.valid:
            self.pending[member] = Receipt(
                proof.key, count, proof.hash.hexdigest(), proof.filename_bound
            )

    def linked(self, member, cursor):
        receipt = self.pending.get(member)
        if receipt and cursor.rowcount == 1:
            receipt.first = receipt.first or cursor.lastrowid
            receipt.last = cursor.lastrowid
            receipt.linked += 1

    def publish(self, connection, import_id):
        # Publish atomically with 'complete'. A retry with existing origins
        # cannot safely assume that its insert order matches the original.
        if not self.pending:
            return
        connection.execute(_TABLE)
        connection.executemany(
            """INSERT OR REPLACE INTO import_member_receipts
               (key,source,first_origin,last_origin,count,proof,filename_bound)
               VALUES(?,?,?,?,?,?,?)""",
            (
                (
                    r.key,
                    import_id,
                    r.first,
                    r.last,
                    r.count,
                    r.proof,
                    self.filename_hash if r.filename_bound else "",
                )
                for r in self.pending.values()
                if r.linked == r.count
            ),
        )
