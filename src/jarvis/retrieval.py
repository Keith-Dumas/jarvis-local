from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from contextlib import nullcontext
from time import monotonic
from typing import Any

from .database import Database
from .knowledge import conversation_attribution, filters_sql, lexical, named_selection, neighbors
from .ollama import OllamaClient, OllamaError
from .search_query import SearchLimit
from .semantic import search as semantic_search


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return -1.0
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if not norm_left or not norm_right:
        return -1.0
    return dot / (norm_left * norm_right)


TEXT_SECONDS = 1.25
SEMANTIC_SECONDS = 2.0
CONTEXT_SECONDS = 0.5


# Only narrow direct first-person questions. A mention of Instagram as a
# topic, quoted text or a question about another person is not a scope.
_PLATFORM = r"(?:on|in|from|to) (?:my )?(instagram|chatgpt|github)(?: (?:messages|chats|export))?"
# A short requested field ("which pickup gate") may precede the first-person
# verb. Keep the topic after the verb as the search key. The field need not
# occur verbatim in the reply, and it must never remove the sender filter.
_QUESTION = (
    r"(?:what|which)"
    r"(?: (?!(?:did|have|and|or|but|on|in|from|to|github|instagram|chatgpt) )[\w'-]+){0,4}"
)
_MODIFIER = r"(?:(?:last|recently|most recently|personally|explicitly) )?"
_OWNER_TOPIC = re.compile(
    rf"{_QUESTION} (?:(?:did i {_MODIFIER}(?:say|write|ask|post|mention|tell you|decide|confirm|approve|choose|agree)"
    rf"|have i {_MODIFIER}(?:said|written|asked|posted|mentioned|told you|decided|confirmed|approved|chosen|agreed)"
    r"|was my (?:last |latest )?decision)"
    rf"(?: {_PLATFORM})?|(?:did i (?:ask|tell)|have i (?:asked|told)) (chatgpt)) "
    rf"(?:about|regarding) (.+?)(?: {_PLATFORM})?",
    flags=re.I,
)
_OWNER_CHOICE = re.compile(
    rf"{_QUESTION} (?:did i {_MODIFIER}(?:decide|agree|confirm|choose|approve|authorize)"
    rf"|have i {_MODIFIER}(?:decided|agreed|confirmed|chosen|approved|authorized))"
    rf"(?: {_PLATFORM})? (?:on|for) (.+?)(?: {_PLATFORM})?",
    flags=re.I,
)
_SECOND_QUESTION = re.compile(
    r"(?:[,;] |(?:^| )(?:and|but|or) )(?:what|who|when|where|why|how|did|does|has|have) ",
    flags=re.I,
)


def owner_question(query):
    """Return a topic and optional source platform for explicit self recall."""
    if len(query) > 4000 or "\n" in query or "\r" in query:
        return None
    normalized = " ".join(query.split()).rstrip("?.!").strip()
    if "?" in normalized or _SECOND_QUESTION.search(normalized):
        return None
    match = _OWNER_TOPIC.fullmatch(normalized)
    if match:
        before, direct, topic, after = match.groups()
        before = before or direct
    else:
        # "Decide on X" uses "on" for the topic. Do not mistake a platform
        # alone ("on Instagram") for a search term or guess a missing topic.
        choice = _OWNER_CHOICE.fullmatch(normalized)
        if not choice or re.fullmatch(_PLATFORM, "on " + choice[2], re.I):
            return None
        before, topic, after = choice.groups()
    if before and after:
        return None
    return topic, (before or after or "").lower()


class _SearchRead:
    """One consistent read for ranking, identity and surrounding messages."""

    def __init__(self, database, connection):
        self._fts_query = database._fts_query
        self.connection = connection
        self.deadline = monotonic() + TEXT_SECONDS
        connection.execute("PRAGMA busy_timeout=250")
        connection.set_progress_handler(lambda: int(monotonic() >= self.deadline), 1000)
        if not connection.in_transaction:
            connection.execute("BEGIN")

    def connect(self):
        return nullcontext(self.connection)


def _temporary(exc):
    return (getattr(exc, "sqlite_errorcode", 0) & 255) in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_INTERRUPT,
    )


