"""Parameterized filters and bounded, attributed conversation windows."""

import re
from datetime import date, timedelta
from time import monotonic

from .archive_privacy import private_prefixes, visible_origins_sql
from .identity import OWNER_AUTHOR_SQL
from .inbox_text import HAS_CONTENT_SQL, message_body
from .search_query import expression

SELF_AUTHOR_SQL = "CASE WHEN r.kind='message' AND (" + OWNER_AUTHOR_SQL + ") THEN 1 ELSE 0 END"
FIELDS = """c.id,c.ordinal,c.start_line,c.end_line,c.text,d.path,d.sha256,d.mime_type,
 r.id AS record_id,r.title,r.platform,r.kind,r.author,r.role,r.occurred_at,r.thread_id,""" + (
    SELF_AUTHOR_SQL + " AS author_is_self"
)
JOINS = """ FROM chunks c JOIN documents d ON d.id=c.document_id
 LEFT JOIN import_records r ON r.document_id=d.id """
FILTERED_JOINS = """ FROM import_records r{index}
 CROSS JOIN documents d ON d.id=r.document_id
 CROSS JOIN chunks c ON c.document_id=d.id """
DATE_JOINS = FILTERED_JOINS.format(index=" INDEXED BY import_records_event_date")

# Prioritize exact titles before taking the shortlist. Otherwise a shorter
# conversation title can match enough mentions to crowd out the requested
# conversation before named_selection sees it.
_TITLE_PRIORITY = """CASE WHEN length(r.title)>=4 AND instr(lower(?),lower(r.title))>0
    THEN CASE WHEN r.title=? COLLATE NOCASE THEN 0 ELSE 1 END ELSE 2 END"""


# The project_members view expands entire linked exports and OCR children.
# Conversation windows contain only messages. Each is a direct member via a
# pin, a live project item, or an exact link. Probe those keys locally instead
# of rebuilding both UNIONs for every window. Keep the full view for searches
# that can return OCR pages inheriting their parent's membership.
_MESSAGE_MEMBER = """(
    EXISTS (SELECT 1 FROM project_records WHERE project_id=? AND record_id=r.id)
    OR r.id IN (SELECT record_id FROM project_items
                WHERE project_id=? AND status!='archived' AND record_id IS NOT NULL)
    OR EXISTS (SELECT 1 FROM project_links p WHERE p.project_id=? AND (
        (p.kind='thread' AND p.platform=r.platform AND p.value=r.thread_id)
        OR (p.kind='repository' AND p.platform=r.platform
            AND p.value=json_extract(r.metadata,'$.repository'))
        OR (p.kind='import' AND EXISTS (
            SELECT 1 FROM record_origins WHERE import_id=p.value AND record_id=r.id))))
)"""


