"""An opt-in, bounded local Qwen pass over new chat messages. No backfill."""

import json
import re
import uuid

from . import qwen4
from .archive_privacy import visible_origins_sql
from .database import utc_now
from .identity import OWNER_AUTHOR_SQL
from .instagram_people import is_ambiguous_sender
from .knowledge import filters_sql

SETTING = "inbox_memory_preview"
MAX_MESSAGES = 5
MAX_LINE = 384
NEW_LIMIT = 3
SIGNAL = re.compile(
    r"^(?:i (?:prefer|usually|always|mainly|regularly|use|am (?:building|developing|working on))|"
    r"i['’]m (?:building|developing|working on)|my (?:favorite|favourite|main|primary|project|goal))\s",
    re.I,
)
SECRET = re.compile(
    r"pass(?:word|phrase)|api[ _-]?key|private[ _-]?key|secret|(?:access|refresh)[ _-]?token|"
    r"bearer|seed phrase|recovery phrase|\b(?:sk-|gh[pousr]_)[\w-]{8,}|[\w+-]{48,}",
    re.I,
)
CURRENT, _ = filters_sql()
ELIGIBLE = "r.kind='message' AND " + OWNER_AUTHOR_SQL + " AND " + CURRENT


def _setting(connection):
    row = connection.execute("SELECT value FROM app_settings WHERE name=?", (SETTING,)).fetchone()
    return row[0] if row and qwen4.canonical_model(row[0]) == row[0] else ""


def status(db):
    with db.connect() as c:
        return {"model": _setting(c), "installed": qwen4.installed_models(), "limit": MAX_MESSAGES}


def configure(jobs, model):
    """Disabling or switching also invalidates previously queued work atomically."""
    if not isinstance(model, str) or (model and model not in qwen4.installed_models()):
        raise ValueError("Select an installed native Qwen 4 model or turn automatic review off.")
    with jobs.db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if _setting(c) == model:
            return
        c.execute("INSERT OR REPLACE INTO app_settings(name,value) VALUES (?,?)", (SETTING, model))
        cancelled = c.execute(
            """UPDATE background_jobs SET status='cancelled',updated_at=?
            WHERE kind='memory' AND status IN ('queued','running','paused','error')
            AND json_extract(scope,'$.inbox_model') IS NOT NULL RETURNING id""",
            (utc_now(),),
        ).fetchall()
    if getattr(jobs, "active", None) in {row[0] for row in cancelled}:
        jobs.cancel.set()


def _sender(platform, author, role):
    if platform == "chatgpt":
        return role == "user"
    return platform == "instagram" and not is_ambiguous_sender(author, role)


def _line(content):
    # Bound work on pasted documents and don't turn an incomplete first line into a fact.
    if not content or content.startswith(("    ", "\t")):
        return ""
    first = content[: MAX_LINE + 2].splitlines()[0]
    if len(first) > MAX_LINE:
        return ""
    line = first.strip()
    if (
        len(line) > MAX_LINE
        or len(line) < 12
        or not SIGNAL.match(line)
        or "?" in line
        or SECRET.search(line)
        or "://" in line
    ):
        return ""
    return line


class InboxSuggestions:
    def __init__(self, model):
        self.model = model
        self.ids = []
        self.seen = set()

    @classmethod
    def start(cls, connection):
        model = _setting(connection)
        return cls(model) if model else None

    def consider(self, c, record, record_id):
        if len(self.ids) >= MAX_MESSAGES or record.kind != "message":
            return
        if not _sender(record.platform, record.author, record.role):
            return
        line = _line(record.content)
        if not line or line.casefold() in self.seen:
            return
        if c.execute(
            "SELECT 1 FROM import_records r WHERE r.id=? AND " + ELIGIBLE, (record_id,)
        ).fetchone():
            self.seen.add(line.casefold())
            self.ids.append(record_id)

    def enqueue(self, c, import_id):
        """Called in the same transaction that marks the import complete."""
        if not self.ids or _setting(c) != self.model:
            return {"status": "skipped"}
        if not qwen4.assets(self.model):
            return {"status": "model_unavailable"}
        # Preserve capacity for jobs the user requested directly.
        total, pending = c.execute(
            """SELECT count(*), count(CASE WHEN kind='memory' AND
            json_extract(scope,'$.inbox_model') IS NOT NULL THEN 1 END)
            FROM background_jobs WHERE status IN ('queued','running','paused')"""
        ).fetchone()
        if total >= 20 or pending >= NEW_LIMIT:
            return {"status": "queue_full"}
        job_id, now = uuid.uuid4().hex, utc_now()
        scope = {"inbox_model": self.model, "import_id": import_id, "record_ids": self.ids}
        options = {"limit": len(self.ids), "batch": len(self.ids), "cooldown": 10}
        c.execute(
            "INSERT INTO background_jobs VALUES (?,'memory','queued',?,?,'{}',NULL,?,?)",
            (job_id, json.dumps(scope), json.dumps(options), now, now),
        )
        return {"status": "queued", "job_id": job_id, "candidates": len(self.ids)}


def approved_rows(db, job):
    """Recheck consent, origin, owner, visibility and source text just before inference."""
    scope = job["scope"]
    with db.connect() as c:
        c.execute("BEGIN")
        if not c.execute(
            "SELECT 1 FROM background_jobs WHERE id=? AND status='running'", (job["id"],)
        ).fetchone():
            return []
        if _setting(c) != scope["inbox_model"] or not qwen4.assets(scope["inbox_model"]):
            raise ValueError("The selected automatic review model is disabled or unavailable.")
        rows = []
        eligible = ELIGIBLE + " AND " + visible_origins_sql(c)
        for ident in scope["record_ids"][:MAX_MESSAGES]:
            if ident <= job["progress"].get("cursor", ""):
                continue
            row = c.execute(
                """SELECT r.platform,r.author,r.role,substr(r.content,1,?) AS content
                FROM import_records r WHERE r.id=? AND EXISTS (
                  SELECT 1 FROM record_origins o JOIN imports i ON i.id=o.import_id
                  WHERE o.record_id=r.id AND o.import_id=? AND i.status='complete')
                AND """
                + eligible,
                (MAX_LINE + 2, ident, scope["import_id"]),
            ).fetchone()
            if row and _sender(row["platform"], row["author"], row["role"]):
                line = _line(row["content"])
                if line:
                    rows.append({"id": ident, "content": line})
        return sorted(rows, key=lambda item: item["id"])
