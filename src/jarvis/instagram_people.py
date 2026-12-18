"""Local views of Instagram message authors and scoped transcript snapshots."""

import hashlib
import json
import os
import re
import stat
import uuid
from bisect import insort
from contextlib import contextmanager
from itertools import chain, groupby
from operator import itemgetter

from .identity import CONFIRMED_OWNER_AUTHOR_SQL
from .instagram_profiles import profile_name_match
from .read_snapshot import snapshot

ACTIVE = (
    "r.kind='message' "
    "AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0 "
    "AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0"
)
VISIBLE = ACTIVE + " AND r.author<>''"
THREAD = "FROM import_records r INDEXED BY records_thread_time WHERE r.platform='instagram'"
AUTHOR = "FROM import_records r INDEXED BY import_records_author WHERE r.platform='instagram'"
PAGE_SIZE = 30
COVERAGE_LIMIT = 100
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
RECEIPT = "complete.json"
SNAPSHOT_NAME = re.compile(r"snapshot-[a-f0-9]{32}")
RESERVED = {"", "unknown", "assistant", "system", "tool"}
AMBIGUOUS_NAMES = RESERVED | {"instagram user", "instagrammer", "deleted account", "deleted user"}


def is_ambiguous_sender(author, role):
    """A generic or unusable Instagram label cannot identify a person."""
    return (
        len(author) > 4096
        or "\x00" in author
        or " ".join(author.casefold().split()) in AMBIGUOUS_NAMES
        or role.strip().casefold() in RESERVED
    )


def is_unavailable_sender(author, role):
    """Instagram's placeholder can supply context within one reviewed thread only."""
    return (
        len(author) <= 4096
        and " ".join(author.casefold().split()) == "instagram user"
        and role.strip().casefold() not in RESERVED
    )


def _conversation_order(row):
    return -row["messages"], row["thread_id"]


def _thread_ids(db, after=None):
    """Jump past each full conversation in the thread index, including empty IDs."""
    while True:
        seek = " AND r.thread_id>?" if after is not None else ""
        row = db.execute(
            f"SELECT r.thread_id {THREAD}{seek} ORDER BY r.thread_id LIMIT 1",
            (after,) if after is not None else (),
        ).fetchone()
        if row is None:
            return
        after = row[0]
        yield after


def _key(value, field, limit=4096):
    if not isinstance(value, str) or not value or len(value) > limit or "\x00" in value:
        raise ValueError(f"Invalid Instagram {field}")
    return value


def _cursor(value):
    if not isinstance(value, str) or len(value) > 4096 or "\x00" in value:
        raise ValueError("Invalid Instagram page cursor")
    return value


def _filename(author, thread):
    slug = re.sub(r"[^a-z0-9]+", "-", author.lower()).strip("-")[:55] or "participant"
    fingerprint = hashlib.sha256(json.dumps([author, thread]).encode()).hexdigest()[:24]
    return f"{slug}--{fingerprint}.jsonl"


