"""Small local read-only API for Mira's inbox evidence."""

import os
import re
import secrets
import sqlite3
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from . import model_controls, qwen4
from .knowledge import lexical
from .retrieval import Retriever
from .routing import QWEN_POLICIES
from .search_query import STOP_WORDS

TOKEN_NAME = "companion-inbox-token"
STATUS = "/api/companion/status"
SEARCH = "/api/companion/search"
ROUTES = {("GET", STATUS), ("POST", SEARCH)}
PLATFORMS = frozenset(("chatgpt", "documents", "github", "instagram", "meta"))
TEXT_LIMIT = 600


def _read_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            return None
        raw = stream.read(45)
    if re.fullmatch(rb"[A-Za-z0-9_-]{43}\n?", raw):
        return raw.rstrip(b"\n").decode("ascii")
    return None


def inbox_key(home):
    """Create a private scoped credential without replacing an existing file."""
    path = home / TOKEN_NAME
    try:
        try:
            return _read_key(path)
        except FileNotFoundError:
            pass
        value = secrets.token_urlsafe(32)
        with tempfile.TemporaryDirectory(prefix=".companion-key-", dir=home) as temp:
            staged = Path(temp) / TOKEN_NAME
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(value + "\n")
            try:
                os.link(staged, path)
            except FileExistsError:
                pass
        return _read_key(path)
    except OSError:
        # A broken companion key must not prevent JARVIS from starting.
        return None


def _excerpt(text, query):
    if text.startswith("Title: ") and "\nPlatform: " in text:
        header, separated, body = text.partition("\n\n")
        if separated and "\nTime: " in header and body:
            text = body
    if len(text) <= TEXT_LIMIT:
        return text
    terms = set(re.findall(r"[\w'-]+", query.casefold())) - STOP_WORDS
    matches = re.finditer(r"[\w'-]+", text, flags=re.UNICODE)
    hit = next((word.start() for word in matches if word[0].casefold() in terms), 0)
    start = max(0, min(hit - 150, len(text) - TEXT_LIMIT + 2))
    excerpt = text[start : start + TEXT_LIMIT - 2].strip()
    return ("…" if start else "") + excerpt + ("…" if start + TEXT_LIMIT - 2 < len(text) else "")


def search(db, inbox, data):
    query = data["query"]
    platform = data.get("platform")
    owner_only = data.get("owner_only", False)
    if (
        not isinstance(query, str)
        or not 1 <= len(query.strip()) <= 500
        or len(query) > 500
        or any(not ch.isprintable() and ch not in "\t\r\n" for ch in query)
    ):
        raise ValueError("Enter an inbox search of 1–500 characters")
    if "platform" in data and (not isinstance(platform, str) or platform not in PLATFORMS):
        raise ValueError("Unknown inbox platform")
    if type(owner_only) is not bool:
        raise ValueError("owner_only must be boolean")
    filters = {"platform": platform} if platform else None
    rows = lexical(db, query, 18, filters, inbox=inbox, owner_only=owner_only)
    hits = []
    seen = set()
    for item in Retriever._sources(rows):
        ident = item["record_id"]
        if ident in seen:
            continue
        seen.add(ident)
        hits.append(
            {
                "source_id": item["source_id"],
                "record_id": ident,
                "title": item["title"][:160],
                "platform": item["platform"][:32],
                "author": item["author"][:100],
                "role": item["role"][:32],
                "author_is_self": bool(item["author_is_self"]),
                "occurred_at": item["occurred_at"][:40] if item["occurred_at"] else None,
                "text": _excerpt(item["text"], query),
            }
        )
        if len(hits) == 3:
            break
    return hits


def route(handler, method, path):
    if (method, path) not in ROUTES:
        return False
    if urlsplit(handler.path).query:
        raise ValueError("This endpoint does not accept URL query parameters")
    if path == STATUS:
        # The existing scoped key can identify the active native checkpoint.
        # Never expose the full settings, machine paths or a general chat API.
        agent = handler.server.app.agent
        policy = model_controls.read_policy(agent.database)
        selected = (
            QWEN_POLICIES.get(policy)
            if agent.settings.auto_route
            else qwen4.canonical_model(agent.settings.chat_model)
        )
        handler._json(
            {
                "available": True,
                "jarvis_model": selected,
                "qwen4_models": qwen4.installed_models(),
                "qwen4_budget": model_controls.read_token_budget(
                    agent.database,
                    agent.token_budget_defaults[0],
                    agent.response_default,
                    native=True,
                ),
            }
        )
        return True
    data = handler._body(maximum=8192)
    handler._keys(data, {"query", "platform", "owner_only"}, {"query"})
    agent = handler.server.app.agent
    try:
        sources = search(agent.database, agent.settings.inbox, data)
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode not in (
            sqlite3.SQLITE_INTERRUPT,
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            raise
        handler._json({"error": "Inbox search is temporarily unavailable"}, 503)
    else:
        handler._json({"sources": sources})
    return True
