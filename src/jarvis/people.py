"""Private navigation labels and a bounded chronological view of dated text.

A link names one exact participant label inside one imported conversation.
It is never a statement about ownership, membership, or training consent.
"""

import heapq
import re
from itertools import islice
from uuid import uuid4

from .archive_privacy import visible_origins_sql
from .database import utc_now
from .instagram_people import is_ambiguous_sender
from .knowledge import SELF_AUTHOR_SQL, date_filters_sql

PAGE = 24
SCAN_LIMIT = 4096
SPARSE_LIMIT = 65536
MAX_LINKS = 64
VISIBLE = """
    r.occurred_at IS NOT NULL AND julianday(r.occurred_at) IS NOT NULL
    AND r.platform != 'files' AND r.kind NOT IN ('media','attachment','ocr_page')
    AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0
    AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0
"""
SENDER = "r.kind='message' AND r.role='participant' AND r.platform IN ('instagram','meta')"


def _identifier(value, length=32):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{" + str(length) + "}", value):
        raise ValueError("Invalid person, link or record ID")
    return value


def _named(row):
    author = row["author"]
    return (
        row["platform"] in {"instagram", "meta"}
        and row["kind"] == "message"
        and row["role"] == "participant"
        and not is_ambiguous_sender(author, row["role"])
        and " ".join(author.casefold().split())
        not in {"user", "facebook user", "meta user", "unavailable", "[deleted]", "deleted"}
        and 0 < len(row["thread_id"].strip()) <= 4096
        and "\x00" not in row["thread_id"]
    )


def _exists(c):
    return c.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='people_links'"
    ).fetchone()


