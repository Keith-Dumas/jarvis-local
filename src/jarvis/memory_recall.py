"""Exact readback of narrowly requested reviewed facts, with immutable turn evidence."""

import hashlib
import json
import re
import uuid
from collections import Counter
from dataclasses import dataclass

from .database import CURRENT_MEMORY_SQL, utc_now
from .search_query import STOP_WORDS
from .streaming import Cancelled


@dataclass(frozen=True)
class Topic:
    label: str
    keys: tuple[str, ...]
    words: tuple[str, ...]
    questions: str


TOPICS = (
    Topic("name", ("profile.name", "name"), ("name",), r"what(?: is|'s) my name"),
    Topic(
        "location",
        ("profile.location", "location", "home_location"),
        ("location", "live"),
        r"where do i live|what(?: is|'s) my (?:location|home location)",
    ),
    Topic(
        "editor preference",
        ("preferences.editor", "preferred_editor", "editor"),
        ("editor",),
        r"(?:what|which) editor do i prefer(?: for (?:editing|writing) code)?|what(?: is|'s) my (?:preferred editor|editor preference)",
    ),
    Topic(
        "employer",
        ("profile.employer", "employer"),
        ("employer",),
        r"where do i work|who(?: is|'s) my employer|what(?: is|'s) my employer",
    ),
    Topic(
        "occupation",
        ("profile.occupation", "occupation"),
        ("occupation",),
        r"what(?: is|'s) my occupation",
    ),
    Topic(
        "timezone",
        ("profile.timezone", "timezone", "time_zone"),
        ("timezone",),
        r"what(?: is|'s) my time ?zone",
    ),
    Topic(
        "website",
        ("profile.website", "website"),
        ("website",),
        r"what(?: is|'s) my website",
    ),
    Topic("approved memories", (), (), r"(?:show|list) my approved memories"),
)


def topic(query):
    # Full matches avoid reading a value as the answer to a request for advice,
    # a historical statement, a compound question, or an appended instruction.
    clean = " ".join(query.casefold().replace("’", "'").split())
    return next(
        (
            item
            for item in TOPICS
            if re.fullmatch("(?:" + item.questions + r")\s*[?!.]{0,3}", clean)
        ),
        None,
    )


def words(text):
    return set(re.findall(r"[^\W_]+", text.casefold()))


def snapshot(memory):
    line = json.dumps({k: memory[k] for k in ("key", "value", "source")}, ensure_ascii=False)
    label = "M" + hashlib.sha256(line.encode()).hexdigest()[:16]
    return line, {
        "source_id": label,
        "title": memory["key"],
        "path": "memory:" + memory["key"],
        "text": memory["value"],
        "start_line": 1,
        "end_line": 1,
        "line_basis": "approved personal memory snapshot",
        "context_kind": "personal_memory",
        "recorded_by": memory["source"],
        "memory_updated_at": memory["updated_at"],
    }


def select(connection, keys):
    if not keys:
        return []
    return [
        dict(row)
        for row in connection.execute(
            "SELECT id,key,value,source,updated_at FROM memories WHERE key IN ("
            + ",".join("?" for _ in keys)
            + ") AND "
            + CURRENT_MEMORY_SQL
            + " ORDER BY key",
            keys,
        )
    ]


# Additional recall is confined to approved facts. The full archive and
# proposed memories are never candidates here. The key index can resolve
# explicitly named facts even beyond the bounded free-text sample.
_RECENT = 100
_TAIL = 1024
_HEAD = 128
_GENERAL = STOP_WORDS | frozenset(
    "about again already anything approved assistant chat chats current data detail details "
    "earlier else everything fact facts find first forget give help inbox info information "
    "jarvis know last latest list look memories memory message messages need next note notes "
    "older other personal please prefer preference preferences preferred profile project projects "
    "recent recall record records remember said saved search some something stored summarize "
    "tell thing things today user value values want work write wrote new old any ask get use "
    "make add still now set all see once more much also used really learn version "
    "lets talk they even then here them try keep open only".split()
)


def _subjects(query):
    terms = set()
    explicit = set()
    for token in re.findall(r"\w+(?:[.-]\w+)*", query[:4000]):
        for word in re.findall(r"[^\W_]+", token.casefold()):
            if word in _GENERAL or word.isdecimal():
                continue
            if len(word) < 3 and not (len(word) == 2 and any(c.isdigit() for c in word)):
                continue
            terms.add(word)
            if len(token) <= 120:
                explicit.update((token, token.casefold()))
            if len(terms) >= 20 or len(explicit) >= 40:
                return terms, explicit
    return terms, explicit


