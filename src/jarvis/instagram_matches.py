"""Read-only cross-export evidence for the Accounts screen. Never infer ownership."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from itertools import islice
from time import monotonic

from .archive_privacy import private_prefixes
from .identity import CONFIRMED_OWNER_AUTHOR_SQL, _normalize, _read
from .importers.formats import generic_json, meta_text
from .instagram_people import ACTIVE, _cursor, _thread_ids, is_ambiguous_sender
from .instagram_profiles import MAX_PROFILE_BYTES, MESSAGE_PATH, PROFILE_PATHS
from .read_snapshot import snapshot

MAX_THREADS = 128
EDGE = 64
INTERIOR = 16
MAX_PROFILES = 64
MAX_PAIRS = 50
MAX_ORIGINS = 16
MAX_SECONDS = 4
MIN_EVENTS = 3
_CURRENT = (
    "coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0 "
    "AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0"
)
_ELIGIBLE = (
    f"{ACTIVE} AND r.role='participant' AND length(r.author) BETWEEN 1 AND 120 "
    "AND instr(r.author,char(0))=0"
)
_EXPORTED = "i.status IN ('complete','partial')"
# Select both ends so a busy thread can't monopolize the whole review.
_EDGES = " UNION ".join(
    "SELECT * FROM (SELECT id FROM import_records INDEXED BY records_thread_time "
    "WHERE platform='instagram' AND thread_id=?1 "
    f"ORDER BY julianday(occurred_at) {direction}, id {direction} LIMIT {EDGE})"
    for direction in ("ASC", "DESC")
)


# Long conversations may have been renamed in older exports. Seek directly
# into the time index at each quartile, without counting or scanning the
# intervening rows. The UNION removes duplicated ids for uneven timelines.
_INTERIOR = " UNION ".join(
    "SELECT * FROM (SELECT id FROM import_records INDEXED BY records_thread_time "
    "WHERE platform='instagram' AND thread_id=?1 AND julianday(occurred_at)>="
    f"(SELECT first_time + (last_time-first_time)*{fraction} FROM bounds) "
    f"ORDER BY julianday(occurred_at),id LIMIT {INTERIOR})"
    for fraction in ("0.25", "0.5", "0.75")
)
_SAMPLE = f"""
    WITH edges AS MATERIALIZED ({_EDGES}),
    bounds AS MATERIALIZED (
        SELECT min(julianday(r.occurred_at)) AS first_time,
               max(julianday(r.occurred_at)) AS last_time
        FROM edges e CROSS JOIN import_records r ON r.id=e.id
        HAVING count(*)={2 * EDGE}
    ),
    sample AS MATERIALIZED (SELECT id FROM edges UNION {_INTERIOR})
