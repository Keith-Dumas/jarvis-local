"""Build locally reviewed training examples from current import records."""

import base64
import binascii
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import nullcontext
from time import monotonic

from .database import utc_now
from .identity import CONFIRMED_OWNER_AUTHOR_SQL, OwnerIdentityService
from .instagram_people import is_ambiguous_sender, is_unavailable_sender
from .knowledge import SELF_AUTHOR_SQL, filters_sql

PREFIX = "learning_example:"
END = "learning_example;"
MAX_REVIEWS = 2000
MAX_SCAN = 250
MAX_SCOPED_SORT = 65_536
MAX_TEXT = 800
MAX_QUOTE = 450
MAX_PAGE = 50
MAX_INSTAGRAM_REPLY_HOURS = 6
INSTAGRAM_EVENT = re.compile(
    r"(?:reacted .{1,16} to (?:your |a )?message|liked (?:your |a )message|"
    r"sent an attachment|shared a profile|started (?:an audio call|a video (?:call|chat))|"
    r"the video chat ended)\.?",
    re.I,
)
ID = re.compile(r"[0-9a-f]{64}\Z")
EXAMPLE_ID = re.compile(r"(?:style|grounded|recall):[0-9a-f]{64}\Z")
SENSITIVE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[a-zA-Z0-9_]{16,}|github_pat_[a-zA-Z0-9_]{16,}|"
    r"sk-(?:proj-)?[a-zA-Z0-9_-]{16,}|(?:AKIA|ASIA)[0-9A-Z]{16})\b|"
    # Match natural-language disclosures and quoted configuration keys.
    # Credentials can be short or begin with punctuation.
    r"\b(?:password|passcode|passphrase|api[_ -]?key|access[_ -]?token|client[_ -]?secret)"
    r"""\b["']?\s*(?:[:=]|is\b)\s*\S+""",
    re.I,
)
FIELDS = (
    "r.id,r.platform,r.kind,r.thread_id,r.author,r.role,r.occurred_at,r.created_at,"
    "julianday(r.occurred_at) AS chronology,"
    "substr(r.title,1,200) AS title,CASE WHEN instr(r.content,char(0))=0 "
    "THEN substr(r.content,1,801) END AS text,"
    "coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0 "
    "AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0 AS current,"
    "(coalesce(json_extract(r.metadata,'$.profile_share'),0)!=0 OR "
    "coalesce(json_extract(r.metadata,'$.profile_share_username'),'')!='') AS profile_share,"
    "substr(json_extract(r.metadata,'$.repository'),1,500) AS repository,"
    "(coalesce(json_extract(r.metadata,'$.non_text_parts'),0)>0 OR "
    "coalesce(json_array_length(r.metadata,'$.attachments'),0)>0) AS has_media,"
    + SELF_AUTHOR_SQL
    + " AS owner,("
    + CONFIRMED_OWNER_AUTHOR_SQL
    + ") AS confirmed_owner"
)