def _older_window(connection):
    # No body index. Bound this additional pass on both sides of the rowid
    # index before revalidating approved imports. Values larger than the
    # entire prompt allocation cannot fit and must never be truncated.
    return connection.execute(
        """SELECT id,key,value,source,updated_at FROM memories WHERE id IN (
            SELECT id FROM (SELECT id FROM memories ORDER BY id DESC LIMIT ?)
            UNION ALL
            SELECT id FROM (SELECT id FROM memories ORDER BY id LIMIT ?)
        ) AND length(value)<=3000 AND """
        + CURRENT_MEMORY_SQL,
        (_TAIL, _HEAD),
    )


def context_memories(database, query):
    tokens = words(query)
    subjects, explicit = _subjects(query)
    keys = tuple(
        dict.fromkeys(
            key for item in TOPICS if tokens.intersection(item.words) for key in item.keys
        )
    )
    with database.connect() as connection:
        connection.execute("BEGIN")
        # Edits keep the original row ID. Preserve global recency independently
        # of the additional subject search. One lookahead avoids the extra
        # query entirely on small memory stores.
        recent = connection.execute(
            "SELECT id,key,value,source,updated_at FROM memories WHERE "
            + CURRENT_MEMORY_SQL
            + " ORDER BY updated_at DESC,id DESC LIMIT ?",
            (_RECENT + 1,),
        ).fetchall()
        candidates = {row["id"]: dict(row) for row in recent[:_RECENT]}
        candidates.update((row["id"], row) for row in select(connection, (*keys, *explicit)))
        if subjects and len(recent) > _RECENT:
            for row in _older_window(connection):
                if row["id"] not in candidates and subjects & words(
                    row["key"] + " " + row["value"]
                ):
                    candidates[row["id"]] = dict(row)

    # Common words in a run of similar notes should not outweigh a single
    # distinctive project or device name. Keep the fixed profile keys first.
    matches = {
        key: tokens & words(row["key"] + " " + row["value"]) for key, row in candidates.items()
    }
    frequencies = Counter(word for overlap in matches.values() for word in overlap)

    def rank(row):
        overlap = matches[row["id"]]
        return (
            row["key"] in keys,
            row["key"] in explicit,
            sum(4096 // frequencies[word] for word in overlap & subjects),
            len(overlap),
            row["updated_at"],
            row["id"],
        )

    return sorted(candidates.values(), key=rank, reverse=True)[:_RECENT]


def start_readback(database, conversation_id, query, selected, cancel, requested):
    # Select and publish the reviewed state in one write transaction. Later
    # profile edits cannot change the source snapshot attached to this turn.
    with database.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        if not connection.execute(
            "SELECT 1 FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone():
            raise ValueError("Conversation not found")
        overview = not selected.keys
        if overview:
            rows = connection.execute(
                "SELECT id,key,value,source,updated_at FROM memories WHERE "
                + CURRENT_MEMORY_SQL
                + " ORDER BY updated_at DESC,id DESC LIMIT 21"
            ).fetchall()
            memories = [dict(row) for row in rows[:20]]
            more = len(rows) > 20
        else:
            memories = select(connection, selected.keys)
        sources = [snapshot(row)[1] for row in memories]
        distinct = {row["value"] for row in memories}
        if not memories:
            answer = (
                "I don't have any current approved memories."
                if overview
                else f"I don't have a current approved memory for your {selected.label}."
            )
            answer += " This lookup does not check your imported records."
        elif overview:
            lines = ["Your approved memories (saved values):"]
            for row, source in zip(memories, sources):
                value = json.dumps(row["value"], ensure_ascii=False)
                key = json.dumps(row["key"], ensure_ascii=False)
                lines.append(f"- {key}: {value} [{source['source_id']}]")
            if more:
                lines.append(
                    "Showing the 20 most recent current facts. Open Memory to review more."
                )
            answer = "\n".join(lines)
        elif len(distinct) == 1:
            value = json.dumps(memories[0]["value"], ensure_ascii=False)
            labels = " ".join("[" + source["source_id"] + "]" for source in sources)
            answer = f"Your saved {selected.label} is: {value} {labels}"
        else:
            lines = [f"Your saved memories disagree about your {selected.label}:"]
            for row, source in zip(memories, sources):
                value = json.dumps(row["value"], ensure_ascii=False)
                lines.append(f"- {row['key']}: {value} [{source['source_id']}]")
            answer = "\n".join(lines)
        route = {
            "model": None,
            "requested": requested,
            "reason": "Read directly from approved memory; no model inference.",
            "response_mode": "approved_memory",
            "task": "memory",
            "fallback": False,
        }
        turn_id, now = uuid.uuid4().hex, utc_now()
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        connection.execute(
            "INSERT INTO turns(id,conversation_id,status,route,sources,created_at) VALUES (?,?,'running',?,?,?)",
            (turn_id, conversation_id, json.dumps(route), json.dumps(sources), now),
        )
        connection.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at,turn_id) VALUES (?,'user',?,?,?)",
            (conversation_id, query, now, turn_id),
        )
        connection.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id)
        )
    return turn_id, route, sources, answer
