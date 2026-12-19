"""Local, on-demand writing guidance. Never interpolate message text in a prompt."""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from statistics import median
from time import monotonic

from .learning_dataset import PREFIX, LearningDataset
from .read_snapshot import snapshot

MAX_REVIEWS = 64
MIN_REPLIES = 5
MIN_THREADS = 2
# Require a direct request at the beginning of the current user turn. Quoted
# content, examples, generic writing requests and prior turns are not consent.
_REQUEST = re.compile(
    r"^\s*(?:(?:can|could|would) you )?(?:please )?"
    r"(?:write|rewrite|draft|compose|reply|respond|answer|rephrase)"
    r"(?: (?:this|it|that|(?:a|an|the|my|this) (?:reply|response|message|note|text|email|post)))?"
    r" (?:in my (?:writing )?(?:style|voice)|like me)(?=$|[\s:,.!?—-])",
    re.I,
)
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_EMOJI = re.compile("[\U0001f1e6-\U0001f1ff\U0001f300-\U0001faff\u2600-\u27bf]")


def _measure(connection):
    # Prefer different conversations before taking more from the same one.
    # Bound costly source rechecks even when there are many stale approvals.
    rows = connection.execute(
        """WITH approved AS (
           SELECT name,value,json_extract(value,'$.reviewed_at') AS reviewed,
                  json_extract(value,'$.group') AS thread
             FROM app_settings WHERE name>=? AND name<?
              AND json_extract(value,'$.state')='approved'
              AND json_extract(value,'$.kind')='style'
              AND json_extract(value,'$.records[#-1].platform') IN ('chatgpt','instagram')
        )
        SELECT value FROM approved
        ORDER BY row_number() OVER (PARTITION BY thread ORDER BY reviewed DESC,name),
                 reviewed DESC,name LIMIT ?""",
        (PREFIX + "style:", PREFIX + "style;", MAX_REVIEWS + 1),
    ).fetchall()
    checked_threads = {}
    approved = []
    for (raw,) in rows[:MAX_REVIEWS]:
        current = LearningDataset._current(connection, json.loads(raw), checked_threads)
        if current["state"] == "approved":
            approved.append((current["group"], current["answer"]))
    stats = measure_replies(approved)
    stats["stale"] = min(len(rows), MAX_REVIEWS) - len(approved)
    stats["limited"] = len(rows) > MAX_REVIEWS
    return stats


def measure_replies(items: Iterable[tuple[str, str]]):
    """Measure only the supplied owner targets, without consulting the library.

    Callers select approved rows in sample order. For an evaluation, omit all
    held-out conversations before calling, including when the sample is small.
    """
    seen, groups = set(), set()
    duplicate = cased = lower = emoji = punctuation = 0
    limited = False
    lengths = []
    for index, (group, reply) in enumerate(items):
        if index >= MAX_REVIEWS:
            limited = True
            break
        key = " ".join(unicodedata.normalize("NFKC", reply).casefold().split())
        if key in seen:
            duplicate += 1
            continue
        seen.add(key)
        groups.add(group)
        lengths.append(len(_WORD.findall(reply)))
        first = next((c for c in reply if c.lower() != c.upper()), "")
        cased += bool(first)
        lower += first.islower()
        emoji += bool(_EMOJI.search(reply))
        punctuation += reply.endswith((".", "?", "!", "…", "。", "？", "！"))
    count = len(lengths)
    return {
        "ready": count >= MIN_REPLIES and len(groups) >= MIN_THREADS,
        "min_replies": MIN_REPLIES,
        "min_threads": MIN_THREADS,
        "replies": count,
        "threads": len(groups),
        "duplicates": duplicate,
        "stale": 0,
        "limited": limited,
        "limit": MAX_REVIEWS,
        "median_words": median(lengths) if count else None,
        "lowercase_pct": round(100 * lower / cased) if cased else None,
        "emoji_pct": round(100 * emoji / count) if count else None,
        "punctuated_pct": round(100 * punctuation / count) if count else None,
    }


def profile(database):
    """Only aggregate numbers enter the cache. Any database commit invalidates them."""
    with snapshot(database, "writing_style") as (connection, cache):
        if "profile" not in cache:
            deadline = monotonic() + 5
            connection.set_progress_handler(lambda: int(monotonic() >= deadline), 10_000)
            try:
                cache["profile"] = _measure(connection)
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                    raise
                raise ValueError("Style review timed out. Try again after imports finish.") from exc
            finally:
                connection.set_progress_handler(None, 0)
        return dict(cache["profile"])


def prompt_hint(database, prompt):
    if not _REQUEST.match(prompt):
        return ""
    try:
        stats = profile(database)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, IndexError):
        return "The local writing profile is unavailable. Do not claim to have used it."
    return draft_hint(stats)


def draft_hint(stats):
    """Format the aggregate measurements from profile() or measure_replies()."""
    if not stats["ready"]:
        return (
            "There are too few approved examples to infer the user's writing style. "
            f"Suggest approving {MIN_REPLIES} different replies across {MIN_THREADS} "
            "conversations in Learning, then offer a neutral draft."
        )
    casing = stats["lowercase_pct"]
    return (
        f"For this draft only, loosely match the user's {stats['replies']} distinct approved "
        f"replies across {stats['threads']} conversations. "
        f"Median length {stats['median_words']} words. "
        + (f"{casing}% of first cased letters are lowercase. " if casing is not None else "")
        + f"{stats['punctuated_pct']}% end in sentence punctuation. "
        f"About {stats['emoji_pct']}% contain emoji. "
        "Follow the user's requested content, tone and length first. "
        "Do not add facts, quote examples or mention these measurements."
    )