def conversation_attribution(db, platform, thread_id, project_id=None):
    """Describe observed usernames, without guessing people or rewriting source IDs.

    Inspect at most 1,000 recent indexed rows plus a truncation probe. This is
    deliberately an observed-sender sample, never an export's complete membership.
    Applying scope after the raw cap also bounds mostly withdrawn/mismatched threads.
    """
    if not platform or not thread_id:
        return None
    if project_id is not None:
        filters_sql({"project_id": project_id})
    member = _MESSAGE_MEMBER if project_id else "1"
    member_args = [project_id] * 3 if project_id else []
    # Resolve ownership once per distinct (sender, role), not once per
    # message. Limit *before* filtering to bound work even for sparse projects.
    # A separate covering-index probe distinguishes exactly 1000 from more.
    with db.connect() as connection:
        visible = visible_origins_sql(connection)
        rows = connection.execute(
            f"""WITH sample AS MATERIALIZED (
                SELECT r.platform,r.author,r.role,r.kind,
                       coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0
                       AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0
                       AND ({visible}) AS eligible,
                       {member} AS in_scope
                FROM import_records r INDEXED BY records_thread_time
                WHERE r.platform=? AND r.thread_id=?
                ORDER BY julianday(r.occurred_at) DESC,r.id DESC LIMIT 1000
            ), observed AS MATERIALIZED (
                SELECT DISTINCT platform,author,role,kind FROM sample
                WHERE kind='message' AND eligible AND in_scope
            )
            SELECT NULL AS author, NULL AS role, 0 AS author_is_self,
                   EXISTS(SELECT 1 FROM import_records INDEXED BY records_thread_time
                          WHERE platform=? AND thread_id=? LIMIT 1 OFFSET 1000) AS truncated
            WHERE EXISTS(SELECT 1 FROM sample)
            UNION ALL
            SELECT r.author,r.role,{SELF_AUTHOR_SQL},0 FROM observed r""",
            (*member_args, platform, thread_id, platform, thread_id),
        ).fetchall()
    if not rows:
        return None
    senders = {}
    truncated = False
    for row in rows:
        if row["author"] is None:
            truncated = bool(row["truncated"])
            continue
        item = senders.setdefault(
            row["author"], {"author": row["author"], "is_self": False, "roles": set()}
        )
        item["is_self"] |= bool(row["author_is_self"])
        item["roles"].add(row["role"])
    names = sorted(senders)
    observed = [{**senders[name], "roles": sorted(senders[name]["roles"])} for name in names[:50]]
    return {
        "platform": platform,
        "thread_id": thread_id,
        "observed_senders": observed,
        "roster_basis": "observed_message_senders",
        "sample_limit": 1000,
        "sample_truncated": truncated,
        "has_more": truncated or len(names) > 50,
    }


def date_filter_sql(key, value):
    try:
        bound = date.fromisoformat(value)
        if key == "to_date":
            bound += timedelta(days=1)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Dates must use YYYY-MM-DD") from exc
    operator = ">=" if key == "from_date" else "<"
    return f"julianday(r.occurred_at) {operator} julianday(?)", bound.isoformat()


def date_filters_sql(filters):
    return [
        date_filter_sql(key, filters[key]) for key in ("from_date", "to_date") if filters.get(key)
    ]


def sparse_date_range(connection, dates, limit=4096):
    if not dates:
        return False
    clauses, bounds = zip(*dates, strict=True)
    return (
        connection.execute(
            "SELECT rowid FROM import_records r INDEXED BY import_records_event_date "
            "WHERE r.occurred_at IS NOT NULL AND " + " AND ".join(clauses) + " LIMIT 1 OFFSET ?",
            (*bounds, limit),
        ).fetchone()
        is None
    )


def matching_platforms(connection, filters):
    """Find platform prefixes for an exact conversation or author, without collecting record IDs.

    Both indexes are keyed by platform first. Walk only the distinct platform
    boundaries and probe one matching entry on each. Unusually diverse sources
    can still use the ordinary query without a synthetic platform predicate.
    Caller keeps this lookup and the final SELECT in one read transaction.
    """
    if filters.get("platform"):
        return None
    if filters.get("thread_id"):
        key, index = "thread_id", "records_thread_time"
    elif filters.get("author"):
        key, index = "author", "import_records_author"
    else:
        return None
    rows = connection.execute(
        f"""WITH RECURSIVE platforms(name) AS (
            SELECT min(platform) FROM import_records INDEXED BY {index}
            UNION ALL
            SELECT (SELECT min(platform) FROM import_records INDEXED BY {index}
                    WHERE platform>p.name)
            FROM platforms p WHERE p.name IS NOT NULL LIMIT 65
        )
        SELECT name,EXISTS(
            SELECT 1 FROM import_records INDEXED BY {index}
            WHERE platform=name AND {key}=?
        ) FROM platforms WHERE name IS NOT NULL""",
        (filters[key],),
    ).fetchall()
    if len(rows) > 64:
        return None
    return tuple(row[0] for row in rows if row[1])


def platform_predicate(platforms):
    return "r.platform IN (" + ",".join("?" for _ in platforms) + ")"


