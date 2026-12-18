"""User-reviewed facts, provenance, and optimistic edit conflict detection."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from .database import utc_now
from .evidence import current_metadata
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
            # Quote and record ID are immutable. Edits change only the proposed
            # key/value. Join by primary key and stream metadata one record at a time.
            cutoff = datetime.now(UTC) - timedelta(days=365)
            for row in c.execute("""
                SELECT m.*,p.quote,r.id AS record_id,r.author,r.platform,r.occurred_at,r.metadata
                FROM memories m
                LEFT JOIN memory_proposals p
                  ON p.id=CASE WHEN substr(m.source,1,16)='approved_import:'
                               THEN substr(m.source,17) END
                LEFT JOIN import_records r ON r.id=p.record_id
                ORDER BY m.key LIMIT 1000
            """):
                item = dict(row)
                metadata = item.pop("metadata")
                evidence = {
                    name: item.pop(name)
                    for name in ("quote", "record_id", "author", "platform", "occurred_at")
                }
                item["review_token"] = token(item)
                item["evidence"] = evidence if evidence["record_id"] is not None else None
                item["conflicts"] = []
                item["evidence_current"] = not item["evidence"] or current_metadata(metadata)
                stamp = (item["evidence"] or {}).get("occurred_at") or item["updated_at"]
                try:
                    parsed = datetime.fromisoformat(stamp)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    item["older_than_year"] = parsed < cutoff
                except (ValueError, TypeError):
                    item["older_than_year"] = False
                facts.append(item)
            # Walk the pending index once, using the latest revision of each
            # proposal. Preserve the original per-key limit and creation order.
            if facts:
                by_key = {fact["key"]: fact for fact in facts}
                for row in c.execute("""
                    SELECT key,id,value,record_id,quote FROM effective_memory_proposals
                    WHERE status='pending' ORDER BY created_at
                """):
                    fact = by_key.get(row["key"])
                    if fact and len(fact["conflicts"]) < 10 and row["value"] != fact["value"]:
                        fact["conflicts"].append(
                            {name: row[name] for name in ("id", "value", "record_id", "quote")}
                        )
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