"""


def _usable(author, excluded):
    return (
        author.isprintable()
        and _normalize(author) not in excluded
        and not is_ambiguous_sender(author, "participant")
    )


def _profiles(db, private, excluded):
    """Match an indexed profile to its own current sender, never a split ZIP guessed by name."""
    profiles = defaultdict(list)
    rows = db.execute(
        "SELECT o.import_id, o.member, r.id, r.content FROM import_records r "
        "INDEXED BY import_records_kind CROSS JOIN record_origins o "
        "INDEXED BY record_origins_record ON o.record_id=r.id JOIN imports i ON i.id=o.import_id "
        "WHERE r.platform='documents' AND r.kind='record' AND o.locator='$' "
        f"AND o.member IN ({','.join('?' for _ in PROFILE_PATHS)}) "
        f"AND {_CURRENT} AND {_EXPORTED} AND lower(i.filename) LIKE '%.zip' "
        "AND length(CAST(r.content AS BLOB))<=? LIMIT ?",
        (*PROFILE_PATHS, MAX_PROFILE_BYTES, MAX_PROFILES + 1),
    ).fetchall()
    if len(rows) > MAX_PROFILES:
        # Suppress suggestions instead of silently ignoring a conflicting account.
        raise ValueError("Too many Instagram profiles for one comparison. Review senders manually.")
    for row in rows:
        if not row["member"].startswith(private):
            profiles[row["import_id"]].append(row)
    for archive, origins in profiles.items():
        if len(origins) != 1:
            continue
        row = origins[0]
        try:
            data = json.loads(row["content"])
            users = data["profile_user"]
            if not isinstance(users, list) or len(users) != 1:
                continue
            fields = users[0]["string_map_data"]
            name = meta_text(fields["Name"]["value"])
            handle = meta_text(fields["Username"]["value"])
            if (
                not 1 <= len(name) <= 120
                or not _usable(name, excluded)
                or not re.fullmatch(r"[A-Za-z0-9_.]{1,64}", handle)
                or not _usable(handle, excluded)
                or next(generic_json(data, row["member"])).id != row["id"]
            ):
                continue
        except (KeyError, IndexError, TypeError, ValueError, RecursionError):
            continue
        # The first 512 origins (ordered by content ID) sample this archive
        # independently of message chronology. No ZIP members are opened.
        sample = db.execute(
            "WITH sample AS MATERIALIZED (SELECT record_id,member FROM record_origins "
            "WHERE import_id=? ORDER BY record_id LIMIT 512) "
            f"SELECT r.id, s.member, ({CONFIRMED_OWNER_AUTHOR_SQL}) AS owner "
            "FROM sample s CROSS JOIN import_records r ON r.id=s.record_id "
            f"WHERE r.platform='instagram' AND {_ELIGIBLE} AND r.author=? "
            "AND coalesce(json_array_length(r.metadata,'$.attachments'),0)=0",
            (archive, name),
        )
        for message in sample:
            path = message["member"]
            if MESSAGE_PATH.fullmatch(path) and not path.startswith(private):
                yield name, handle.lower(), bool(message["owner"]), message["id"], archive
                break


def _origins(db, record, private):
    rows = db.execute(
        "SELECT o.import_id, o.member FROM record_origins o INDEXED BY record_origins_record "
        f"JOIN imports i ON i.id=o.import_id WHERE o.record_id=? AND {_EXPORTED} LIMIT ?",
        (record, MAX_ORIGINS + 1),
    ).fetchall()
    if len(rows) > MAX_ORIGINS:
        return set()
    return {r[0] for r in rows if not r[1].startswith(private)}


def _overlaps(db, thread, excluded, private):
    # Match an exact event within one thread. A shared peer, title or thread
    # alone is insufficient. A sample boundary cannot hide a third label at
    # the same instant because the second indexed seek covers all tie rows.
    anchors = db.execute(
        _SAMPLE + "SELECT r.id,r.author,r.occurred_at,r.content FROM sample s "
        "CROSS JOIN import_records r ON r.id=s.id "
        f"WHERE {_ELIGIBLE} AND ({CONFIRMED_OWNER_AUTHOR_SQL}) "
        "AND r.occurred_at IS NOT NULL AND length(CAST(r.content AS BLOB)) BETWEEN 20 AND 1024 "
        "AND coalesce(json_array_length(r.metadata,'$.attachments'),0)=0",
        (thread,),
    )
    for owner in anchors:
        text = owner["content"]
        instant = owner["occurred_at"]
        if (
            not _usable(owner["author"], excluded)
            or len(text.strip()) < 20
            or text.startswith("[Attachment or event")
        ):
            continue
        try:
            timestamp = datetime.fromisoformat(instant)
            if timestamp.tzinfo is None:
                continue
        except ValueError:
            continue
        peers = db.execute(
            f"SELECT r.id, r.author, ({CONFIRMED_OWNER_AUTHOR_SQL}) AS owner "
            "FROM import_records r INDEXED BY records_thread_time "
            "WHERE r.platform='instagram' AND r.thread_id=? AND julianday(r.occurred_at)=julianday(?) "
            f"AND r.occurred_at=? AND r.author<>? AND r.content=? AND {_ELIGIBLE} "
            "AND coalesce(json_array_length(r.metadata,'$.attachments'),0)=0 LIMIT 2",
            (thread, instant, instant, owner["author"], text),
        ).fetchall()
        if len(peers) != 1 or peers[0]["owner"] or not _usable(peers[0]["author"], excluded):
            continue
        candidate = peers[0]
        before = _origins(db, owner["id"], private)
        after = _origins(db, candidate["id"], private)
        if not before or not after or before & after:
            continue
        # Keep only the equality fingerprint long enough to deduplicate this request.
        yield (
            (owner["author"], candidate["author"]),
            (owner["id"], candidate["id"]),
            timestamp,
            hashlib.sha256(" ".join(text.casefold().split()).encode()).digest(),
            before,
            after,
        )


def _review(db, after):
    private = private_prefixes(db)
    config, _ = _read(db)
    excluded = {
        item["author"] for item in config["excluded_accounts"] if item["platform"] == "instagram"
    }
    accounts = defaultdict(dict)
    handles = defaultdict(set)
    for name, handle, owner, record, archive in _profiles(db, private, excluded):
        handles[_normalize(name)].add(handle)
        accounts[handle][archive] = (name, owner, record)
    examples = {}
    profile_counts = {}
    for profiles in accounts.values():
        anchors = {name: record for name, owner, record in profiles.values() if owner}
        for name, owner, record in profiles.values():
            if not owner:
                for anchor, source in anchors.items():
                    key = anchor, name
                    examples[key] = source, record
                    profile_counts[key] = len(profiles)

    times = defaultdict(set)
    texts = defaultdict(set)
    # Disjoint origins must hold for the *whole* evidence set. Otherwise
    # several alternating exports could corroborate both sides of a rename.
    origins = defaultdict(lambda: (set(), set()))
    threads = list(islice(_thread_ids(db, after), MAX_THREADS + 1))
    for thread in threads[:MAX_THREADS]:
        if not thread:
            continue
        for key, ids, instant, signature, earlier, later in _overlaps(
            db, thread, excluded, private
        ):
            origins[key][0].update(earlier)
            origins[key][1].update(later)
            if instant in times[key] or signature in texts[key]:
                continue
            times[key].add(instant)
            texts[key].add(signature)
            if len(times[key]) >= MIN_EVENTS:
                examples[key] = ids

    conflicts = {name for name, values in handles.items() if len(values) > 1}
    matches = []
    for key, ids in examples.items():
        anchor, name = key
        left, right = _normalize(anchor), _normalize(name)
        if key in origins and not origins[key][0].isdisjoint(origins[key][1]):
            continue
        if len(handles[left] | handles[right]) > 1:
            conflicts.add(right)
            continue
        if after and len(times[key]) < MIN_EVENTS:
            continue  # Profile-only suggestions were already shown on page one.
        matches.append(
            {
                "confirmed": anchor,
                "candidate": name,
                "confirmed_record": ids[0],
                "candidate_record": ids[1],
                "matching_events": len(times[key]),
                "matching_profiles": profile_counts.get(key, 0),
            }
        )
    matches = [m for m in matches if _normalize(m["candidate"]) not in conflicts]
    matches.sort(key=lambda m: (-m["matching_profiles"], -m["matching_events"], m["candidate"]))
    return {
        "matches": matches[:MAX_PAIRS],
        "profile_conflicts": len(conflicts),
        "profiles_checked": sum(len(records) for records in accounts.values()),
        "threads_checked": min(len(threads), MAX_THREADS),
        "limited": len(matches) > MAX_PAIRS,
        "next": threads[MAX_THREADS - 1] if len(threads) > MAX_THREADS else None,
    }


def compare(database, after=""):
    """One bounded SQLite snapshot. No originals, output data or settings are written."""
    with snapshot(database, "instagram_matches") as (db, _):
        deadline = monotonic() + MAX_SECONDS
        db.execute("PRAGMA busy_timeout=250")
        db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        try:
            return _review(db, _cursor(after))
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                raise ValueError("Instagram comparison timed out. Try again while idle.") from exc
            raise
        finally:
            db.set_progress_handler(None, 0)