def filters_sql(filters=None):
    filters = {} if filters is None else filters
    allowed = {
        "platform",
        "author",
        "from_date",
        "to_date",
        "thread_id",
        "repository",
        "project_id",
    }
    if not isinstance(filters, dict) or set(filters) - allowed:
        raise ValueError("Unknown search filters")
    clauses, args = [], []
    for key, value in filters.items():
        if not isinstance(value, str) or len(value) > 500:
            raise ValueError("Filter values must be short strings")
        if not value:
            continue
        if key == "project_id":
            if not re.fullmatch("[0-9a-f]{32}", value):
                raise ValueError("Invalid project ID")
            clauses.append("r.id IN (SELECT record_id FROM project_members WHERE project_id=?)")
            args.append(value)
        elif key in {"from_date", "to_date"}:
            clause, bound = date_filter_sql(key, value)
            clauses.append(clause)
            args.append(bound)
        else:
            column = (
                "json_extract(r.metadata,'$.repository')" if key == "repository" else "r." + key
            )
            clauses.append(column + "=?")
            args.append(value)
    if (
        filters.get("from_date")
        and filters.get("to_date")
        and filters["from_date"] > filters["to_date"]
    ):
        raise ValueError("Start date must precede end date")
    clauses.append("coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0")
    clauses.append("coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0")
    return " AND ".join(clauses), args


# Interactive relevance search only. Library pagination keeps its complete
# result set and ordering. Never cap before applying visibility and scope.
RANK_WINDOW = 4096


def _dense(connection, terms):
    return (
        connection.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 1 OFFSET ?",
            (terms, RANK_WINDOW),
        ).fetchone()
        is not None
    )


def _indexed_scope(connection, filters):
    """Choose one indexed superset. Every original predicate remains in _window."""
    if filters.get("platform"):
        clauses, params = ["r.platform=?"], [filters["platform"]]
    elif filters.get("thread_id") or filters.get("author"):
        platforms = matching_platforms(connection, filters)
        if platforms is None:
            return None
        if not platforms:
            return "0", []
        clauses, params = [platform_predicate(platforms)], list(platforms)
    else:
        clauses, params = [], []
    for key in ("thread_id", "author"):
        if filters.get(key):
            clauses.append("r." + key + "=?")
            params.append(filters[key])
            break
    scope = " AND ".join(clauses)
    if (
        scope
        and not connection.execute(
            "SELECT 1 FROM import_records r WHERE " + scope + " LIMIT 1 OFFSET 65536", params
        ).fetchone()
    ):
        return scope, params
    # A globally sparse date can still span unrelated platforms. Only try
    # other indexes when the original platform or sender scope is too large.
    dates = date_filters_sql(filters)
    if sparse_date_range(connection, dates):
        clauses, params = zip(*dates, strict=True)
        return "r.occurred_at IS NOT NULL AND " + " AND ".join(clauses), params
    if repository := filters.get("repository"):
        clause = "json_extract(r.metadata,'$.repository')=?"
        if not connection.execute(
            "SELECT 1 FROM import_records r WHERE " + clause + " LIMIT 1 OFFSET 4096",
            [repository],
        ).fetchone():
            return clause, [repository]
    return None


def _scope_bounds(connection, filters):
    """Narrow dense FTS scans. Return None only for a proven empty scope."""
    selected = _indexed_scope(connection, filters)
    if not selected:
        return "", []
    scope, params = selected
    joined = (
        " FROM import_records r CROSS JOIN chunks c ON c.document_id=r.document_id WHERE " + scope
    )
    first, last, count = connection.execute(
        "SELECT min(c.id),max(c.id),count(*)" + joined, params
    ).fetchone()
    if not count:
        return None
    boundary = " AND chunks_fts.rowid BETWEEN ? AND ?"
    if count <= 4096 and last - first + 1 > max(512, count * 16):
        # A small interleaved scope may span an entire archive. Skip irrelevant
        # IDs before reading their chunks and metadata. Unary + prevents SQLite
        # from doing an FTS query (and recomputing BM25 statistics) per ID.
        return boundary + " AND +chunks_fts.rowid IN (SELECT c.id" + joined + ")", [
            first,
            last,
            *params,
        ]
    return boundary, [first, last]