class InstagramPeople:
    def __init__(self, imports):
        self.database = imports.db
        self.home = imports.settings.home
        self.directory = self.home / "instagram-transcripts"

    @staticmethod
    def _coverage_rows(db):
        """Stream one summary per visible conversation under a single read snapshot."""
        # Read the thread index in order and group roles within one thread at a time.
        # This keeps the temporary sort local to that thread and never selects text.
        for thread in _thread_ids(db):
            rows = db.execute(
                "WITH by_role AS ("
                "SELECT r.platform,r.kind,r.author,r.role,count(*) AS messages "
                f"{THREAD} AND r.thread_id=? AND {ACTIVE} GROUP BY r.author,r.role) "
                f"SELECT r.author,r.role,r.messages,({CONFIRMED_OWNER_AUTHOR_SQL}) AS is_self "
                "FROM by_role r ORDER BY r.author",
                (thread,),
            )
            owner_labels = peer_labels = owner_messages = peer_messages = 0
            peer = None
            placeholder = False
            uncertain = not thread.strip() or len(thread) > 4096 or "\x00" in thread
            for author, roles in groupby(rows, key=itemgetter("author")):
                if not author:
                    # A nameless speaker disqualifies the thread even though their
                    # messages are excluded from the visible transcript counts.
                    uncertain = True
                    continue
                own = other = 0
                for row in roles:
                    if not row["is_self"] and is_unavailable_sender(author, row["role"]):
                        placeholder = True
                    elif is_ambiguous_sender(author, row["role"]):
                        uncertain = True
                    if row["is_self"]:
                        own += row["messages"]
                    else:
                        other += row["messages"]
                if own and other:
                    uncertain = True
                if own:
                    owner_labels += 1
                    owner_messages += own
                if other:
                    peer_labels += 1
                    peer_messages += other
                    peer = author
            if not (owner_messages or peer_messages):
                continue
            unavailable = placeholder and not uncertain and owner_labels == peer_labels == 1
            if not owner_labels:
                category = "owner_missing"
            elif uncertain or placeholder or owner_labels > 1 or peer_labels > 1:
                category = "ambiguous"
            elif not peer_labels:
                category = "owner_only"
            else:
                category = "direct"
            yield {
                "category": category,
                "uncertain": uncertain or placeholder,
                "unavailable": unavailable,
                "thread_id": thread,
                "peer": peer if category == "direct" or unavailable else None,
                "messages": owner_messages + peer_messages,
                "owner_messages": owner_messages,
                "peer_messages": peer_messages,
                "owner_labels": owner_labels,
                "peer_labels": peer_labels,
            }

    @staticmethod
    def _coverage_index(db, cache):
        """Share only bounded, non-message metadata across Library and Learning."""
        if "instagram.index" in cache:
            return cache["instagram.index"]
        totals = dict.fromkeys(
            (
                "messages",
                "owner_messages",
                "threads",
                "direct",
                "owner_only",
                "owner_missing",
                "ambiguous",
                "unavailable",
            ),
            0,
        )
        conversations = []
        unavailable_conversations = []
        # Learning samples the largest 18 direct conversations, preferring
        # later thread IDs at the cutoff. The UI's sort breaks ties the other way.
        sample_threads = []
        for row in InstagramPeople._coverage_rows(db):
            totals["threads"] += 1
            totals["messages"] += row["messages"]
            totals["owner_messages"] += row["owner_messages"]
            totals[row["category"]] += 1
            if row["unavailable"]:
                totals["unavailable"] += 1
                target = unavailable_conversations
            elif row["category"] == "direct":
                target = conversations
                insort(sample_threads, (row["messages"], row["thread_id"]))
                if len(sample_threads) > 18:
                    sample_threads.pop(0)
            else:
                continue
            entry = {
                key: row[key]
                for key in ("thread_id", "peer", "messages", "owner_messages", "peer_messages")
            }
            insort(target, entry, key=_conversation_order)
            if len(target) > COVERAGE_LIMIT:
                target.pop()
        result = (
            totals,
            conversations,
            unavailable_conversations,
            tuple(thread for _, thread in reversed(sample_threads)),
        )
        cache["instagram.index"] = result
        return result

    def coverage(self):
        with snapshot(self.database) as (db, cache):
            totals, conversations, unavailable, _ = self._coverage_index(db, cache)
            result = {
                **totals,
                "conversations": [row.copy() for row in conversations],
                "unavailable_conversations": [row.copy() for row in unavailable],
            }
            if profile_name_match(db, self.home, chain(conversations, unavailable), cache=cache):
                result["profile_name_match"] = True
            return result

    def authors(self, query="", after=""):
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Instagram author search must be 200 characters or fewer")
        after = _cursor(after)
        query = query.strip().casefold()
        matches = []
        with self.database.connect() as db:
            # Seek past each exact label through the existing platform/author index.
            # This avoids grouping or scrolling through every message on each search.
            for _ in range(250):
                row = db.execute(
                    f"SELECT r.author,{CONFIRMED_OWNER_AUTHOR_SQL} AS is_self {AUTHOR} "
                    f"AND r.author>? AND {VISIBLE} ORDER BY r.author LIMIT 1",
                    (after,),
                ).fetchone()
                if row is None:
                    return {"authors": matches, "next": None}
                after = row["author"]
                if len(after) <= 4096 and not row["is_self"] and query in after.casefold():
                    matches.append(after)
                    if len(matches) == PAGE_SIZE:
                        break
        return {"authors": matches, "next": after}

    def threads(self, author, after=""):
        author = _key(author, "sender")
        after = _cursor(after)
        with self.database.connect() as db:
            db.execute("BEGIN")
            rows = db.execute(
                f"SELECT DISTINCT r.thread_id {AUTHOR} AND r.author=? AND r.thread_id>? "
                f"AND {VISIBLE} AND NOT ({CONFIRMED_OWNER_AUTHOR_SQL}) "
                "ORDER BY r.thread_id LIMIT ?",
                (author, after, PAGE_SIZE + 1),
            ).fetchall()
            threads = [
                self._summary(self._participants(db, row[0]), author, row[0])
                for row in rows[:PAGE_SIZE]
            ]
        return {
            "threads": threads,
            "next": rows[PAGE_SIZE - 1][0] if len(rows) > PAGE_SIZE else None,
        }

    def _participants(self, db, thread):
        # A label can have both owner and non-owner roles. Evaluate identity
        # once per visible author and role, then merge roles with the same result.
        return db.execute(
            "WITH by_role AS ("
            "SELECT r.platform,r.kind,r.author,r.role,count(*) AS messages,min(r.title) AS title "
            f"{THREAD} AND r.thread_id=? AND {VISIBLE} GROUP BY r.author,r.role) "
            f"SELECT r.author,{CONFIRMED_OWNER_AUTHOR_SQL} AS is_self,"
            "sum(r.messages) AS messages,min(r.title) AS title FROM by_role r "
            "GROUP BY r.author,is_self",
            (thread,),
        ).fetchall()

    def _summary(self, participants, author, thread):
        peer = next(
            (row for row in participants if row["author"] == author and not row["is_self"]), None
        )
        if peer is None:
            raise ValueError("Instagram participant is unavailable in this thread")
        owners = [row for row in participants if row["is_self"]]
        peers = [row for row in participants if not row["is_self"]]
        # Confirmed aliases are one owner. Two distinct unverified labels always
        # remain distinct, including otherwise identical names in other threads.
        observed = bool(owners) + len(peers)
        return {
            "thread": thread,
            "title": peer["title"],
            "peer": author,
            "observed_participants": observed,
            "group": observed > 2,
            "owner_observed": bool(owners),
            "participants": [
                {
                    "author": row["author"],
                    "is_self": bool(row["is_self"]),
                    "messages": row["messages"],
                }
                for row in participants
            ],
            "messages": peer["messages"] + sum(row["messages"] for row in owners),
            "filename": _filename(author, thread),
        }

    def _messages(self, db, summary, *, after=None, limit=None):
        author = summary["peer"]
        thread = summary["thread"]
        owners = [r["author"] for r in summary["participants"] if r["is_self"]]
        # Use the live owner expression when identities conflict within a label.
        # Thread ordering uses the existing expression index, with unknown dates first.
        sql = (
            f"SELECT r.id AS record_id,r.author,r.occurred_at,r.content,"
            f"({CONFIRMED_OWNER_AUTHOR_SQL}) AS is_self {THREAD} "
            f"AND r.thread_id=? AND {VISIBLE} AND (r.author=?"
        )
        args = [thread, author]
        if owners:
            sql += f" OR ({CONFIRMED_OWNER_AUTHOR_SQL})"
        sql += ")"
        if limit is not None:
            if after is not None:
                cursor = db.execute(
                    "SELECT julianday(occurred_at),id FROM import_records "
                    "WHERE platform='instagram' AND thread_id=? AND id=?",
                    (thread, after),
                ).fetchone()
                if cursor is None:
                    raise ValueError("Instagram message page is unavailable")
                if cursor[0] is None:
                    sql += " AND (julianday(r.occurred_at) IS NOT NULL OR r.id>?)"
                    args.append(cursor[1])
                else:
                    sql += " AND (julianday(r.occurred_at),r.id)>(?,?)"
                    args.extend(cursor)
            # Keep previews bounded. The local snapshot streams full text.
            sql = sql.replace("r.content,", "substr(r.content,1,600) AS content,")
        sql += " ORDER BY julianday(r.occurred_at),r.id"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        return db.execute(sql, args)

    def messages(self, author, thread, after=None):
        author, thread = _key(author, "sender"), _key(thread, "thread")
        if after is not None and (
            not isinstance(after, str) or not re.fullmatch(r"[a-f0-9]{64}", after)
        ):
            raise ValueError("Invalid Instagram message cursor")
        with self.database.connect() as db:
            db.execute("BEGIN")
            summary = self._summary(self._participants(db, thread), author, thread)
            rows = self._messages(db, summary, after=after, limit=PAGE_SIZE + 1).fetchall()
        return {
            "summary": summary,
            "messages": [self._message(row) for row in rows[:PAGE_SIZE]],
            "next": rows[PAGE_SIZE - 1]["record_id"] if len(rows) > PAGE_SIZE else None,
        }

    @staticmethod
    def _message(row):
        return {**dict(row), "is_self": bool(row["is_self"])}

    @contextmanager
    def _transcript_root(self, *, create=False):
        home_fd = os.open(self.home, DIRECTORY_FLAGS)
        try:
            if create:
                try:
                    os.mkdir(self.directory.name, 0o700, dir_fd=home_fd)
                except FileExistsError:
                    pass
            root_fd = os.open(self.directory.name, DIRECTORY_FLAGS, dir_fd=home_fd)
            try:
                # The app home could predate this feature. Require a private transcript
                # directory even when it already existed outside JARVIS.
                if (os.fstat(root_fd).st_mode & 0o077) != 0:
                    raise ValueError("Instagram transcript directory must be private (mode 0700)")
                yield root_fd
            finally:
                os.close(root_fd)
        finally:
            os.close(home_fd)

    @contextmanager
    def _snapshot(self):
        with self._transcript_root(create=True) as root_fd:
            name = "snapshot-" + uuid.uuid4().hex
            os.mkdir(name, 0o700, dir_fd=root_fd)
            snapshot_fd = os.open(name, DIRECTORY_FLAGS, dir_fd=root_fd)
            try:
                yield self.directory / name, snapshot_fd
                os.fsync(root_fd)
            finally:
                os.close(snapshot_fd)

    @staticmethod
    @contextmanager
    def _publish(filename, directory_fd):
        partial = "." + filename + ".partial"
        fd = os.open(
            partial,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                yield output
                output.flush()
                os.fsync(output.fileno())
            os.link(
                partial,
                filename,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        finally:
            os.unlink(partial, dir_fd=directory_fd)

    def _write(self, db, summary, directory_fd):
        with self._publish(summary["filename"], directory_fd) as output:
            header = {"type": "thread", "platform": "instagram", **summary}
            output.write(json.dumps(header, ensure_ascii=False) + "\n")
            for record in self._messages(db, summary):
                message = {"type": "message", **self._message(record)}
                output.write(json.dumps(message, ensure_ascii=False) + "\n")

    def _write_receipt(self, directory_fd, files, messages):
        with self._publish(RECEIPT, directory_fd) as output:
            json.dump({"version": 1, "files": files, "messages": messages}, output)
            output.write("\n")
        os.fsync(directory_fd)

    @staticmethod
    def _read_receipt(root_fd, name):
        snapshot_fd = os.open(name, DIRECTORY_FLAGS, dir_fd=root_fd)
        try:
            if os.fstat(snapshot_fd).st_mode & 0o077:
                return None
            fd = os.open(RECEIPT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=snapshot_fd)
            with os.fdopen(fd, "rb") as receipt:
                marker = os.fstat(receipt.fileno())
                if not stat.S_ISREG(marker.st_mode) or marker.st_mode & 0o077:
                    return None
                raw = receipt.read(1025)
            if len(raw) > 1024:
                return None
            result = json.loads(raw)
            if not isinstance(result, dict) or set(result) != {"version", "files", "messages"}:
                return None
            if any(type(value) is not int or value < 0 for value in result.values()):
                return None
            if result["version"] != 1 or result["messages"] < result["files"]:
                return None
            return marker.st_mtime_ns, result["files"], result["messages"]
        finally:
            os.close(snapshot_fd)

    def latest_export(self):
        latest = None
        try:
            with self._transcript_root() as root_fd, os.scandir(root_fd) as entries:
                for entry in entries:
                    if not SNAPSHOT_NAME.fullmatch(entry.name):
                        continue
                    try:
                        receipt = self._read_receipt(root_fd, entry.name)
                    except (OSError, ValueError):
                        continue
                    if receipt is None:
                        continue
                    modified, files, messages = receipt
                    candidate = (modified, entry.name, files, messages)
                    if latest is None or candidate > latest:
                        latest = candidate
        except (OSError, ValueError):
            return None
        if latest is None:
            return None
        _, name, files, messages = latest
        return {"directory": str(self.directory / name), "files": files, "messages": messages}

    def export(self, author=None, thread=None, progress=None):
        if author is not None or thread is not None:
            author, thread = _key(author, "sender"), _key(thread, "thread")
        with self.database.connect() as db:
            db.execute("BEGIN")
            if thread is not None:
                summary = self._summary(self._participants(db, thread), author, thread)
                summaries = iter((summary,))
            else:
                summaries = self._all_summaries(db)
            files, messages = 0, 0
            with self._snapshot() as (path, directory_fd):
                directory_path = str(path)
                if progress:
                    progress(directory_path, files, messages)
                for summary in summaries:
                    self._write(db, summary, directory_fd)
                    files += 1
                    messages += summary["messages"]
                    if progress:
                        progress(directory_path, files, messages)
                self._write_receipt(directory_fd, files, messages)
        return {"directory": directory_path, "files": files, "messages": messages}

    def _all_summaries(self, db):
        after = ""
        while True:
            row = db.execute(
                f"SELECT r.thread_id {THREAD} AND r.thread_id>? AND {VISIBLE} "
                "ORDER BY r.thread_id LIMIT 1",
                (after,),
            ).fetchone()
            if row is None:
                return
            after = row["thread_id"]
            participants = self._participants(db, after)
            for author in sorted({row["author"] for row in participants if not row["is_self"]}):
                yield self._summary(participants, author, after)
