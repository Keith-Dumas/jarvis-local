"""Explicit owner aliases without rewriting imported sender names or source IDs."""

import hashlib
import json

from .database import utc_now

SETTING = "owner_identity"
SPACE = " \t\n\r\v\f"
ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _normalize(value):
    return value.strip(SPACE).translate(ASCII_LOWER)


def _sql_normalize(column):
    # SQLite folds ASCII case; other Unicode, @ and punctuation stay literal.
    return f"lower(trim({column},' '||char(9)||char(10)||char(11)||char(12)||char(13)))"


def _array_sql(field):
    return (
        "coalesce((SELECT CASE WHEN json_valid(value) THEN CASE WHEN json_type(value,'$."
        + field
        + "')='array' THEN json_extract(value,'$."
        + field
        + "') END END FROM app_settings WHERE name='"
        + SETTING
        + "'),'[]')"
    )


def _owner_author_sql(include_chatgpt_role):
    return (
        _sql_normalize("r.role")
        + " NOT IN ('assistant','system','tool') AND ("
        + ("(r.platform='chatgpt' AND r.role='user') OR " if include_chatgpt_role else "")
        + "(r.platform,r.author) IN (SELECT platform,author FROM import_identities) "
        "OR (r.kind='message' AND "
        + _sql_normalize("r.author")
        + " IN (SELECT "
        + _sql_normalize("a.value")
        + " FROM json_each("
        + _array_sql("aliases")
        + ") a WHERE a.type='text'))) AND ("
        + _sql_normalize("r.platform")
        + ","
        + _sql_normalize("r.author")
        + ") NOT IN (SELECT json_extract(e.value,'$.platform'),"
        "json_extract(e.value,'$.author') FROM json_each("
        + _array_sql("excluded_accounts")
        + ") e WHERE CASE WHEN e.type='object' THEN "
        "json_type(e.value,'$.platform')='text' AND json_type(e.value,'$.author')='text' END" + ")"
    )


OWNER_AUTHOR_SQL = _owner_author_sql(include_chatgpt_role=True)
CONFIRMED_OWNER_AUTHOR_SQL = _owner_author_sql(include_chatgpt_role=False)


def _read(connection):
    row = connection.execute("SELECT value FROM app_settings WHERE name=?", (SETTING,)).fetchone()
    raw = row[0] if row else None
    try:
        config = json.loads(raw) if raw else {}
        if not isinstance(config, dict):
            config = {}
    except (ValueError, TypeError):
        config = {}
    aliases = config.get("aliases", [])
    exclusions = config.get("excluded_accounts", [])
    return {
        "aliases": [item for item in aliases if isinstance(item, str)]
        if isinstance(aliases, list)
        else [],
        "excluded_accounts": [
            item
            for item in exclusions
            if isinstance(item, dict)
            and set(item) == {"platform", "author"}
            and all(isinstance(value, str) for value in item.values())
        ]
        if isinstance(exclusions, list)
        else [],
    }, hashlib.sha256((raw or "null").encode()).hexdigest()


def _write(connection, config):
    connection.execute(
        "INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)",
        (SETTING, json.dumps(config, sort_keys=True)),
    )


def exclude_account(connection, platform, author, excluded=True):
    """Change the unlink override inside the caller's identity transaction."""
    config, _ = _read(connection)
    account = {"platform": _normalize(platform), "author": _normalize(author)}
    accounts = [item for item in config["excluded_accounts"] if item != account]
    if excluded:
        accounts.append(account)
    config["excluded_accounts"] = accounts
    _write(connection, config)


class OwnerIdentityService:
    def __init__(self, db):
        self.db = db

    def snapshot(self):
        with self.db.connect() as connection:
            config, review_token = _read(connection)
        return {**config, "review_token": review_token}

    def replace_aliases(self, aliases, review_token):
        """Save user-confirmed names; this never approves facts or scans imports."""
        if not isinstance(aliases, list) or len(aliases) > 50:
            raise ValueError("Owner aliases must be a list of at most 50 names")
        cleaned, seen = [], set()
        for alias in aliases:
            if not isinstance(alias, str):
                raise ValueError("Each owner alias must be a name")
            alias = alias.strip(SPACE)
            if not 1 <= len(alias) <= 120 or not alias.isprintable():
                raise ValueError("Owner aliases must contain 1–120 printable characters")
            normalized = _normalize(alias)
            if normalized in {"unknown", "assistant", "system", "tool"}:
                raise ValueError("Reserved sender labels cannot be owner aliases")
            if normalized in seen:
                raise ValueError("Owner aliases must be distinct ignoring case")
            seen.add(normalized)
            cleaned.append(alias)
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            config, current_token = _read(connection)
            if current_token != review_token:
                raise ValueError("Owner aliases changed. Refresh and review them again.")
            before = config["aliases"]
            config["aliases"] = cleaned
            _write(connection, config)
            connection.execute(
                "INSERT INTO profile_events(action,detail,created_at) VALUES (?,?,?)",
                (
                    "owner_aliases",
                    json.dumps({"before": before, "after": cleaned}),
                    utc_now(),
                ),
            )
        return self.snapshot()