def _ranked(connection, terms, query, where, args, limit, filters, *, deadline=None):
    # Ranking every document carrying an export header (for instance the word
    # "Instagram") otherwise takes millions of document reads. Keep just IDs
    # and scores in the window, then fetch text and attribution for the winners.
    # A lookahead distinguishes an exactly full search from a sampled one.
    dense = _dense(connection, terms)
    base = where, args
    if dense and filters:
        bounds = _scope_bounds(connection, filters)
        if bounds is None:
            return []
        extra, params = bounds
        where += extra
        args = [*args, *params]
    if deadline is not None:
        return _inbox_window(connection, terms, query, where, args, limit, base, deadline)
    if dense and not filters:
        # An archive may end with thousands of photo or attachment receipts.
        # Don't let them displace actual messages and documents from a sample.
        # Reject metadata-only rows before JSON and per-origin privacy checks.
        # An export can end in a very long consecutive run of media receipts.
        # Keep NULLs from the outer join so workspace documents still qualify.
        content = "(r.kind IS NULL OR r.kind NOT IN ('attachment','media','file')) AND " + where
        preferred = _window(connection, terms, query, content, args, limit)
        if preferred:
            for item in preferred:
                item["search_limited"] = True
            return preferred
    return _window(connection, terms, query, where, args, limit)


def _inbox_rows(c, where, args, ids):
    """Resolve locations in rank order with current visibility and sender checks."""
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    # Lead with the handful of chunk primary keys. Otherwise SQLite can
    # choose to scan an entire platform to fetch eight known locations.
    rows = c.execute(
        "SELECT " + FIELDS + " FROM chunks c CROSS JOIN documents d ON d.id=c.document_id "
        "CROSS JOIN import_records r INDEXED BY import_records_document ON r.document_id=d.id "
        f"WHERE c.id IN ({marks}) AND " + where,
        [*ids, *args],
    )
    by_id = {row["id"]: dict(row) for row in rows}
    return [by_id[key] for key in ids if key in by_id]


def _inbox_window(c, terms, query, where, args, limit, base, deadline):
    # Stream small batches of scores only. A slow disk can otherwise discard
    # every result at the hard SQL deadline, even after finding many matches.
    # Reserve time for reading the winners. An interrupted query still fails
    # explicitly if it never reaches a batch boundary.
    cursor = c.execute(
        f"""SELECT {_TITLE_PRIORITY}, bm25(chunks_fts),
                  coalesce(-julianday(r.occurred_at),0), c.id
           FROM chunks_fts CROSS JOIN chunks c ON c.id=chunks_fts.rowid
           CROSS JOIN import_records r INDEXED BY import_records_document ON r.document_id=c.document_id
           WHERE chunks_fts MATCH ? AND """
        + where
        + " ORDER BY chunks_fts.rowid DESC LIMIT ?",
        [query, query.strip(), terms, *args, RANK_WINDOW + 1],
    )
    ranked = []
    limited = False
    early_stop = False
    try:
        while batch := cursor.fetchmany(32):
            ranked.extend(map(tuple, batch))
            if len(ranked) > RANK_WINDOW:
                limited = True
                del ranked[RANK_WINDOW:]
                break
            if len(batch) < 32:
                break
            if monotonic() >= deadline - 0.3:
                limited = early_stop = True
                break
    finally:
        cursor.close()
    # Keep relevance first. When scores tie prefer the newer event, even
    # when the export arrived in reverse order. Keep chunk order within ties.
    ranked.sort()
    winners = {row[-1]: row[1] for row in ranked[:limit]}
    rows = _inbox_rows(c, *base, winners)
    for row in rows:
        row["rank"] = winners[row["id"]]
        if limited:
            row["search_limited"] = True
            row["ranking_limited"] = True
        if early_stop:
            row["time_limited"] = True
    return named_selection(rows, query)