class Retriever:
    def __init__(self, database: Database, ollama: OllamaClient, embed_model: str):
        self.database = database
        self.ollama = ollama
        self.embed_model = embed_model

    def search(
        self,
        query: str,
        limit: int = 5,
        filters=None,
        include_context=True,
        semantic=True,
        *,
        owner_only=False,
    ) -> list[dict[str, Any]]:
        if (
            type(owner_only) is not bool
            or not isinstance(query, str)
            or len(query) > 4000
            or type(limit) is not int
            or not 1 <= limit <= 50
        ):
            raise ValueError("Invalid search query or limit")
        filters_sql(filters)
        scope = owner_question(query)
        if scope:
            query, platform = scope
            if platform:
                if (filters or {}).get("platform") not in (None, "", platform):
                    return []
                filters = {**(filters or {}), "platform": platform}
            owner_only = True
        if owner_only:
            # This path seeks attributable words. Similarity, arbitrary project
            # context and adjacent replies can all introduce the wrong speaker.
            if not query.strip():
                return []
            semantic = include_context = False
        try:
            with self.database.connect() as connection:
                read = _SearchRead(self.database, connection)
                return self._search(
                    read, query, limit, filters, include_context, semantic, owner_only
                )
        except sqlite3.OperationalError as exc:
            if not _temporary(exc):
                raise
            raise SearchLimit() from exc

    def _search(self, read, query, limit, filters, include_context, semantic, owner_only):
        candidates: dict[int, dict[str, Any]] = {}
        matches = lexical(read, query, max(limit * 2, 8), filters, owner_only=owner_only)
        fallback = False
        if not matches and not owner_only and filters and filters.get("project_id"):
            matches = lexical(read, "", max(limit * 2, 8), filters)
            fallback = True
        for rank, item in enumerate(matches):
            result = dict(item)
            result["score"] = 1.0 / (rank + 1)
            result["match"] = "project_context" if fallback else "lexical"
            candidates[int(item["id"])] = result

        limited = any(item.get("search_limited") for item in matches)
        read.deadline = monotonic() + SEMANTIC_SECONDS
        try:
            vector_items = (
                semantic_search(
                    read,
                    self.ollama,
                    self.embed_model,
                    query,
                    max(limit * 2, 8),
                    filters,
                    deadline=read.deadline,
                )
                if semantic and query.strip()
                else []
            )
            for rank, item in enumerate(vector_items[: max(limit * 2, 8)]):
                item_id = int(item["id"])
                semantic_score = item["semantic_score"]
                if not math.isfinite(semantic_score) or semantic_score < 0.35:
                    continue
                if item_id in candidates:
                    candidates[item_id]["score"] += max(0.0, semantic_score)
                    candidates[item_id]["match"] = "hybrid"
                else:
                    result = {key: value for key, value in item.items() if key != "embedding"}
                    result["score"] = max(0.0, semantic_score)
                    result["match"] = "semantic"
                    candidates[item_id] = result
        except (OllamaError, IndexError):
            pass
        except (SearchLimit, sqlite3.OperationalError) as exc:
            if isinstance(exc, sqlite3.OperationalError) and not _temporary(exc):
                raise
            if not candidates:
                raise
            limited = True

        read.deadline = monotonic() + CONTEXT_SECONDS
        ranked = sorted(candidates.values(), key=lambda item: item["score"], reverse=True)
        ranked = named_selection(ranked, query)
        results = self._sources(ranked[:limit])
        conversations = {}
        for item in results:
            if limited:
                item["search_limited"] = True
            item["author_is_self"] = bool(item.get("author_is_self"))
            # The roster samples all speakers, including people outside an
            # owner-only request. Keep the verified author on the hit itself.
            if not owner_only and item.get("kind") == "message" and item.get("thread_id"):
                key = (item["platform"], item["thread_id"])
                if key not in conversations:
                    conversations[key] = conversation_attribution(
                        read, *key, project_id=(filters or {}).get("project_id")
                    )
                item["conversation"] = conversations[key]
        if include_context:
            for item in results:
                item["context"] = (
                    neighbors(
                        read,
                        item["record_id"],
                        project_id=(filters or {}).get("project_id"),
                    )
                    if item.get("record_id")
                    else []
                )
        return results

    @staticmethod
    def _sources(items):
        for item in items:
            identity = f"{item['path']}:{item.get('sha256', '')}:{item['ordinal']}:{item['text']}"
            item["source_id"] = "K" + hashlib.sha256(identity.encode()).hexdigest()[:16]
            item["line_basis"] = (
                "normalized imported record (includes attribution header)"
                if item.get("record_id")
                else "extracted PDF text"
                if item.get("mime_type") == "application/pdf"
                else "source text"
            )
        return items
