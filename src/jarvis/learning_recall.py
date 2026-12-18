"""Propose short, dated recall questions. Only an exact review can make one trainable."""

import re
from collections import Counter
from datetime import date

from .instagram_people import is_ambiguous_sender
from .learning_dataset import (
    Ineligible,
    _cursor,
    _cursor_parts,
    _digest,
    _example,
    _id,
    _text,
)

SOURCES = {"chatgpt": "ChatGPT", "instagram": "Instagram"}
SCAN = 4096
PAGE = 12
# Deliberately use a complete, short statement. Avoid orphaned fragments of
# a pasted conversation, a hypothetical, or a message with a hidden attachment.
POSSESSION = re.compile(
    r"my (?P<topic>[a-z][\w +.-]{0,35}?) (?:is|are|was|were|has|have) .{2,}", re.I
)
ACTION = re.compile(
    r"i (?P<verb>prefer|like|love|use|own|have|want|need|enjoy|am using|am building|am working on) .{2,}",
    re.I,
)
SKIP = re.compile(
    r"[\r\n?@#<>\[\]{}\\]|\w+://|www\.|\d{6}|[.!;]\s|"
    r"\b(?:if|unless|pretend|imagine|suppose|hypothetically|password|passcode|token|"
    r"address|email|secret|phone|account|username|login|card number|pin|private key|"
    r"api key|credit card|ssn|social insurance|verification code)\b",
    re.I,
)


def recall_example(row):
    platform = row["platform"]
    if (
        platform not in SOURCES
        or not row["current"]
        or row["kind"] != "message"
        or not row["owner"]
        or not row["thread_id"]
        or row["profile_share"]
        or row["has_media"]
        or (platform == "chatgpt" and row["role"] != "user")
        or (
            platform == "instagram"
            and (not row["confirmed_owner"] or is_ambiguous_sender(row["author"], row["role"]))
        )
    ):
        raise Ineligible("source_unavailable", "Choose an active user message from this account")
    try:
        day = date.fromisoformat((row["occurred_at"] or "")[:10]).isoformat()
    except ValueError as exc:
        raise Ineligible("no_date", "A dated message is required") from exc
    quote = _text(row["text"], 145)
    if SKIP.search(quote):
        raise Ineligible("filtered", "Choose a short statement without private identifiers")
    if subject := POSSESSION.fullmatch(quote):
        topic = "about my " + subject["topic"]
    elif action := ACTION.fullmatch(quote):
        topic = "I " + action["verb"].lower()
    else:
        raise Ineligible("not_statement", "Choose an explicit first-person statement")
    question = f"What did I say {topic} on {SOURCES[platform]} ({day})?"
    # The question omits the answer. Keep the original voice and tense inside a
    # quotation so an old statement is never presented as an established fact.
    answer = f"You wrote “{quote}”"
    group = "source:thread:" + _digest([platform, row["thread_id"]])
    return _example("recall", group, question, answer, [row], quote=quote)


def drafts(dataset, platform, cursor=None):
    if not isinstance(platform, str) or platform not in SOURCES:
        raise ValueError("Choose ChatGPT or Instagram")
    scope = {"platform": platform, "kind": "recall"}
    args = [platform]
    extra = ""
    if cursor is not None:
        stamp, ident = _cursor_parts(scope, cursor)
        extra = " AND created_at<=? AND (created_at<? OR id>?)"
        args.extend([stamp, stamp, ident])
    candidates, seen, groups, exclusions = [], set(), set(), Counter()
    scanned = 0
    with dataset.db.connect() as connection:
        connection.execute("BEGIN")
        # Page by the indexed import order. Bound rows before reading bodies,
        # and load identity evidence only for plausible short statements.
        rows = connection.execute(
            "SELECT id,created_at,CASE WHEN kind='message' AND (platform!='chatgpt' OR role='user')"
            " AND (lower(substr(ltrim(content),1,2))='i ' OR lower(substr(ltrim(content),1,3))='my ')"
            " THEN 1 ELSE 0 END AS possible FROM import_records INDEXED BY import_records_platform_recent"
            " WHERE platform=?" + extra + " ORDER BY created_at DESC,id LIMIT ?",
            (*args, SCAN + 1),
        )
        following = last = None
        for row in rows:
            if scanned == SCAN or len(candidates) == PAGE:
                following = _cursor(scope, last)
                break
            scanned += 1
            last = row
            if not row["possible"]:
                continue
            try:
                item = recall_example(
                    dataset._record(connection, row["id"], {"platform": platform})
                )
            except Ineligible as exc:
                exclusions[exc.reason] += 1
                continue
            if dataset._saved(connection, item["id"]):
                exclusions["already_reviewed"] += 1
                continue
            if item["question"] in seen or item["quote"].casefold() in seen:
                exclusions["duplicate"] += 1
                continue
            seen.update((item["question"], item["quote"].casefold()))
            groups.add(item["group"])
            candidates.append({**item, "state": "pending"})
    return {
        "candidates": candidates,
        "conversations": len(groups),
        "scanned": scanned,
        "next_cursor": following,
        "exclusions": dict(exclusions),
        "platform": platform,
    }


def decide(dataset, items, decision):
    if (
        decision not in ("approve", "exclude")
        or not isinstance(items, list)
        or not 1 <= len(items) <= PAGE
    ):
        raise ValueError("Choose up to twelve displayed recall examples")
    with dataset.db.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for item in items:
            if not isinstance(item, dict) or set(item) != {"record_id", "revision"}:
                raise ValueError("Invalid recall review")
            row = dataset._record(connection, _id(item["record_id"]), {})
            example = recall_example(row)
            if dataset._saved(connection, example["id"]):
                raise ValueError("This message was already reviewed. Refresh the drafts.")
            dataset._review(connection, example, {}, item["revision"], decision)
    return {"reviewed": len(items)}