def _window(connection, terms, query, where, args, limit):
    sql = (
        f"""
        WITH eligible AS MATERIALIZED (
            SELECT c.id AS chunk_id,bm25(chunks_fts) AS rank,julianday(r.occurred_at) AS event_time,
              {_TITLE_PRIORITY} AS title_priority,
              CASE WHEN r.kind IN ('attachment','media','file') THEN 1 ELSE 0 END AS media
            FROM chunks_fts CROSS JOIN chunks c ON c.id=chunks_fts.rowid
            LEFT JOIN import_records r ON r.document_id=c.document_id
            WHERE chunks_fts MATCH ? AND """
        + where
        + """
            ORDER BY chunks_fts.rowid DESC LIMIT ?
        ), best AS MATERIALIZED (
            SELECT * FROM (SELECT * FROM eligible ORDER BY chunk_id DESC LIMIT ?)
            ORDER BY title_priority,media,rank,event_time DESC,chunk_id LIMIT ?
        )
        SELECT """
        + FIELDS
        + """,best.rank,(SELECT count(*) FROM eligible) AS matched
        FROM best CROSS JOIN chunks c ON c.id=best.chunk_id
        CROSS JOIN documents d ON d.id=c.document_id
        LEFT JOIN import_records r ON r.document_id=c.document_id
        ORDER BY title_priority,media,best.rank,event_time DESC,chunk_id
        """
    )
    rows = []
    params = [query, query.strip(), terms, *args, RANK_WINDOW + 1, RANK_WINDOW, limit]
    for row in connection.execute(sql, params):
        item = dict(row)
        if item.pop("matched") > RANK_WINDOW:
            item["search_limited"] = True
        rows.append(item)
    return named_selection(rows, query)


def _narrow_terms(connection, fts):
    # expression() emits only quoted words separated by literal ORs. On a
    # broad fallback, prefer more specific words to ubiquitous header terms.
    # Probe postings directly, without reading matching documents.
    words = fts.split(" OR ")

    if len(words) < 2 or not _dense(connection, fts):
        return None
    selected = [term for term in words if not _dense(connection, term)]
    return " OR ".join(selected) if len(selected) < len(words) else None


def _inbox_fallback(fts):
    # Do not satisfy a missing topic with the importer's field labels alone.
    # Keep explicit standalone platform, role and field searches available.
    labels = {
        "title",
        "platform",
        "kind",
        "message",
        "messages",
        "author",
        "role",
        "time",
        "instagram",
        "github",
        "chatgpt",
        "user",
        "assistant",
    }
    topic = [term for term in fts.split(" OR ") if term.strip('"').casefold() not in labels]
    return " OR ".join(topic) or fts


def _prefer_topic_overlap(items, terms):
    # A single rare instruction word can outscore several topic words in
    # BM25. Rerank only the bounded fallback shortlist, preserving score
    # order on ties. Don't count the importer's generated field labels.
    words = {term.strip('"').casefold() for term in terms.split(" OR ")}
    if len(words) < 2 or len(items) < 2:
        return

    def overlap(row):
        fields = ((row.get(key) or "")[:500] for key in ("title", "author"))
        text = " ".join((*fields, message_body(row)[:1400]))
        return len(words.intersection(re.findall(r"[\w'-]+", text.casefold())))

    items.sort(key=overlap, reverse=True)


def _receipt_filter(c, prefix):
    # Archive members and loose files have different relative paths. A new
    # exclusion must cover both, including pins and already imported files.
    from .inbox_images import image_name
    from .inbox_organizer import visible

    private = private_prefixes(c)

    def permitted(path):
        name = path[len(prefix) :]
        return (
            bool(name)
            and not name.startswith(private)
            and not image_name(name)
            and all(part and visible(part) for part in name.split("/"))
        )

    c.create_function("inbox_receipt_visible", 1, permitted)