def _prepare(c):
    c.execute("BEGIN IMMEDIATE")
    c.execute("""CREATE TABLE IF NOT EXISTS people_directory(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS people_links(
        id TEXT PRIMARY KEY, person TEXT NOT NULL REFERENCES people_directory(id),
        platform TEXT NOT NULL, thread_id TEXT NOT NULL, author TEXT NOT NULL,
        created_at TEXT NOT NULL, UNIQUE(platform,thread_id,author)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS people_links_person ON people_links(person)")


def link(db, *, record, confirmed, person=None, name=None):
    """Resolve the scope from the reviewed immutable source ID, never a wildcard."""
    _identifier(record, 64)
    if confirmed is not True or (person is None) == (name is None):
        raise ValueError("Confirm one existing person or provide a new display name")
    if person is not None:
        _identifier(person)
    elif (
        not isinstance(name, str)
        or not 1 <= len(name.strip()) <= 80
        or not name.strip().isprintable()
    ):
        raise ValueError("Choose a display name of 1 to 80 printable characters")
    with db.connect() as c:
        _prepare(c)
        row = c.execute(
            f"SELECT r.platform,r.thread_id,r.author,r.role,r.kind FROM import_records r "
            f"WHERE r.id=? AND {VISIBLE} AND {visible_origins_sql(c)}",
            (record,),
        ).fetchone()
        if not row or not _named(row):
            raise ValueError("Choose an active message with a named participant")
        scope = (row["platform"], row["thread_id"], row["author"])
        if c.execute(
            "SELECT 1 FROM people_links WHERE platform=? AND thread_id=? AND author=?", scope
        ).fetchone():
            raise ValueError("That sender is already linked in this conversation")
        if person is None:
            person = uuid4().hex
            c.execute(
                "INSERT INTO people_directory VALUES (?,?,?)", (person, name.strip(), utc_now())
            )
        elif not c.execute("SELECT 1 FROM people_directory WHERE id=?", (person,)).fetchone():
            raise ValueError("Person no longer available")
        elif (
            c.execute("SELECT count(*) FROM people_links WHERE person=?", (person,)).fetchone()[0]
            >= MAX_LINKS
        ):
            raise ValueError(f"Each person can have up to {MAX_LINKS} linked conversations")
        key = uuid4().hex
        c.execute("INSERT INTO people_links VALUES (?,?,?,?,?,?)", (key, person, *scope, utc_now()))
        return {"person": person, "link": key}


def unlink(db, *, person, link, confirmed):
    _identifier(person)
    _identifier(link)
    if confirmed is not True:
        raise ValueError("Confirm removing the sender link")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if (
            not _exists(c)
            or not c.execute(
                "DELETE FROM people_links WHERE id=? AND person=?", (link, person)
            ).rowcount
        ):
            raise ValueError("Link no longer available")
        removed = c.execute(
            "DELETE FROM people_directory WHERE id=? AND NOT EXISTS "
            "(SELECT 1 FROM people_links WHERE person=?)",
            (person, person),
        ).rowcount
        return {"removed_person": bool(removed)}


def directory(db):
    """Only manually confirmed labels. Never group the import table by author."""
    with db.connect() as c:
        if not _exists(c):
            return {"people": []}
        people = {}
        for row in c.execute("""SELECT p.id,p.name,l.id AS link,l.platform,l.thread_id,l.author
                FROM people_directory p JOIN people_links l ON l.person=p.id
                ORDER BY p.name COLLATE NOCASE,p.id,l.created_at,l.id"""):
            person = people.setdefault(
                row["id"], {"id": row["id"], "name": row["name"], "links": []}
            )
            person["links"].append(
                {key: row[key] for key in ("link", "platform", "thread_id", "author")}
            )
        return {"people": list(people.values())}


def _stream(c, dates, descending, boundary, platform, scope, author, visibility, *, sparse=False):
    """Read keys in index order. Prefer sorting a tiny source to scanning a huge one."""
    order, operator = ("DESC", "<") if descending else ("ASC", ">")
    key = "r.id" if scope else "r.rowid"
    index = "import_records_event_date"
    where = ["r.occurred_at IS NOT NULL", "julianday(r.occurred_at) IS NOT NULL"]
    args = []
    valid = visibility
    tests = []
    if scope:
        index = "records_thread_time"
        where.extend(["r.platform=?", "r.thread_id=?"])
        args.extend([scope["platform"], scope["thread_id"]])
        placeholders = ",".join("?" for _ in scope["authors"])
        valid += " AND " + SENDER + " AND r.author IN (" + placeholders + ")"
        tests.extend(scope["authors"])
    elif platform:
        # A rare platform or sender may have no records in the newest months.
        selected, params = "r.platform=?", [platform]
        if author:
            selected += " AND r.author=?"
            params.append(author)
        small_index = "import_records_author" if author else "import_records_kind"
        if not c.execute(
            f"SELECT 1 FROM import_records r INDEXED BY {small_index} WHERE {selected} LIMIT 1 OFFSET ?",
            (*params, SPARSE_LIMIT if sparse else SCAN_LIMIT),
        ).fetchone():
            index = small_index
            where.extend((selected, visibility))
            args.extend(params)
            valid = "1"
        elif sparse:
            return None
        else:
            valid += " AND " + selected
            tests.extend(params)
    for clause, bound in dates:
        where.append(clause)
        args.append(bound)
    if boundary:
        # Explicit date range also lets SQLite seek on the expression index.
        where.append(f"julianday(r.occurred_at) {operator}= ?")
        where.append(f"(julianday(r.occurred_at),{key}) {operator} (?,?)")
        args.extend([boundary["day"], boundary["day"], boundary["id" if scope else "rowid"]])
    return c.execute(
        f"""SELECT julianday(r.occurred_at) AS day,{key} AS tie,r.id,
            CASE WHEN {valid} THEN 1 ELSE 0 END AS visible
            FROM import_records r INDEXED BY {index} WHERE {" AND ".join(where)}
            ORDER BY julianday(r.occurred_at) {order},{key} {order} LIMIT ?""",
        (*tests, *args, (PAGE if valid == "1" else SCAN_LIMIT) + 1),
    )


def timeline(
    db, *, person="", platform="", author="", from_date="", to_date="", order="newest", after=""
):
    if order not in {"newest", "oldest"} or len(platform) > 64 or len(author) > 4096:
        raise ValueError("Invalid timeline filters")
    if author and (not platform or person):
        raise ValueError("Choose a source and all people before filtering by original sender")
    dates = date_filters_sql({"from_date": from_date, "to_date": to_date})
    if len(dates) == 2 and dates[0][1] >= dates[1][1]:
        raise ValueError("End date must be on or after the start date")
    descending = order == "newest"
    with db.connect() as c:
        c.execute("BEGIN")
        scopes = [None]
        if person:
            _identifier(person)
            if (
                not _exists(c)
                or not c.execute("SELECT 1 FROM people_directory WHERE id=?", (person,)).fetchone()
            ):
                raise ValueError("Person no longer available")
            # Renamed senders can share a thread. Walk it once, or an invisible
            # copy of the last row on a page can hide its visible twin.
            by_thread = {}
            for link in c.execute("SELECT * FROM people_links WHERE person=?", (person,)):
                if not platform or link["platform"] == platform:
                    key = (link["platform"], link["thread_id"])
                    by_thread.setdefault(key, []).append(link["author"])
            scopes = [
                {"platform": src, "thread_id": thread, "authors": names}
                for (src, thread), names in by_thread.items()
            ]
        boundary = None
        if after:
            boundary = c.execute(
                "SELECT rowid,id,julianday(occurred_at) AS day FROM import_records WHERE id=?",
                (_identifier(after, 64),),
            ).fetchone()
            if not boundary or boundary["day"] is None:
                raise ValueError("Timeline position expired. Refresh to start again.")
        visibility = VISIBLE + " AND " + visible_origins_sql(c)
        streams = [
            _stream(c, dates, descending, boundary, platform, s, author, visibility) for s in scopes
        ]
        # Bound total reads across links, including sparse and withdrawn messages.
        rows = heapq.merge(*streams, key=lambda r: (r[0], r[1]), reverse=descending)
        ids = []
        previous = cursor = ""
        for i, row in enumerate(islice(rows, SCAN_LIMIT + 1)):
            if i == SCAN_LIMIT or (row["visible"] and len(ids) == PAGE):
                cursor = previous
                break
            previous = row["id"]
            if row["visible"]:
                ids.append(previous)
        rows.close()
        for stream in streams:
            stream.close()
        # A moderately sized source can predate thousands of newer messages.
        # Retry via its own index only if the fast date walk produced a short page.
        # The index probe bounds the fallback, whose sort holds just PAGE+1 keys.
        if platform and not person and cursor and len(ids) < PAGE:
            fallback = _stream(
                c, dates, descending, boundary, platform, None, author, visibility, sparse=True
            )
            if fallback is not None:
                keys = [row["id"] for row in fallback]
                ids = keys[:PAGE]
                cursor = ids[-1] if len(keys) > PAGE else ""
        labels = _exists(c)
        events = []
        for record in ids:
            event = dict(
                c.execute(
                    f"""SELECT r.id,r.platform,r.kind,r.author,r.role,r.title,r.thread_id,r.occurred_at,
                    substr(r.content,1,241) AS excerpt,{SELF_AUTHOR_SQL} AS author_is_self
                    FROM import_records r WHERE r.id=?""",
                    (record,),
                ).fetchone()
            )
            event["linkable"] = _named(event)
            if event["linkable"] and labels:
                match = c.execute(
                    "SELECT person FROM people_links WHERE platform=? AND thread_id=? AND author=?",
                    (event["platform"], event["thread_id"], event["author"]),
                ).fetchone()
                if match:
                    event["person"] = match[0]
            events.append(event)
        return {"events": events, "next": cursor}


def senders(db, *, platform, prefix=""):
    """Suggest a few exact labels via index seeks, never grouping all messages."""
    if not platform or len(platform) > 64 or len(prefix) > 4096:
        raise ValueError("Choose a source and a valid prefix")
    authors = []
    with db.connect() as c:
        c.execute("BEGIN")
        visibility = VISIBLE + " AND " + visible_origins_sql(c)
        bound = prefix
        for i in range(36):
            op = ">" if i else ">="
            probe = c.execute(
                f"""SELECT author FROM import_records INDEXED BY import_records_author
                    WHERE platform=? AND author{op}? ORDER BY author LIMIT 1""",
                (platform, bound),
            ).fetchone()
            if not probe or not probe[0].startswith(prefix):
                break
            bound = probe[0]
            if not bound or len(bound) > 4096:
                continue
            # A stale sender should not force a full scan through withdrawn records.
            if c.execute(
                f"""WITH sample AS MATERIALIZED (
                    SELECT {visibility} AS active FROM import_records r INDEXED BY import_records_author
                    WHERE platform=? AND author=? LIMIT 8
                ) SELECT 1 FROM sample WHERE active LIMIT 1""",
                (platform, bound),
            ).fetchone():
                authors.append(bound)
                if len(authors) == 18:
                    break
    return {"authors": authors}
