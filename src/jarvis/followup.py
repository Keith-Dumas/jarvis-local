"""Resolve narrow continuation requests to a recent completed user question."""

import json
import re
import uuid

from .database import utc_now
from .streaming import Cancelled

QUERY_LIMIT = 4000
USER_WINDOW = 20
CLARIFICATION = (
    "What would you like me to continue? Name the topic or question; "
    f"I couldn't resolve a topic from this chat's {USER_WINDOW} most recent user messages."
)
_FOLLOW_UP = re.compile(
    r"(?:please )?(?:continue|go on|keep going|tell me more|more|what next|"
    r"what's next|what should we do next)(?: please)?\s*[?!.]{0,3}"
)


def is_follow_up(prompt):
    """Full matches keep new topics and additional instructions independent."""
    clean = " ".join(prompt.casefold().replace("’", "'").split())
    return _FOLLOW_UP.fullmatch(clean) is not None


def resolve(database, conversation_id, prompt):
    """Read at most 20 user rows; fresh retrieval decides current eligibility.

    Interrupted or legacy requests stop the search, so a failed new topic cannot
    accidentally resume an older topic. Assistant replies, tool output and saved
    source snapshots never provide a query. The original anchor remains available
    as metadata while the actual search query is limited to 4,000 characters.
    """
    if not isinstance(prompt, str):
        raise ValueError("Follow-up prompt must be a string")
    with database.connect() as connection:
        connection.execute("BEGIN")
        return _resolve(connection, conversation_id, prompt)


def _resolve(connection, conversation_id, prompt):
    result = {
        "query": prompt[:QUERY_LIMIT],
        "mode": "prompt",
        "origin_turn_id": None,
        "origin_prompt": None,
    }
    if not is_follow_up(prompt):
        return result
    result.update(query="", mode="follow_up_unresolved")
    rows = connection.execute(
        "SELECT m.content,m.turn_id,t.status FROM messages m "
        "LEFT JOIN turns t ON t.id=m.turn_id "
        "WHERE m.conversation_id=? AND m.role='user' "
        "ORDER BY m.id DESC LIMIT ?",
        (conversation_id, USER_WINDOW),
    )
    for row in rows:
        if not row["turn_id"] or row["status"] != "complete":
            break
        anchor = row["content"]
        if is_follow_up(anchor):
            continue
        if not anchor.strip():
            break
        result.update(
            query=anchor[:QUERY_LIMIT],
            mode="follow_up",
            origin_turn_id=row["turn_id"],
            origin_prompt=anchor,
        )
        break
    return result


def prepare(database, conversation_id, prompt, cancel, requested):
    """Resolve a continuation and atomically publish only an unresolved reply.

    The clarification has no evidence or model answer. Resolution and turn
    creation share a transaction so the persisted route describes the exact
    conversation state used to choose it. Delivery uses the normal direct-answer
    lifecycle, including Stop and partial/error history.
    """
    if not is_follow_up(prompt):
        return resolve(database, conversation_id, prompt), None
    with database.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        if not connection.execute(
            "SELECT 1 FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone():
            raise ValueError("Conversation not found")
        retrieval = _resolve(connection, conversation_id, prompt)
        if retrieval["mode"] != "follow_up_unresolved":
            return retrieval, None
        route = {
            "model": None,
            "requested": requested,
            "reason": "No usable completed topic in the supported recent user-message window; no model inference.",
            "response_mode": "continuation_clarification",
            "task": "clarification",
            "fallback": False,
            "retrieval": retrieval,
        }
        turn_id, now = uuid.uuid4().hex, utc_now()
        if cancel.is_set():
            raise Cancelled("Turn cancelled")
        connection.execute(
            "INSERT INTO turns(id,conversation_id,status,route,sources,created_at) VALUES (?,?,'running',?,'[]',?)",
            (turn_id, conversation_id, json.dumps(route), now),
        )
        connection.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at,turn_id) VALUES (?,'user',?,?,?)",
            (conversation_id, prompt, now, turn_id),
        )
        connection.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?", (now, conversation_id)
        )
    return retrieval, (turn_id, route, [], CLARIFICATION)