def lexical(db, query, limit=10, filters=None, *, inbox=None, owner_only=False, pinned_chunk=None):
    where, args = filters_sql(filters)
    fts = db._fts_query(query)
    if inbox is not None:
        if not fts:
            return []  # A scoped inbox search requires actual terms.
        prefix = str(inbox).rstrip("/") + "/"
        # Bound by the indexed receipt path. The slash excludes similarly
        # named sibling directories, and a range can use the input path index.
        where = "r.kind NOT IN ('attachment','media','file') AND " + where
        where += """ AND EXISTS (
            SELECT 1 FROM record_origins o INDEXED BY record_origins_record
            CROSS JOIN imports i ON i.id=o.import_id
            WHERE o.record_id=r.id AND i.status IN ('complete','partial')
              AND o.import_id IN (SELECT import_id FROM import_inputs WHERE path>=? AND path<?
                                  AND inbox_receipt_visible(path)))"""
        args.extend((prefix, prefix[:-1] + "0"))
    if owner_only:
        where += f" AND ({SELF_AUTHOR_SQL})=1"
    with db.connect() as c:
        deadline = None
        if inbox is not None:
            deadline = monotonic() + 1.25
            c.execute("PRAGMA busy_timeout=250")
            c.set_progress_handler(lambda: int(monotonic() >= deadline), 2000)
            if not c.in_transaction:
                c.execute("BEGIN")
            _receipt_filter(c, prefix)
        where += f" AND ({visible_origins_sql(c)})"
        if fts:
            where += f" AND ({HAS_CONTENT_SQL})"
        if inbox is not None:
            if pinned_chunk is not None:
                # A previously ranked hit is a hint, never authority. Reapply
                # the same Inbox, visibility, owner and platform predicates.
                ids = pinned_chunk if isinstance(pinned_chunk, tuple) else (pinned_chunk,)
                return _inbox_rows(c, where, args, ids)
        if fts:
            if not c.in_transaction:
                c.execute("BEGIN")

            def rank(terms):
                return _ranked(c, terms, query, where, args, limit, filters, deadline=deadline)

            strict = expression(query, "AND")
            if strict and strict != fts:
                preferred = rank(strict)
                if preferred:
                    return preferred
                if inbox is not None:
                    fts = _inbox_fallback(fts)
                specific = _narrow_terms(c, fts)
                preferred = rank(specific) if specific else []
                if not preferred:
                    preferred = rank(fts)
                _prefer_topic_overlap(preferred, fts)
                for item in preferred:
                    item["partial_match"] = True
                    item["search_limited"] = True
                return preferred
            return rank(fts)
        if query.strip():
            return []
        if not filters or not any(filters.values()):
            return []
        if not c.in_transaction:
            c.execute("BEGIN")
        platforms = matching_platforms(c, filters)
        if platforms is not None:
            if not platforms:
                return []
            where += " AND " + platform_predicate(platforms)
            args.extend(platforms)
        # Each nonempty filter requires a matching import record, so start with
        # indexed records rather than reading all chunks through a left join.
        filtered = FILTERED_JOINS.format(index="")
        dates = date_filters_sql(filters)
        order = " ORDER BY julianday(r.occurred_at) DESC,c.id DESC LIMIT ?"
        if dates:
            where += " AND r.occurred_at IS NOT NULL"
        keys = {key for key, value in filters.items() if value}
        if keys <= {"from_date", "to_date"}:
            # With only date constraints the event index is both selective
            # and ordered. A date predicate already excludes NULL timestamps.
            joins = DATE_JOINS
        elif keys <= {"platform", "author", "from_date", "to_date"}:
            # Check a bounded prefix of the event index before scanning a whole
            # platform. Use a strict cutoff so a large timestamp tie cannot
            # expand the prefix. All newer rows rank ahead of every omitted row.
            bounds = " AND ".join(clause for clause, _ in dates)
            boundary = c.execute(
                "SELECT julianday(r.occurred_at) FROM import_records r "
                "INDEXED BY import_records_event_date WHERE r.occurred_at IS NOT NULL"
                + (" AND " + bounds if bounds else "")
                + " ORDER BY julianday(r.occurred_at) DESC LIMIT 1 OFFSET 512",
                [value for _, value in dates],
            ).fetchone()
            if boundary and boundary[0] is not None:
                # Put the 512-record cutoff first. SQLite may otherwise seek
                # a broad from_date bound, then filter out millions of rows.
                recent = c.execute(
                    "SELECT "
                    + FIELDS
                    + DATE_JOINS
                    + " WHERE julianday(r.occurred_at)>? AND r.occurred_at IS NOT NULL AND "
                    + where
                    + order,
                    [boundary[0], *args, limit],
                ).fetchall()
                if len(recent) == limit:
                    return [dict(row) for row in recent]
            joins = DATE_JOINS if dates and boundary is None else filtered
        else:
            joins = DATE_JOINS if sparse_date_range(c, dates) else filtered
        return [
            dict(r)
            for r in c.execute(
                "SELECT " + FIELDS + joins + " WHERE " + where + order, [*args, limit]
            )
        ]


