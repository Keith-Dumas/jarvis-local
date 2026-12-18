"""Exact readback of narrowly requested reviewed facts, with immutable turn evidence."""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from .database import CURRENT_MEMORY_SQL, utc_now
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


def context_memories(database, query):
    tokens = words(query)
    keys = tuple(
        dict.fromkeys(
            key for item in TOPICS if tokens.intersection(item.words) for key in item.keys
        )
    )
    with database.connect() as connection:
        connection.execute("BEGIN")
        targeted = select(connection, keys)
        recent = [
            dict(row)
            for row in connection.execute(
                "SELECT id,key,value,source,updated_at FROM memories WHERE "
                + CURRENT_MEMORY_SQL
                + " ORDER BY updated_at DESC,id DESC LIMIT 100"
            )
        ]
    candidates = {row["id"]: row for row in [*recent, *targeted]}
    targets = {row["id"] for row in targeted}
    return sorted(
        candidates.values(),
        key=lambda row: (
            row["id"] in targets,
            len(tokens & words(row["key"] + " " + row["value"])),
            row["updated_at"],
            row["id"],
        ),
        reverse=True,
    )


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
