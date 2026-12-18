"""User-reviewed facts, provenance, and optimistic edit conflict detection."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from .database import utc_now
from .evidence import current_record
from .identity import OwnerIdentityService, exclude_account


def token(row):
    return hashlib.sha256(
        json.dumps(dict(row) if row else None, sort_keys=True).encode()
    ).hexdigest()


class ProfileService:
    def __init__(self, db):
        self.db = db

    def snapshot(self):
        with self.db.connect() as c:
            facts = []
            for row in c.execute("SELECT * FROM memories ORDER BY key LIMIT 1000"):
                item = dict(row)
                item["review_token"] = token(row)
                item["evidence"] = None
                if item["source"].startswith("approved_import:"):
                    evidence = c.execute(
                        "SELECT p.quote,p.record_id,r.author,r.platform,r.occurred_at FROM effective_memory_proposals p JOIN import_records r ON r.id=p.record_id WHERE p.id=?",
                        (item["source"].split(":", 1)[1],),
                    ).fetchone()
                    if evidence:
                        item["evidence"] = dict(evidence)
                item["conflicts"] = [
                    dict(r)
                    for r in c.execute(
                        "SELECT id,value,record_id,quote FROM effective_memory_proposals WHERE key=? AND value!=? AND status='pending' LIMIT 10",
                        (row["key"], row["value"]),
                    )
                ]
                item["evidence_current"] = not item["evidence"] or current_record(
                    c, item["evidence"]["record_id"]
                )
                stamp = (item["evidence"] or {}).get("occurred_at") or item["updated_at"]
                try:
                    parsed = datetime.fromisoformat(stamp)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    item["older_than_year"] = parsed < datetime.now(UTC) - timedelta(days=365)
                except (ValueError, TypeError):
                    item["older_than_year"] = False
                facts.append(item)
            identities = [
                dict(r)
                for r in c.execute("SELECT * FROM import_identities ORDER BY platform,author")
            ]
            history = [
                dict(r) for r in c.execute("SELECT * FROM profile_events ORDER BY id DESC LIMIT 50")
            ]
        return {
            "facts": facts,
            "identities": identities,
            "history": history,
            "owner_aliases": OwnerIdentityService(self.db).snapshot(),
        }

    def update(self, key, value, review_token, delete=False):
        if not isinstance(key, str) or not key.strip() or len(key) > 120:
            raise ValueError("Memory name must contain 1–120 characters")
        if not delete and (not isinstance(value, str) or not value.strip() or len(value) > 4000):
            raise ValueError("Memory value must contain 1–4000 characters")
        key = key.strip()
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            before = c.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone()
            if token(before) != review_token:
                raise ValueError("This memory changed. Refresh and review it again.")
            now = utc_now()
            if delete:
                c.execute("DELETE FROM memories WHERE key=?", (key,))
            else:
                c.execute(
                    "INSERT INTO memories(key,value,source,created_at,updated_at) VALUES (?,?,'web_user',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,source=excluded.source,updated_at=excluded.updated_at",
                    (key, value.strip(), now, now),
                )
            c.execute(
                "INSERT INTO profile_events(action,detail,created_at) VALUES (?,?,?)",
                (
                    "delete" if delete else "edit",
                    json.dumps(
                        {
                            "key": key,
                            "before": dict(before) if before else None,
                            "after": None if delete else value.strip(),
                        }
                    ),
                    now,
                ),
            )

    def unlink(self, platform, author):
        if not isinstance(platform, str) or not isinstance(author, str):
            raise ValueError("Invalid account")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            exclude_account(c, platform, author)
            c.execute(
                "DELETE FROM import_identities WHERE platform=? AND author=?", (platform, author)
            )
            c.execute(
                "INSERT INTO profile_events(action,detail,created_at) VALUES (?,?,?)",
                ("unlink", json.dumps({"platform": platform, "author": author}), utc_now()),
            )