class Ineligible(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _id(value, pattern=ID):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Invalid source or example ID")
    return value


def _scope(filters):
    if filters is None:
        return {}
    if not isinstance(filters, dict) or set(filters) - {
        "platform",
        "author",
        "thread_id",
        "import_id",
        "project_id",
    }:
        raise ValueError("Unknown training-source filters")
    if any(
        not isinstance(value, str) or len(value) > (500 if key == "thread_id" else 120)
        for key, value in filters.items()
    ):
        raise ValueError("Source filters must be short strings")
    scope = {key: value.strip() for key, value in filters.items() if value.strip()}
    if "thread_id" in filters:
        if not filters["thread_id"].strip() or "\x00" in filters["thread_id"]:
            raise ValueError("Choose an exact conversation ID")
        scope["thread_id"] = filters["thread_id"]
    if "thread_id" in scope and "platform" not in scope:
        raise ValueError("Choose a platform to filter by exact conversation")
    if "author" in scope and "platform" not in scope:
        raise ValueError("Choose a platform to filter by exact sender")
    if "import_id" in scope:
        _id(scope["import_id"])
    filters_sql({key: value for key, value in scope.items() if key != "import_id"})
    return scope


def _scope_sql(scope):
    query = []
    args = []
    for key in ("platform", "author", "thread_id"):
        if key in scope:
            query.append(f"r.{key}=?")
            args.append(scope[key])
    if "import_id" in scope:
        query.append("EXISTS (SELECT 1 FROM record_origins WHERE import_id=? AND record_id=r.id)")
        args.append(scope["import_id"])
    if "project_id" in scope:
        # Style examples use message records. Check direct membership per row
        # without materializing all members of a linked chat or large export.
        query.append("""
            (EXISTS (SELECT 1 FROM project_records WHERE project_id=? AND record_id=r.id)
             OR EXISTS (SELECT 1 FROM project_items
                        WHERE project_id=? AND record_id=r.id AND status!='archived')
             OR EXISTS (SELECT 1 FROM project_links p WHERE p.project_id=? AND (
                (p.kind='thread' AND p.platform=r.platform AND p.value=r.thread_id)
                OR (p.kind='repository' AND p.platform=r.platform
                    AND p.value=json_extract(r.metadata,'$.repository'))
                OR (p.kind='import' AND EXISTS (
                    SELECT 1 FROM record_origins WHERE import_id=p.value AND record_id=r.id)))))
        """)
        args.extend([scope["project_id"]] * 3)
    return query, args


def _page_limit(limit):
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise ValueError("Invalid training example page size")
    return limit


def _cursor(scope, row):
    date = row["occurred_at"] if "thread_id" in scope else row["created_at"]
    return (
        base64.urlsafe_b64encode(json.dumps([_digest(scope), date, row["id"]]).encode())
        .decode()
        .rstrip("=")
    )


def _cursor_parts(scope, cursor):
    if not isinstance(cursor, str) or not 1 <= len(cursor) <= 512:
        raise ValueError("Invalid training source cursor")
    try:
        fingerprint, created_at, record_id = json.loads(
            base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        )
        if fingerprint != _digest(scope) or not isinstance(created_at, str) or len(created_at) > 80:
            raise ValueError
        return created_at, _id(record_id)
    except (TypeError, ValueError, binascii.Error) as exc:
        raise ValueError("Invalid cursor or changed training-source filters") from exc


def _text(value, maximum=MAX_TEXT):
    if (
        not isinstance(value, str)
        or not value.strip()
        or value.strip().startswith(("[Attachment or event;", "[Non-text message;", "[Attachment;"))
    ):
        raise Ineligible("no_text", "Choose a source with usable text")
    if len(value) > maximum or "\x00" in value or "<|" in value:
        raise Ineligible("text_limits", "Choose shorter text without model control markers")
    if SENSITIVE.search(value):
        raise Ineligible("possible_secret", "The example contains a possible credential")
    return value.strip()


def _record(row):
    return {
        key: row[key] for key in ("id", "platform", "thread_id", "author", "title", "occurred_at")
    }


def _example(kind, group, question, answer, records, **details):
    identity = (
        records[-1]["id"]
        if kind in {"style", "recall"}
        else _digest([records[-1]["id"], details["quote"], details["user_question"]])
    )
    result = {
        "id": f"{kind}:{identity}",
        "kind": kind,
        "group": group,
        "question": question,
        "answer": answer,
        "records": [_record(row) for row in records],
        **details,
    }
    result["revision"] = _digest(result)
    return result


def _same_revision(example, revision):
    if not isinstance(revision, str) or example["revision"] != revision:
        raise ValueError("This training example changed. Preview it again before deciding.")


def _instagram_event(row, text):
    # Some exports express automated actions as content, including the sender's
    # displayed name. Leave longer sentences and ordinary mentions alone.
    return bool(
        row["profile_share"]
        or INSTAGRAM_EVENT.fullmatch(text)
        or INSTAGRAM_EVENT.fullmatch(text.removeprefix("You "))
        or INSTAGRAM_EVENT.fullmatch(text.removeprefix(row["author"] + " "))
    )


def _instagram_exchange(connection, previous, target, question, answer, direct_threads, scope):
    # An unavailable account may supply context only in a deliberately chosen
    # thread. Its repeated display label cannot identify a person across chats.
    peer = previous["author"], previous["role"]
    if is_ambiguous_sender(target["author"], target["role"]) or (
        is_ambiguous_sender(*peer)
        and not (scope.get("thread_id") == target["thread_id"] and is_unavailable_sender(*peer))
    ):
        raise Ineligible("ambiguous_sender", "Choose an identifiable sender and conversation")
    if _instagram_event(previous, question) or _instagram_event(target, answer):
        raise Ineligible("export_event", "Choose written messages without Instagram events")
    if target["chronology"] - previous["chronology"] > MAX_INSTAGRAM_REPLY_HOURS / 24:
        raise Ineligible("long_gap", "Choose an Instagram reply within six hours")
    if previous["author"].strip().casefold() == target["author"].strip().casefold():
        raise Ineligible("ambiguous_thread", "The two Instagram sender labels are ambiguous")
    # Exports can reuse a thread identifier. At least one original archive must
    # contain both messages, including when they span split message_N.json files.
    shared = connection.execute(
        "SELECT 1 FROM record_origins a JOIN record_origins b ON b.import_id=a.import_id"
        " WHERE a.record_id=? AND b.record_id=? LIMIT 1",
        (previous["id"], target["id"]),
    ).fetchone()
    if shared is None:
        raise Ineligible("different_archive", "The messages do not share an Instagram export")

    # Check the entire visible thread, even outside the selected account or
    # project. A third label might be another person or an owner alias. A
    # sample cannot distinguish either case from a two-person exchange.
    thread = target["thread_id"]
    if thread not in direct_threads:
        third = connection.execute(
            "SELECT 1 FROM import_records r INDEXED BY records_thread_time"
            " WHERE r.platform='instagram' AND r.thread_id=?"
            " AND NOT ((r.author=? AND r.role=?) OR (r.author=? AND r.role=?))"
            " AND r.kind='message'"
            " AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0"
            " AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0"
            " ORDER BY julianday(r.occurred_at) DESC,r.id DESC LIMIT 1",
            (thread, *peer, target["author"], target["role"]),
        ).fetchone()
        direct_threads[thread] = third is None
    if not direct_threads[thread]:
        raise Ineligible("ambiguous_thread", "Choose a conversation with exactly two senders")


class LearningDataset:
    def __init__(self, db):
        self.db = db

    def accounts(self):
        aliases = OwnerIdentityService(self.db).snapshot()["aliases"]
        with self.db.connect() as connection:
            rows = connection.execute(
                "SELECT platform,author FROM import_identities ORDER BY platform,author LIMIT 100"
            ).fetchall()
        return {"linked_accounts": [dict(row) for row in rows], "owner_aliases": aliases}

    @staticmethod
    def _record(connection, record_id, scope, extra="", params=()):
        clauses, args = _scope_sql(scope)
        where = " AND ".join(["r.id=?", *clauses])
        row = connection.execute(
            "SELECT " + FIELDS + extra + " FROM import_records r WHERE " + where,
            (*params, _id(record_id), *args),
        ).fetchone()
        if not row or not row["current"]:
            raise Ineligible(
                "source_unavailable",
                "This source is withdrawn, missing or outside the selected scope",
            )
        return row

    @classmethod
    def _style(cls, connection, target, scope, direct_threads):
        if not target["current"]:
            raise Ineligible("source_unavailable", "This reply has been withdrawn or is inactive")
        if target["kind"] != "message" or not target["confirmed_owner"]:
            raise Ineligible("sender_unconfirmed", "Choose a reply from a confirmed owner account")
        if not target["thread_id"] or target["chronology"] is None:
            raise Ineligible("no_context", "This reply has no reliable conversation time")
        answer = _text(target["text"])
        # Read the literal neighboring messages first. Skipping an intervening
        # reply, ambiguous timestamp or private/withdrawn record creates false pairs.
        before = connection.execute(
            "SELECT " + FIELDS + " FROM import_records r INDEXED BY records_thread_time"
            " WHERE r.platform=? AND r.thread_id=? AND kind='message'"
            " AND julianday(r.occurred_at)<=julianday(?) AND r.id!=?"
            " ORDER BY julianday(r.occurred_at) DESC,r.id DESC LIMIT 2",
            (target["platform"], target["thread_id"], target["occurred_at"], target["id"]),
        ).fetchall()
        if (
            not before
            or before[0]["chronology"] == target["chronology"]
            or (len(before) == 2 and before[0]["chronology"] == before[1]["chronology"])
        ):
            raise Ineligible("no_context", "There is no unambiguous preceding message")
        previous = cls._record(
            connection, before[0]["id"], {k: v for k, v in scope.items() if k != "author"}
        )
        if (
            previous["owner"]
            or previous["role"].lower() in {"unknown", "system", "tool"}
            or (previous["author"].strip().lower() in {"", "unknown", "system", "tool"})
        ):
            raise Ineligible("no_context", "The preceding message has no distinct sender")
        question = _text(previous["text"])
        if target["platform"] in ("chatgpt", "instagram") and (
            target["has_media"] or previous["has_media"]
        ):
            raise Ineligible("has_media", "Choose text-only messages without attachments")
        if target["platform"] == "chatgpt" and (
            target["role"] != "user" or previous["role"] != "assistant"
        ):
            raise Ineligible("no_context", "Choose an unambiguous text reply to GPT")
        if target["platform"] == "instagram":
            _instagram_exchange(
                connection, previous, target, question, answer, direct_threads, scope
            )
        if question.casefold() == answer.casefold():
            raise Ineligible("duplicate", "The reply repeats the preceding message")
        group = "source:thread:" + _digest([target["platform"], target["thread_id"]])
        return _example("style", group, question, answer, [previous, target])

    @classmethod
    def _grounded(cls, connection, record_id, quote, question, answer):
        quote = _text(quote, MAX_QUOTE)
        question = _text(question, 300)
        answer = _text(answer)
        row = cls._record(
            connection,
            record_id,
            {},
            ",instr(r.content,?) AS found_quote,"
            "(SELECT min(o.import_id) FROM record_origins o WHERE o.record_id=r.id) AS import_id",
            (quote,),
        )
        if not row["found_quote"] or row["kind"] in {"attachment", "media", "file"}:
            raise Ineligible(
                "missing_quote", "Provide an exact quote from current indexed source text"
            )
        if row["repository"]:
            group = "source:repository:" + _digest(row["repository"].casefold())
        elif row["thread_id"]:
            group = "source:thread:" + _digest([row["platform"], row["thread_id"]])
        else:
            group = "source:import:" + (row["import_id"] or row["id"])
        prompt = f"Source excerpt:\n{quote}\n\nQuestion: {question}"
        return _example(
            "grounded", group, prompt, answer, [row], quote=quote, user_question=question
        )

    def candidates(self, filters=None, limit=30, cursor=None, *, _connection=None):
        """Paginate a capped scan and show reasons skipped on this page."""
        scope, limit = _scope(filters), _page_limit(limit)
        criteria, args = _scope_sql(scope)
        by_thread = "thread_id" in scope
        if by_thread:
            # A reply without a known time cannot form a chronological pair.
            criteria.append("julianday(r.occurred_at) IS NOT NULL")
        if cursor is not None:
            date, record_id = _cursor_parts(scope, cursor)
            if by_thread:
                criteria.append("(julianday(r.occurred_at),r.id)<(julianday(?),?)")
                args.extend([date, record_id])
            else:
                criteria.append("r.created_at<=? AND (r.created_at<? OR r.id>?)")
                args.extend([date, date, record_id])
        scanned, candidates, excluded, seen = 0, [], Counter(), set()
        direct_threads = {}
        # The Instagram sampler pins a single snapshot across all conversations.
        with self.db.connect() if _connection is None else nullcontext(_connection) as connection:
            if _connection is None:
                connection.execute("BEGIN")
            connection.set_progress_handler(lambda: 1, 2_000_000)
            try:
                records = "import_records r"
                order = "r.created_at DESC,r.id"
                if by_thread:
                    records += " INDEXED BY records_thread_time"
                    order = "julianday(r.occurred_at) DESC,r.id DESC"
                elif "platform" in scope:
                    # A rare platform can be millions of steps past the front
                    # of the shared recent index. Sort small exact scopes by ID
                    # and timestamp before loading text and identity evidence.
                    index = "import_records_author" if "author" in scope else "import_records_kind"
                    filter_sql = "platform=? AND " + (
                        "author=?" if "author" in scope else "kind='message'"
                    )
                    probe_args = (scope["platform"],)
                    if "author" in scope:
                        probe_args += (scope["author"],)
                    large = connection.execute(
                        f"SELECT 1 FROM import_records INDEXED BY {index}"
                        f" WHERE {filter_sql} LIMIT 1 OFFSET {MAX_SCOPED_SORT}",
                        probe_args,
                    ).fetchone()
                    if large:
                        index = "import_records_platform_recent"
                    records += f" INDEXED BY {index}"
                where = " AND ".join(["r.kind='message'", *criteria])
                rows = connection.execute(
                    f"WITH selected AS MATERIALIZED (SELECT r.id FROM {records}"
                    f" WHERE {where} ORDER BY {order} LIMIT ?) SELECT {FIELDS}"
                    f" FROM selected s CROSS JOIN import_records r ON r.id=s.id ORDER BY {order}",
                    (*args, MAX_SCAN + 1),
                ).fetchall()
                # The broad-filter budget applies to page selection. An exact
                # two-sender check can exceed it in a long direct conversation,
                # but only scans that indexed conversation once per snapshot.
                deadline = monotonic() + 5
                connection.set_progress_handler(lambda: int(monotonic() >= deadline), 10_000)
                for row in rows[:MAX_SCAN]:
                    scanned += 1
                    try:
                        example = self._style(connection, row, scope, direct_threads)
                    except Ineligible as exc:
                        excluded[exc.reason] += 1
                        continue
                    fingerprint = _digest([example["question"], example["answer"]])
                    if fingerprint in seen:
                        excluded["duplicate"] += 1
                        continue
                    seen.add(fingerprint)
                    saved = self._saved(connection, example["id"])
                    state = "pending"
                    if saved:
                        state = (
                            saved["state"] if saved["revision"] == example["revision"] else "stale"
                        )
                    candidates.append({**example, "state": state})
                    if len(candidates) == limit:
                        break
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                    raise ValueError(
                        "This training-source filter is broad. Choose a platform, sender or smaller import."
                    ) from exc
                raise
            finally:
                connection.set_progress_handler(None, 0)
        cursor = _cursor(scope, rows[scanned - 1]) if len(rows) > scanned else None
        return {
            "candidates": candidates,
            "exclusions": dict(excluded),
            "next_cursor": cursor,
            "scanned": scanned,
        }

    @staticmethod
    def _saved(connection, example_id):
        row = connection.execute(
            "SELECT value FROM app_settings WHERE name=?", (PREFIX + example_id,)
        ).fetchone()
        return json.loads(row["value"]) if row else None

    def grounded(self, record_id, quote, question, answer):
        with self.db.connect() as connection:
            example = self._grounded(connection, record_id, quote, question, answer)
            saved = self._saved(connection, example["id"])
        state = saved["state"] if saved and saved["revision"] == example["revision"] else "pending"
        return {**example, "state": state}

    @staticmethod
    def _review(connection, example, settings, revision, decision):
        _same_revision(example, revision)
        if decision not in ("approve", "exclude"):
            raise ValueError("Choose approve or exclude")
        review = {
            "id": example["id"],
            "kind": example["kind"],
            "group": example["group"],
            "revision": example["revision"],
            "records": example["records"],
            "state": "approved" if decision == "approve" else "excluded",
            "reviewed_at": utc_now(),
            **settings,
        }
        name = PREFIX + example["id"]
        existing = connection.execute("SELECT 1 FROM app_settings WHERE name=?", (name,)).fetchone()
        if (
            not existing
            and connection.execute(
                "SELECT count(*) FROM app_settings WHERE name>=? AND name<?", (PREFIX, END)
            ).fetchone()[0]
            >= MAX_REVIEWS
        ):
            raise ValueError("Remove an older review to make room for this example")
        connection.execute(
            "INSERT INTO app_settings(name,value) VALUES (?,?)"
            " ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (name, json.dumps(review, ensure_ascii=False)),
        )
        return {**example, "state": review["state"], "reviewed_at": review["reviewed_at"]}

    def review_style(self, record_id, revision, decision, filters=None):
        scope = _scope(filters)
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            target = self._record(connection, record_id, scope)
            example = self._style(connection, target, scope, {})
            return self._review(connection, example, {"filters": scope}, revision, decision)

    def review_grounded(self, record_id, quote, question, answer, revision, decision):
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            example = self._grounded(connection, record_id, quote, question, answer)
            data = (
                {
                    "quote": example["quote"],
                    "user_question": example["user_question"],
                    "answer": example["answer"],
                }
                if decision == "approve"
                else {}
            )
            return self._review(connection, example, data, revision, decision)

    def remove(self, id, revision):
        _id(id, EXAMPLE_ID)
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            review = self._saved(connection, id)
            if not review:
                raise ValueError("This review no longer exists")
            _same_revision(review, revision)
            connection.execute("DELETE FROM app_settings WHERE name=?", (PREFIX + id,))
        return {"id": id, "removed": True}

    @classmethod
    def _current(cls, connection, saved, direct_threads):
        if saved["state"] == "excluded":
            return {
                k: v
                for k, v in saved.items()
                if k not in {"quote", "user_question", "answer", "filters"}
            }
        record_id = saved["records"][-1]["id"]
        try:
            if saved["kind"] == "recall":
                from .learning_recall import recall_example

                example = recall_example(cls._record(connection, record_id, {}))
            elif saved["kind"] == "style":
                target = cls._record(connection, record_id, saved["filters"])
                example = cls._style(connection, target, saved["filters"], direct_threads)
            else:
                example = cls._grounded(
                    connection, record_id, saved["quote"], saved["user_question"], saved["answer"]
                )
            _same_revision(example, saved["revision"])
            return {**example, "state": "approved", "reviewed_at": saved["reviewed_at"]}
        except ValueError:
            return {
                key: saved[key]
                for key in ("id", "kind", "revision", "records", "group", "reviewed_at")
            } | {"state": "stale"}

    def reviewed(self, limit=30, cursor=None):
        _page_limit(limit)
        after = PREFIX if cursor is None else PREFIX + _id(cursor, EXAMPLE_ID)
        with self.db.connect() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                "SELECT value FROM app_settings WHERE name>? AND name<? ORDER BY name LIMIT ?",
                (after, END, limit + 1),
            ).fetchall()
            direct_threads = {}
            examples = [
                self._current(connection, json.loads(row["value"]), direct_threads)
                for row in rows[:limit]
            ]
        next_cursor = examples[-1]["id"] if len(rows) > limit else None
        return {"examples": examples, "next_cursor": next_cursor}

    def training_pairs(self, limit=64, ids=None, connection=None):
        if type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError("Invalid training sample limit")
        if ids is not None:
            if not isinstance(ids, (tuple, list)) or len(ids) > 64:
                raise ValueError("Invalid selection of training example IDs")
            ids = list(dict.fromkeys(_id(id, EXAMPLE_ID) for id in ids))
        if connection is None:
            with self.db.connect() as owned_connection:
                owned_connection.execute("BEGIN")
                return self.training_pairs(limit, ids, owned_connection)
        if ids is None:
            rows = connection.execute(
                # Interleave the two priority archives, then fill with other sources.
                # Keep explicit ID snapshots below in their original order.
                """WITH eligible AS (
                    SELECT name,value,json_extract(value,'$.records[#-1].platform') AS platform,
                           json_extract(value,'$.reviewed_at') AS reviewed
                    FROM app_settings WHERE name>=? AND name<?
                      AND json_extract(value,'$.state')='approved'
                )
                SELECT value FROM eligible ORDER BY
                  CASE WHEN platform IN ('chatgpt','instagram') THEN
                    row_number() OVER (PARTITION BY platform ORDER BY reviewed DESC,name)
                    ELSE ? END,
                  CASE platform WHEN 'chatgpt' THEN 0 WHEN 'instagram' THEN 1 ELSE 2 END,
                  reviewed DESC,name LIMIT ?""",
                (PREFIX, END, MAX_REVIEWS + 1, MAX_REVIEWS),
            )
            saved = (json.loads(row["value"]) for row in rows)
        else:
            saved = (self._saved(connection, id) for id in ids)
        output, seen, direct_threads = [], set(), {}
        recall_prompts = set()
        for review in saved:
            if not review or review["state"] != "approved":
                continue
            example = self._current(connection, review, direct_threads)
            if example["state"] != "approved":
                continue
            fingerprint = _digest([example["question"], example["answer"]])
            if fingerprint in seen:
                continue
            if example["kind"] == "recall":
                # A dated question must not have competing targets across pages.
                if example["question"] in recall_prompts:
                    continue
                recall_prompts.add(example["question"])
            seen.add(fingerprint)
            output.append({key: example[key] for key in ("id", "group", "question", "answer")})
            if len(output) == limit:
                break
        return output
