"""Conversation-balanced review pages. Every choice is bound to the displayed text."""

import json
import re
import unicodedata
from heapq import nsmallest

from .instagram_people import InstagramPeople
from .learning_dataset import END, MAX_REVIEWS, PREFIX, _digest, _id, _record, _scope
from .read_snapshot import snapshot

# Keep the starter set short enough for manual review and a 64-token training pilot.
SKIP = re.compile(r"(?:https?://|www\.|[@#]|\d{3}|[<>]|[^\x20-\x7e])", re.I)
BATCH = 12


def instagram_sample(dataset):
    with snapshot(dataset.db) as (db, cache):
        if "instagram.review" in cache:
            examples = _read_sample(db, cache["instagram.review"])
        else:
            _, _, _, threads = InstagramPeople._coverage_index(db, cache)
            examples = _select_sample(dataset, db, threads)
            # Retain only source IDs and digests, never a private message or
            # title. Any commit (including a review decision) expires the list.
            cache["instagram.review"] = tuple(
                (
                    item["records"][0]["id"],
                    item["records"][1]["id"],
                    item["group"],
                    item["revision"],
                )
                for item in examples
            )
    return {"candidates": examples, "conversations": len({e["group"] for e in examples})}


def _read_sample(db, selection):
    """Rehydrate at most 24 rows, only on the unchanged, pinned SQLite snapshot."""
    if not selection:
        return []
    ids = [key for prompt, reply, _, _ in selection for key in (prompt, reply)]
    marks = ",".join("?" for _ in ids)
    records = {
        row["id"]: row
        for row in db.execute(
            "SELECT id,platform,thread_id,author,substr(title,1,200) AS title,occurred_at,"
            f"substr(content,1,801) AS text FROM import_records WHERE id IN ({marks})",
            ids,
        )
    }
    return [
        {
            "id": "style:" + reply,
            "kind": "style",
            "group": group,
            "revision": revision,
            "state": "pending",
            "question": records[prompt]["text"].strip(),
            "answer": records[reply]["text"].strip(),
            "records": [_record(records[prompt]), _record(records[reply])],
        }
        for prompt, reply, group, revision in selection
    ]


def _select_sample(dataset, db, threads):
    buckets = []
    seen = set()
    for thread in threads:
        if len(thread) > 500:
            continue
        scope = {"platform": "instagram", "thread_id": thread}
        page = dataset.candidates(scope, limit=30, _connection=db)
        bucket = []
        for example in page["candidates"]:
            prompt, answer = example["question"], example["answer"]
            if (
                example["state"] != "pending"
                or SKIP.search(prompt + answer)
                or not 3 <= len(prompt.split()) <= 13
                or not 3 <= len(answer.split()) <= 13
                or len(prompt) + len(answer) > 100
                or answer.casefold() in seen
            ):
                continue
            seen.add(answer.casefold())
            bucket.append(example)
            if len(bucket) == 2:
                break
        if bucket:
            buckets.append(bucket)
        if len(buckets) >= 6 and sum(map(len, buckets)) >= BATCH:
            break
    return [b[i] for i in range(2) for b in buckets if i < len(b)][:BATCH]


def approve_batch(dataset, items):
    """All or nothing, including when another window has excluded a shown reply."""
    if not isinstance(items, list) or not 1 <= len(items) <= BATCH:
        raise ValueError("Select between one and twelve displayed examples")
    seen, direct_threads = set(), {}
    with dataset.db.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for item in items:
            if not isinstance(item, dict) or set(item) != {"record_id", "revision", "filters"}:
                raise ValueError("Invalid review item")
            record_id = _id(item["record_id"])
            if record_id in seen or dataset._saved(db, "style:" + record_id):
                raise ValueError("A selection was repeated or already reviewed. Refresh the page.")
            seen.add(record_id)
            scope = _scope(item["filters"])
            target = dataset._record(db, record_id, scope)
            example = dataset._style(db, target, scope, direct_threads)
            dataset._review(db, example, {"filters": scope}, item["revision"], "approve")
    return {"approved": len(seen)}


def _wording(text):
    # Match the local writing profile's treatment of case, Unicode and whitespace.
    return _digest(" ".join(unicodedata.normalize("NFKC", text).casefold().split()))


def _current_approvals(dataset, db, cache, platform):
    """Only validated decisions can cover a conversation or match reply wording."""
    key = "approved." + platform
    if key not in cache:
        groups, replies, direct_threads = set(), set(), {}
        rows = db.execute(
            """SELECT value FROM app_settings WHERE name>=? AND name<?
               AND json_extract(value,'$.state')='approved'
               AND json_extract(value,'$.records[#-1].platform')=? LIMIT ?""",
            (PREFIX, END, platform, MAX_REVIEWS),
        )
        for (raw,) in rows:
            current = dataset._current(db, json.loads(raw), direct_threads)
            if current["state"] != "approved":
                continue
            # Keep whole conversations together even for a grounded or dated
            # example. Only owner style targets participate in the wording check.
            if current["group"].startswith("source:thread:"):
                groups.add(current["group"])
            if current["kind"] == "style":
                replies.add(_wording(current["answer"]))
        # Source edits and review decisions expire this pinned snapshot. Only
        # digests survive between pages, never prompts, replies or display names.
        cache[key] = (frozenset(groups), frozenset(replies))
    return cache[key]