def named_selection(items, query):
    """A request naming a repository/record should not add unrelated export hits."""
    named = []
    for item in items:
        title = item.get("title") or ""
        explicit = (
            query.strip().casefold() == title.casefold()
            or (
                item.get("platform") == "github"
                and item.get("kind") == "repository"
                and re.search(r"\brepositor(?:y|ies)\b", query, re.I)
            )
            or "export record" in query.lower()
        )
        if (
            len(title) >= 4
            and explicit
            and re.search(r"(?<![\w-])" + re.escape(title) + r"(?![\w-])", query, re.I)
        ):
            named.append(item)
    return named or items


def neighbors(db, record_id, radius=2, project_id=None):
    """Chronological export context. Unknown dates cannot establish adjacency."""
    with db.connect() as c:
        visible = visible_origins_sql(c)
        row = c.execute(
            "SELECT platform,thread_id,occurred_at,kind FROM import_records r WHERE id=? "
            f"AND ({visible})",
            (record_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Record not found")
        if not row["thread_id"] or not row["occurred_at"] or row["kind"] != "message":
            return []
        output = []
        for op, order in [("<", "DESC"), (">", "ASC")]:
            scope = f"AND {_MESSAGE_MEMBER} " if project_id else ""
            part = [
                dict(r)
                for r in c.execute(
                    "SELECT id,title,author,role,occurred_at,substr(content,1,1400) AS content,platform,thread_id,"
                    + SELF_AUTHOR_SQL
                    + " AS author_is_self FROM import_records r WHERE platform=? AND thread_id=? AND kind='message' "
                    "AND coalesce(json_extract(metadata,'$.active_branch'),1)!=0 "
                    "AND coalesce(json_extract(metadata,'$.withdrawn'),0)=0 "
                    f"AND ({visible}) "
                    # The date range enables an expression-index seek. Keep the tuple
                    # comparison to choose the correct side of equal timestamps.
                    f"AND julianday(occurred_at) {op}= julianday(?) "
                    f"AND (julianday(occurred_at),id) {op} (julianday(?),?) "
                    + scope
                    + f"ORDER BY julianday(occurred_at) {order},id {order} LIMIT ?",
                    (
                        row["platform"],
                        row["thread_id"],
                        row["occurred_at"],
                        row["occurred_at"],
                        record_id,
                        *([project_id] * 3 if project_id else []),
                        radius,
                    ),
                )
            ]
            for item in part:
                item["author_is_self"] = bool(item["author_is_self"])
            output.extend(reversed(part) if op == "<" else part)
        return output
