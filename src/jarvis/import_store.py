"""Imported evidence and explicit profile-review transactions."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime

from .archive_privacy import visible_origins_sql
from .database import Database, utc_now
from .evidence import current_record
from .identity import OWNER_AUTHOR_SQL, exclude_account
from .importers.formats import digest
from .inbox_memory import SECRET
from .knowledge import (
    SELF_AUTHOR_SQL,
    conversation_attribution,
    date_filters_sql,
    filters_sql,
    matching_platforms,
    platform_predicate,
    sparse_date_range,
)
from .read_snapshot import snapshot

SPARSE_PAGE_MATCHES = 4096
IMPORT_ROWS = (
    "(SELECT DISTINCT record_id FROM record_origins WHERE import_id=?) o "
    "CROSS JOIN import_records r ON r.id=o.record_id"
)
PAGE_COLUMNS = (
    "SELECT r.id,r.platform,r.kind,r.title,r.author,r.role,r.occurred_at,"
    "r.created_at,r.thread_id,json_extract(r.metadata,'$.repository') AS repository,"
    "substr(r.content,1,300) AS preview FROM "
)
PAGE_ORDER = " ORDER BY r.created_at DESC,r.id ASC LIMIT ?"
FTS_FOR_DOCUMENT = (
    "EXISTS (SELECT 1 FROM chunks c CROSS JOIN chunks_fts ON chunks_fts.rowid=c.id "
    "WHERE c.document_id=r.document_id AND chunks_fts MATCH ?)"
)

PATTERNS = (
    ("profile.name", r"my name is ([^\n.!?]{2,100})"),
    ("profile.location", r"i live in ([^\n.!?]{2,150})"),
    ("profile.occupation", r"i work as (?:an? )?([^\n.!?]{2,150})"),
    ("profile.employer", r"i work (?:at|for) ([^\n.!?]{2,150})"),
    ("preferences.editor", r"(?:my preferred editor is|i use (?:the )?editor) ([^\n.!?]{2,100})"),
    ("profile.timezone", r"my time ?zone is ([^\n.!?]{2,100})"),
)
STATEMENTS = tuple((key, re.compile(pattern + r"[.!]?", re.I)) for key, pattern in PATTERNS)


class ImportStore:
    def __init__(self, database: Database):
        self.db = database

    def batches(self):
        with self.db.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM imports ORDER BY created_at DESC,id DESC LIMIT 200"
                )
            ]
        for r in rows:
            r["report"] = json.loads(r["report"])
        return rows

    def batch(self, import_id):
        with self.db.connect() as c:
            row = c.execute("SELECT * FROM imports WHERE id=?", (import_id,)).fetchone()
        if row is None:
            raise ValueError("Import not found")
        result = dict(row)
        result["report"] = json.loads(result["report"])
        return result

    @staticmethod
    def _record_source(connection, import_id):
        """Return the source, initial predicates and parameters for an import scope."""
        if not import_id:
            return "import_records r", [], []
        if (
            connection.execute(
                "SELECT 1 FROM record_origins WHERE import_id=? LIMIT 1 OFFSET ?",
                (import_id, SPARSE_PAGE_MATCHES),
            ).fetchone()
            is None
        ):
            # Drive the join from the small import's covering index, even with a
            # platform filter. Several origins can refer to the same record.
            return IMPORT_ROWS, [], [import_id]
        return (
            "import_records r",
            ["EXISTS (SELECT 1 FROM record_origins o WHERE o.record_id=r.id AND o.import_id=?)"],
            [import_id],
        )

    def records(self, import_id=None, query="", platform="", kind="", limit=100, offset=0):
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ValueError("Invalid record pagination")
        with self.db.connect() as c:
            if not c.in_transaction:
                c.execute("BEGIN")
            table, where, args = self._record_source(c, import_id)
            if query:
                where.append("(r.title LIKE ? ESCAPE '\\' OR r.content LIKE ? ESCAPE '\\')")
                escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                args.extend(["%" + escaped + "%"] * 2)
            for column, value in (("platform", platform), ("kind", kind)):
                if value:
                    where.append(f"r.{column}=?")
                    args.append(value)
            clause = " WHERE " + " AND ".join(where) if where else ""
            count = c.execute("SELECT count(*) FROM " + table + clause, args).fetchone()[0]
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT r.id,r.platform,r.kind,r.title,r.author,r.role,r.occurred_at,substr(r.content,1,300) AS preview FROM "
                    + table
                    + clause
                    + " ORDER BY r.created_at DESC,r.id LIMIT ? OFFSET ?",
                    (*args, limit, offset),
                )
            ]
        return {"total": count, "records": rows, "offset": offset, "limit": limit}

    def records_page(self, import_id=None, query="", kind="", filters=None, limit=50, cursor=None):
        """Current evidence, with bounded pages and a cursor tied to its search scope.

        Text searches use the existing literal-term FTS index. They are ordered by
        import time, like ordinary Library browsing; ranked knowledge search remains
        a separate operation. The legacy records() API retains its count/offset contract.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid record page limit")
        if not isinstance(query, str) or len(query) > 4000:
            raise ValueError("Invalid record search query")
        if not isinstance(kind, str) or len(kind) > 500:
            raise ValueError("Invalid record kind")
        if import_id is not None and (
            not isinstance(import_id, str) or not re.fullmatch("[0-9a-f]{64}", import_id)
        ):
            raise ValueError("Invalid import ID")
        where, args = filters_sql(filters)
        normalized_filters = {key: value for key, value in (filters or {}).items() if value}
        query = query.strip()
        scope = hashlib.sha256(
            json.dumps(
                {
                    "import_id": import_id,
                    "query": query,
                    "kind": kind,
                    "filters": normalized_filters,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        clauses = [where]
        dates = date_filters_sql(normalized_filters)
        if dates:
            clauses.append("r.occurred_at IS NOT NULL")
        if kind:
            clauses.append("r.kind=?")
            args.append(kind)
        fts = self.db._fts_query(query) if query else ""
        cursor_clause = ""
        cursor_args = []
        if cursor is not None:
            boundary = self._record_cursor(cursor, scope)
            # Seek directly into the mixed descending-time/ascending-ID index.
            cursor_clause = "r.created_at<=? AND (r.created_at<? OR r.id>?)"
            cursor_args = [boundary["created_at"], boundary["created_at"], boundary["id"]]
            clauses.append(cursor_clause)
            args.extend(cursor_args)

        with self.db.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN")
            table, scope_clauses, scope_args = self._record_source(connection, import_id)
            clauses = scope_clauses + clauses
            args = scope_args + args
            sparse_import = table == IMPORT_ROWS
            if not sparse_import:
                platforms = matching_platforms(connection, normalized_filters)
                if platforms:
                    clauses.append(platform_predicate(platforms))
                    args.extend(platforms)
                    if len(platforms) == 1:
                        normalized_filters["platform"] = platforms[0]
                elif platforms == ():
                    clauses.append("0")
            dense_fts = (
                fts
                and connection.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 1 OFFSET ?",
                    (fts, SPARSE_PAGE_MATCHES),
                ).fetchone()
                is not None
            )
            index = None
            if not sparse_import and (dates or normalized_filters.get("platform")):
                index = self._record_page_index(
                    connection, normalized_filters, fts and not dense_fts, kind, dates
                )
                if index:
                    table += " INDEXED BY " + index

            rows = []
            # A good index for sorting may still cover thousands of rows.
            # Only probe FTS per document on a genuinely small filtered set.
            # Keep the chosen index for fallback if the page prefix is sparse.
            selective = sparse_import
            if (
                dense_fts
                and not normalized_filters.get("project_id")
                and index
                in {
                    "import_records_event_date",
                    "import_records_author",
                    "records_thread_time",
                    "import_records_kind",
                    "records_repository",
                }
            ):
                selective = (
                    connection.execute(
                        "SELECT 1 FROM "
                        + table
                        + " WHERE "
                        + " AND ".join(clauses)
                        + " LIMIT 1 OFFSET 128",
                        args,
                    ).fetchone()
                    is None
                )
            if dense_fts and not selective and not normalized_filters.get("project_id"):
                # Common terms can match millions of documents. Try a bounded
                # run in page order first. Only a full page plus its lookahead
                # proves we can skip the rest, otherwise run the normal query.
                prefix = [cursor_clause] if cursor_clause else []
                params = list(cursor_args)
                if platform := normalized_filters.get("platform"):
                    prefix.append("r.platform=?")
                    params.append(platform)
                # Allow for interleaved senders or imports. Preserve the
                # smaller prefix on common unfiltered pages.
                stride = (
                    4
                    if import_id
                    or normalized_filters.get("author")
                    or normalized_filters.get("thread_id")
                    else 2
                )
                recent = (
                    "(SELECT r.rowid AS rid FROM import_records r"
                    + (" WHERE " + " AND ".join(prefix) if prefix else "")
                    + PAGE_ORDER
                    + ") recent CROSS JOIN import_records r ON r.rowid=recent.rid"
                )
                rows = connection.execute(
                    PAGE_COLUMNS
                    + recent
                    + " WHERE "
                    + " AND ".join([*clauses, FTS_FOR_DOCUMENT])
                    + PAGE_ORDER,
                    [*params, (limit + 1) * stride, *args, fts, limit + 1],
                ).fetchall()

            if len(rows) <= limit:
                if fts:
                    clauses.append(
                        FTS_FOR_DOCUMENT
                        if selective and dense_fts
                        else "r.document_id IN (SELECT c.document_id FROM chunks_fts "
                        "JOIN chunks c ON c.id=chunks_fts.rowid WHERE chunks_fts MATCH ?)"
                    )
                    args.append(fts)
                elif query:
                    clauses.append("0")
                rows = connection.execute(
                    PAGE_COLUMNS + table + " WHERE " + " AND ".join(clauses) + PAGE_ORDER,
                    [*args, limit + 1],
                ).fetchall()
        has_more = len(rows) > limit
        rows = [dict(row) for row in rows[:limit]]
        next_cursor = None
        if has_more:
            last = rows[-1]
            encoded = json.dumps(
                {"v": 1, "scope": scope, "created_at": last["created_at"], "id": last["id"]},
                separators=(",", ":"),
            ).encode()
            next_cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
        return {
            "records": rows,
            "limit": limit,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "search_mode": "lexical" if query else "browse",
        }

    @staticmethod
    def _record_page_index(connection, filters, sparse_fts, kind, dates):
        """Use a selective index before ordering by import time."""
        if sparse_date_range(connection, dates, SPARSE_PAGE_MATCHES):
            return "import_records_event_date"

        platform = filters.get("platform")
        if not platform:
            return None
        if sparse_fts:
            return "import_records_document"

        for value, column, index in (
            (filters.get("author"), "author", "import_records_author"),
            (filters.get("thread_id"), "thread_id", "records_thread_time"),
            (kind, "kind", "import_records_kind"),
        ):
            if (
                value
                and connection.execute(
                    f"SELECT rowid FROM import_records INDEXED BY {index} "
                    f"WHERE platform=? AND {column}=? LIMIT 1 OFFSET ?",
                    (platform, value, SPARSE_PAGE_MATCHES),
                ).fetchone()
                is None
            ):
                return index
        repository = filters.get("repository")
        if (
            repository
            and connection.execute(
                "SELECT rowid FROM import_records INDEXED BY records_repository "
                "WHERE json_extract(metadata,'$.repository')=? LIMIT 1 OFFSET ?",
                (repository, SPARSE_PAGE_MATCHES),
            ).fetchone()
            is None
        ):
            return "records_repository"
        if filters.get("author") or filters.get("thread_id"):
            # The exact indexes above proved this is a dense scope. Walk the
            # page-order index to avoid sorting all of a prolific sender's rows.
            return "import_records_platform_recent"
        return None

    @staticmethod
    def _record_cursor(cursor, scope):
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024:
            raise ValueError("Invalid record cursor")
        try:
            encoded = cursor + "=" * (-len(cursor) % 4)
            item = json.loads(base64.b64decode(encoded, altchars=b"-_", validate=True))
            if (
                not isinstance(item, dict)
                or set(item) != {"v", "scope", "created_at", "id"}
                or type(item["v"]) is not int
                or item["v"] != 1
                or item["scope"] != scope
                or not isinstance(item["created_at"], str)
                or len(item["created_at"]) > 64
                or not isinstance(item["id"], str)
                or not re.fullmatch("[0-9a-f]{64}", item["id"])
            ):
                raise ValueError
            datetime.fromisoformat(item["created_at"])
        except (ValueError, TypeError, UnicodeDecodeError, binascii.Error) as exc:
            raise ValueError("Invalid record cursor or changed search filters") from exc
        return item

    def record(self, record_id):
        with self.db.connect() as c:
            row = c.execute(
                "SELECT r.*,"
                + SELF_AUTHOR_SQL
                + " AS author_is_self FROM import_records r WHERE id=?",
                (record_id,),
            ).fetchone()
            origins = [
                dict(r)
                for r in c.execute(
                    "SELECT o.import_id,i.filename,o.member,o.locator FROM record_origins o JOIN imports i ON i.id=o.import_id WHERE o.record_id=?",
                    (record_id,),
                )
            ]
        if row is None:
            raise ValueError("Imported record not found")
        item = dict(row)
        item["metadata"] = json.loads(item["metadata"])
        item["origins"] = origins
        item["author_is_self"] = bool(item["author_is_self"])
        item["conversation"] = (
            conversation_attribution(self.db, item["platform"], item["thread_id"])
            if item["kind"] == "message"
            else None
        )
        return item

    def authors(self):
        with snapshot(self.db, "import_authors") as (c, cache):
            if "authors" not in cache:
                # Count on the covering index. The most permissive role and kind
                # can rule out non-owners, but only a real record can confirm one.
                cache["authors"] = c.execute(
                    "WITH roster AS MATERIALIZED (SELECT platform,author,count(*) AS records,"
                    "'message' AS kind,'user' AS role FROM import_records "
                    "WHERE author NOT IN ('unknown','assistant','system','tool') "
                    "GROUP BY platform,author ORDER BY records DESC,platform,author LIMIT 500), "
                    "candidates AS (SELECT *,(" + OWNER_AUTHOR_SQL + ") AS possible FROM roster r) "
                    "SELECT platform,author,records,CASE WHEN possible "
                    "THEN EXISTS (SELECT 1 FROM import_records r "
                    "WHERE r.platform=candidates.platform AND r.author=candidates.author AND ("
                    + OWNER_AUTHOR_SQL
                    + ")) ELSE 0 END AS is_self FROM candidates "
                    "ORDER BY records DESC,platform,author"
                ).fetchall()
            return [dict(row) for row in cache["authors"]]

    def identify(self, platform, author):
        if not isinstance(platform, str) or not isinstance(author, str) or len(author) > 500:
            raise ValueError("Invalid identity")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM import_records WHERE platform=? AND author=?", (platform, author)
            ).fetchone():
                raise ValueError("Identity must match an imported author")
            c.execute(
                "INSERT OR IGNORE INTO import_identities VALUES (?,?,?)",
                (platform, author, utc_now()),
            )
            exclude_account(c, platform, author, excluded=False)
            c.execute(
                "INSERT INTO import_events(import_id,action,detail,created_at) VALUES (NULL,?,?,?)",
                (
                    "identity_confirmed",
                    json.dumps({"platform": platform, "author": author}),
                    utc_now(),
                ),
            )
        return self.propose_for_identity(platform, author)

    def _proposal_records(self, platform, author, import_id):
        args = []
        source = "import_records r"
        cursor = "r.id"
        group = ""
        where = OWNER_AUTHOR_SQL
        if import_id:
            # Walk the import's (import_id, record_id, member, locator) index,
            # not every existing record in the library. Multiple origins can
            # point to the same record, including at a page boundary.
            source = "record_origins o CROSS JOIN import_records r ON r.id=o.record_id"
            cursor = "o.record_id"
            group = " GROUP BY o.record_id"
            where = "o.import_id=? AND " + where
            args.append(import_id)
        if platform:
            where += " AND r.platform=? AND r.author=?"
            args.extend([platform, author])
        query = (
            "SELECT r.id,r.content,r.metadata,r.platform,r.role "
            f"FROM {source} WHERE {where} AND {cursor}>?"
            f"{group} ORDER BY {cursor} LIMIT 500"
        )
        after = ""
        while True:
            with self.db.connect() as c:
                rows = c.execute(query, (*args, after)).fetchall()
            if not rows:
                return
            for row in rows:
                yield dict(row)
            after = rows[-1]["id"]

    def propose_for_identity(self, platform=None, author=None, import_id=None):
        count = 0
        for row in self._proposal_records(platform, author, import_id):
            metadata = json.loads(row["metadata"])
            if not metadata.get("active_branch", True) or metadata.get("withdrawn"):
                continue
            fence = None
            for line in row["content"].splitlines():
                clean = line.strip()
                if clean.startswith(("```", "~~~")):
                    marker = clean[:3]
                    fence = None if fence == marker else marker if fence is None else fence
                    continue
                if fence or line.startswith(("    ", "\t")):
                    continue
                if len(clean) > 1000 or clean.startswith((">", '"', "'", "```")):
                    continue
                for key, pattern in STATEMENTS:
                    match = pattern.fullmatch(clean)
                    if match and match[1].strip() and not SECRET.search(clean):
                        count += self.propose(
                            key, match[1].strip(), row["id"], clean, "explicit_statement"
                        )
            profile = metadata.get("profile")
            if row["platform"] == "github" and isinstance(profile, dict):
                for field, key in (
                    ("login", "accounts.github"),
                    ("name", "profile.name"),
                    ("location", "profile.location"),
                    ("company", "profile.employer"),
                    ("blog", "profile.website"),
                ):
                    value = profile.get(field)
                    if isinstance(value, str) and value.strip() and len(value) <= 500:
                        quote = f"{field}: {value}"
                        if quote in row["content"]:
                            count += self.propose(
                                key, value, row["id"], quote, "confirmed_account_profile"
                            )
        return count

    @staticmethod
    def _memory_fields(key, value):
        if (
            not isinstance(key, str)
            or not key.strip()
            or len(key) > 120
            or not isinstance(value, str)
            or not value.strip()
            or len(value) > 4000
        ):
            raise ValueError("Memory needs a key (1–120 characters) and value (1–4000 characters)")
        return key.strip(), value.strip()

    def propose(self, key, value, record_id, quote, method="user_selected"):
        key, value = self._memory_fields(key, value)
        if not isinstance(quote, str) or not quote or len(quote) > 2000:
            raise ValueError("Evidence quote must contain 1–2000 characters")
        row = self.record(record_id)
        with self.db.connect() as c:
            if not current_record(c, record_id):
                raise ValueError("Evidence was withdrawn or is inactive; select a current source")
        if quote not in row["content"]:
            raise ValueError("Evidence quote is not present in the imported record")
        proposal_id = digest([key, value, record_id, quote])
        with self.db.connect() as c:
            cursor = c.execute(
                "INSERT OR IGNORE INTO memory_proposals(id,key,value,record_id,quote,method,created_at) VALUES (?,?,?,?,?,?,?)",
                (proposal_id, key, value, record_id, quote, method, utc_now()),
            )
            return cursor.rowcount

    def proposals(self, status="pending"):
        if status not in {"pending", "approved", "rejected", "all"}:
            raise ValueError("Invalid proposal status")
        with self.db.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    """SELECT p.*,r.platform,r.author,r.title,r.role,r.occurred_at,
                m.value AS current_value,m.updated_at AS memory_updated_at,
                m.id AS memory_id,m.source AS memory_source,m.created_at AS memory_created_at
                FROM effective_memory_proposals p JOIN import_records r ON r.id=p.record_id
                LEFT JOIN memories m ON m.key=p.key """
                    + ("WHERE p.status=? " if status != "all" else "")
                    + "ORDER BY p.created_at DESC,p.id LIMIT 500",
                    (status,) if status != "all" else (),
                )
            ]
        return self._serialize_proposals(rows, self._proposal_alternatives(rows))

    def proposals_page(self, status="pending", query="", limit=50, cursor=None):
        """Bounded review queue, without changing any evidence or approval state."""
        if not isinstance(status, str) or status not in {"pending", "approved", "rejected", "all"}:
            raise ValueError("Invalid proposal status")
        if not isinstance(query, str) or len(query) > 300:
            raise ValueError("Invalid proposal key search")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid proposal page limit")
        query = query.strip()
        scope = digest(["proposal-page-v1", status, query])
        clauses, args = [], []
        if status != "all":
            clauses.append("p.status=?")
            args.append(status)
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("p.key LIKE ? ESCAPE '\\'")
            args.append("%" + escaped + "%")
        if cursor is not None:
            try:
                boundary = self._record_cursor(cursor, scope)
            except ValueError as exc:
                raise ValueError("Invalid proposal cursor or changed queue filters") from exc
            clauses.append("p.created_at<=? AND (p.created_at<? OR p.id>?)")
            args.extend([boundary["created_at"], boundary["created_at"], boundary["id"]])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            rows = [
                dict(row)
                for row in connection.execute(
                    """SELECT p.*,r.platform,r.author,r.title,r.role,r.occurred_at,
                    m.value AS current_value,m.updated_at AS memory_updated_at,
                    m.id AS memory_id,m.source AS memory_source,m.created_at AS memory_created_at
                    FROM effective_memory_proposals p JOIN import_records r ON r.id=p.record_id
                    LEFT JOIN memories m ON m.key=p.key"""
                    + where
                    + " ORDER BY p.created_at DESC,p.id ASC LIMIT ?",
                    [*args, limit + 1],
                )
            ]
            has_more = len(rows) > limit
            rows = rows[:limit]
            alternatives = (
                self._proposal_alternatives(rows, connection)
                if status in {"pending", "all"}
                else set()
            )
        next_cursor = None
        if has_more:
            last = rows[-1]
            encoded = json.dumps(
                {"v": 1, "scope": scope, "created_at": last["created_at"], "id": last["id"]},
                separators=(",", ":"),
            ).encode()
            next_cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
        return {
            "proposals": self._serialize_proposals(rows, alternatives),
            "has_more": has_more,
            "next_cursor": next_cursor,
            "limit": limit,
        }

    def proposal(self, proposal_id):
        """Read one effective suggestion, including revisions and its current review token.

        This lookup is independent of the queue's page and legacy list cap, so an
        editor can compare concurrent changes even on a large review queue.
        """
        if not isinstance(proposal_id, str) or not re.fullmatch("[0-9a-f]{64}", proposal_id):
            raise ValueError("Invalid proposal ID")
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                """SELECT p.*,r.platform,r.author,r.title,r.role,r.occurred_at,
                m.value AS current_value,m.updated_at AS memory_updated_at,
                m.id AS memory_id,m.source AS memory_source,m.created_at AS memory_created_at
                FROM effective_memory_proposals p JOIN import_records r ON r.id=p.record_id
                LEFT JOIN memories m ON m.key=p.key WHERE p.id=?""",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Proposal not found")
            alternatives = (
                self._proposal_alternatives([row], connection)
                if row["status"] == "pending"
                else set()
            )
            return self._serialize_proposals([dict(row)], alternatives)[0]

    @staticmethod
    def _proposal_alternatives(rows, connection=None):
        """Find keys with different pending wordings, including off-page edits."""
        by_key = {}
        for row in rows:
            if row["status"] == "pending":
                by_key.setdefault(row["key"], set()).add(row["value"])
        known = {key for key, values in by_key.items() if len(values) > 1}
        if connection is None:
            return known  # Legacy list only compares the returned proposals.
        keys = {row["key"] for row in rows} - known
        if len(keys) == 1:
            # Stop at the first alternative for a single key or an open editor.
            key = keys.pop()
            values = connection.execute(
                "SELECT DISTINCT value FROM effective_memory_proposals "
                "WHERE status='pending' AND key=? LIMIT 2",
                (key,),
            ).fetchall()
            if len(values) > 1:
                known.add(key)
        elif keys:
            # Effective keys can be edited, so scanning the view per key is costly.
            marks = ",".join("?" for _ in keys)
            known.update(
                row["key"]
                for row in connection.execute(
                    "SELECT key FROM effective_memory_proposals "
                    f"WHERE status='pending' AND key IN ({marks}) "
                    "GROUP BY key HAVING min(value) <> max(value)",
                    tuple(keys),
                )
            )
        return known

    @classmethod
    def _serialize_proposals(cls, rows, alternatives):
        for row in rows:
            row["edited"] = bool(row["edited"])
            row["conflict"] = (
                row["current_value"] is not None and row["current_value"] != row["value"]
            )
            row["alternatives"] = row["key"] in alternatives
            row["review_token"] = cls._review_token(row)
        return rows

    @staticmethod
    def _review_token(row):
        return digest(
            [
                row["id"],
                row["revision"],
                row["key"],
                row["value"],
                row["current_value"],
                row["memory_updated_at"],
                row["memory_id"],
                row["memory_source"],
                row["memory_created_at"],
            ]
        )

    @staticmethod
    def _pending_proposal(connection, proposal_id, review_token):
        if not isinstance(proposal_id, str):
            raise ValueError("Invalid proposal id")
        row = connection.execute(
            """SELECT p.*,m.value AS current_value,m.updated_at AS memory_updated_at,
            m.id AS memory_id,m.source AS memory_source,m.created_at AS memory_created_at
            FROM effective_memory_proposals p LEFT JOIN memories m ON m.key=p.key WHERE p.id=?""",
            (proposal_id,),
        ).fetchone()
        if row is None or row["status"] != "pending":
            raise ValueError("Proposal not found or already reviewed")
        if review_token != ImportStore._review_token(row):
            raise ValueError(
                "Memory or suggestion changed since you opened this proposal. Refresh and review again."
            )
        return row

    @staticmethod
    def _check_proposal_evidence(connection, row):
        if not current_record(connection, row["record_id"]):
            raise ValueError(
                "Evidence was withdrawn or is inactive; reject this proposal or select a current source"
            )
        if row["method"] in {"model_discovery", "explicit_statement", "confirmed_account_profile"}:
            if not connection.execute(
                "SELECT 1 FROM import_records r WHERE r.id=? AND "
                + OWNER_AUTHOR_SQL
                + " AND "
                + visible_origins_sql(connection),
                (row["record_id"],),
            ).fetchone():
                raise ValueError(
                    "Sender or source is no longer eligible. Check Accounts or reject this suggestion."
                )
        source = connection.execute(
            "SELECT content FROM import_records WHERE id=?", (row["record_id"],)
        ).fetchone()
        if not row["quote"] or row["quote"] not in source["content"]:
            raise ValueError("Evidence quote is not present in the imported record")

    def edit(self, proposal_id, key, value, review_token):
        key, value = self._memory_fields(key, value)
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = self._pending_proposal(c, proposal_id, review_token)
            self._check_proposal_evidence(c, row)
            changed = key != row["key"] or value != row["value"]
            if changed:
                now = utc_now()
                cursor = c.execute(
                    "INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at) VALUES (?,?,?,?)",
                    (proposal_id, key, value, now),
                )
                c.execute(
                    "INSERT INTO import_events(import_id,action,detail,created_at) VALUES (NULL,'memory_edit',?,?)",
                    (
                        json.dumps(
                            {
                                "proposal_id": proposal_id,
                                "record_id": row["record_id"],
                                "revision": cursor.lastrowid,
                                "previous_revision": row["revision"],
                                "previous_key": row["key"],
                                "previous_value": row["value"],
                                "key": key,
                                "value": value,
                            }
                        ),
                        now,
                    ),
                )
        return {"ok": True, "changed": changed, "proposal_id": proposal_id}

    def proposal_history(self, proposal_id):
        if not isinstance(proposal_id, str):
            raise ValueError("Invalid proposal id")
        with self.db.connect() as c:
            c.execute("BEGIN")
            original = c.execute(
                "SELECT key,value,quote,method,record_id,created_at FROM memory_proposals WHERE id=?",
                (proposal_id,),
            ).fetchone()
            if original is None:
                raise ValueError("Proposal not found")
            total = c.execute(
                "SELECT count(*) FROM memory_proposal_revisions WHERE proposal_id=?", (proposal_id,)
            ).fetchone()[0]
            revisions = c.execute(
                "SELECT id,key,value,created_at FROM memory_proposal_revisions WHERE proposal_id=? ORDER BY id DESC LIMIT 100",
                (proposal_id,),
            ).fetchall()
        return {
            "original": dict(original),
            "revisions": [dict(r) for r in reversed(revisions)],
            "total_revisions": total,
        }

    def review(self, proposal_id, decision, review_token):
        if decision not in {"approve", "reject"}:
            raise ValueError("Decision must be approve or reject")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = self._pending_proposal(c, proposal_id, review_token)
            if decision == "approve":
                self._check_proposal_evidence(c, row)
            now = utc_now()
            if decision == "approve":
                c.execute(
                    """INSERT INTO memories(key,value,source,created_at,updated_at) VALUES (?,?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value,source=excluded.source,updated_at=excluded.updated_at""",
                    (row["key"], row["value"], "approved_import:" + proposal_id, now, now),
                )
            c.execute(
                "UPDATE memory_proposals SET status=?,reviewed_at=? WHERE id=?",
                ("approved" if decision == "approve" else "rejected", now, proposal_id),
            )
            c.execute(
                "INSERT INTO import_events(import_id,action,detail,created_at) VALUES (NULL,?,?,?)",
                (
                    "memory_" + decision,
                    json.dumps(
                        {
                            "proposal_id": proposal_id,
                            "record_id": row["record_id"],
                            "previous_value": row["current_value"],
                            "key": row["key"],
                            "value": row["value"],
                            "revision": row["revision"],
                        }
                    ),
                    now,
                ),
            )
        return {"ok": True, "status": "approved" if decision == "approve" else "rejected"}

    def summary(self):
        with snapshot(self.db, "import_summary") as (c, cache):
            if "summary" not in cache:
                categories = c.execute(
                    "SELECT platform,kind,count(*) AS records FROM import_records GROUP BY platform,kind"
                ).fetchall()
                cache["summary"] = {
                    "imports": c.execute("SELECT count(*) FROM imports").fetchone()[0],
                    "records": sum(row["records"] for row in categories),
                    "pending_memories": c.execute(
                        "SELECT count(*) FROM memory_proposals WHERE status='pending'"
                    ).fetchone()[0],
                    "categories": categories,
                }
            data = cache["summary"]
            return {**data, "categories": [dict(row) for row in data["categories"]]}