def new_conversations(dataset, platform, model=None, cursor=None):
    """One pending reply per new conversation, keeping whole threads out of earlier trials."""
    from . import qwen4, qwen4_dataset

    if platform not in ("instagram", "chatgpt") or (
        model is not None and (not isinstance(model, str) or model not in qwen4.CHECKPOINTS)
    ):
        raise ValueError("Choose Instagram or ChatGPT and a supported checkpoint")
    if cursor is not None and (
        not isinstance(cursor, str) or not re.fullmatch("[0-9a-f]{64}", cursor)
    ):
        raise ValueError("Invalid conversation page")
    # Walk a limited batch of source threads, then release SQLite before starting
    # the offline tokenizer. A cursor refers to the last thread, never to a mutable offset.
    buckets = []
    with snapshot(dataset.db, "style-discovery") as (db, cache):
        reviewed, replies = _current_approvals(dataset, db, cache, platform)
        if platform == "instagram":
            if "threads" not in cache:
                cache["threads"] = tuple(
                    row["thread_id"]
                    for row in InstagramPeople._coverage_rows(db)
                    if row["category"] == "direct" and len(row["thread_id"]) <= 500
                )
            threads = cache["threads"]
        else:
            threads = (
                r[0]
                for r in db.execute(
                    """SELECT DISTINCT thread_id FROM import_records INDEXED BY records_thread_time
                WHERE platform='chatgpt' AND length(thread_id) BETWEEN 1 AND 500
                ORDER BY thread_id"""
                )
            )
        # Keep a single page and lookahead in memory, even for a huge archive.
        groups = ((_digest([platform, t]), t) for t in threads)
        # A ChatGPT prompt is often preceded by a long assistant response.
        # Scan more threads for brief pairs without inflating the output.
        page_size = 128 if platform == "chatgpt" else 32
        eligible = nsmallest(
            page_size + 1,
            (
                (key, t)
                for key, t in groups
                if (not cursor or key > cursor) and "source:thread:" + key not in reviewed
            ),
        )
        last = None
        for key, thread in eligible[:page_size]:
            last = key
            page = dataset.candidates(
                {"platform": platform, "thread_id": thread}, limit=24, _connection=db
            )
            bucket = []
            for pair in page["candidates"]:
                question, answer = pair["question"], pair["answer"]
                if (
                    pair["state"] != "pending"
                    or len(question) + len(answer) > 160
                    or re.search(r"https?://|www\.|[@#]|\d{3}|[<>]", question + " " + answer, re.I)
                ):
                    continue
                bucket.append({**pair, "repeated_reply": _wording(answer) in replies})
            if bucket:
                # Prefer substantive replies while rotating concise, Unicode
                # and longer conversational turns. Use stable ties across scans.
                goal = len(buckets) % 3

                def rank(example, goal=goal):
                    text = example["answer"]
                    preferred = (len(text) <= 14, not text.isascii(), len(text.split()) >= 4)[goal]
                    return (
                        example["repeated_reply"],
                        len(text.strip()) < 3,
                        not preferred,
                        abs(len(text) - (8, 18, 36)[goal]),
                        example["id"],
                    )

                # The preferred reply may exceed the 64-token limit once the
                # template and prompt are included. Keep short alternatives.
                preferred = min(bucket, key=rank)
                rest = sorted(
                    (pair for pair in bucket if pair is not preferred),
                    key=lambda pair: (len(pair["question"]) + len(pair["answer"]), rank(pair)),
                )
                buckets.append([preferred, *rest[:3]])
                if len(buckets) == BATCH:
                    break
    # One offline tokenizer call for at most 12 x 4 pending exchanges. No
    # automatic approval. If no reply fits, show the shortest with a warning.
    pool = [pair for bucket in buckets for pair in bucket]
    fit = qwen4_dataset.trial_fit(model, pool, []) if model and pool else None
    if fit:
        for pair, n in zip(pool, fit["lengths"], strict=True):
            pair["tokens"] = n
    choices, seen, skipped = [], set(), 0
    for bucket in buckets:
        if fit:
            limit = fit["limit"]
            # Keep usable alternatives ahead of overlong ones. Among fits,
            # prefer wording that has not already been approved on this source.
            bucket.sort(key=lambda pair: (max(0, pair["tokens"] - limit), pair["repeated_reply"]))
        else:
            # The top choice might already appear on this page. Preserve
            # the same preference for fresh wording among fallback replies.
            bucket.sort(key=lambda pair: pair["repeated_reply"])
        for pair in bucket:
            key = _wording(pair["answer"])
            if key in seen:
                continue
            seen.add(key)
            choices.append(pair)
            if fit and pair["tokens"] > fit["limit"]:
                skipped += 1
            break
    return {
        "candidates": choices,
        "conversations": len(choices),
        "already_covered": len(reviewed),
        "token_limit": fit["limit"] if fit else None,
        "over_limit": skipped,
        "next_cursor": last if last and eligible[-1][0] != last else None,
    }
