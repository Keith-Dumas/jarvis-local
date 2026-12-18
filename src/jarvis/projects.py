"""User-managed project spaces with stable evidence and conflict-safe edits."""

import json
import uuid

from .database import conversation_project, utc_now
from .evidence import current_record


def short_text(value, name, maximum, required=True):
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or "\x00" in value
        or (required and not value.strip())
    ):
        raise ValueError(f"{name} must contain {'1' if required else '0'}–{maximum} characters")
    return value.strip()


class ProjectService:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def item_evidence_current(c, item, project_id):
        if not item["record_id"]:
            return not item["quote"]
        if not current_record(c, item["record_id"]):
            return False
        source = c.execute(
            "SELECT content FROM import_records WHERE id=?", (item["record_id"],)
        ).fetchone()
        return bool(
            source
            and item["quote"]
            and item["quote"] in source["content"]
            and c.execute(
                "SELECT 1 FROM project_members WHERE project_id=? AND record_id=? LIMIT 1",
                (project_id, item["record_id"]),
            ).fetchone()
        )

    @staticmethod
    def _project(c, project_id, editable=False):
        if not isinstance(project_id, str):
            raise ValueError("Invalid project ID")
        row = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise ValueError("Project not found")
        if editable and row["status"] != "active":
            raise ValueError("Restore this archived project before changing it")
        return dict(row)

    @staticmethod
    def _event(c, project_id, action, detail):
        now = utc_now()
        c.execute(
            "INSERT INTO project_events(project_id,action,detail,created_at) VALUES (?,?,?,?)",
            (project_id, action, json.dumps(detail), now),
        )
        c.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))

    def list(self):
        with self.db.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT p.*,(SELECT count(*) FROM project_items i WHERE i.project_id=p.id AND i.status='open') AS open_items FROM projects p ORDER BY status,updated_at DESC,id LIMIT 200"
                )
            ]

    def create(self, name, description=""):
        name = short_text(name, "Project name", 120)
        description = short_text(description, "Description", 2000, False)
        project_id, now = uuid.uuid4().hex, utc_now()
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT count(*) FROM projects").fetchone()[0] >= 200:
                raise ValueError("Maximum 200 projects reached")
            c.execute(
                "INSERT INTO projects VALUES (?,?,?,'active',1,?,?)",
                (project_id, name, description, now, now),
            )
            self._event(c, project_id, "created", {"name": name})
        return project_id

    def update(self, project_id, revision, name, description, status):
        name = short_text(name, "Project name", 120)
        description = short_text(description, "Description", 2000, False)
        if type(revision) is not int or status not in {"active", "archived"}:
            raise ValueError("Invalid project revision or status")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            before = self._project(c, project_id)
            if before["revision"] != revision:
                raise ValueError("Project changed; refresh before editing")
            c.execute(
                "UPDATE projects SET name=?,description=?,status=?,revision=revision+1 WHERE id=?",
                (name, description, status, project_id),
            )
            self._event(
                c,
                project_id,
                "updated",
                {
                    "before": before,
                    "after": {"name": name, "description": description, "status": status},
                },
            )

    def link(self, project_id, kind, value, platform=""):
        value = short_text(value, "Source identifier", 500)
        platform = short_text(platform, "Platform", 100, False)
        if kind not in {"thread", "repository", "import"}:
            raise ValueError("Invalid source group")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._project(c, project_id, True)
            if kind == "import":
                platform = ""
                row = c.execute(
                    "SELECT filename AS title FROM imports WHERE id=?", (value,)
                ).fetchone()
            elif kind == "thread":
                row = c.execute(
                    "SELECT title FROM import_records WHERE platform=? AND thread_id=? LIMIT 1",
                    (platform, value),
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT title FROM import_records WHERE platform=? AND json_extract(metadata,'$.repository')=? LIMIT 1",
                    (platform, value),
                ).fetchone()
            if not row:
                raise ValueError("Source group not found in the library")
            if c.execute(
                "SELECT 1 FROM project_links WHERE project_id=? AND kind=? AND platform=? AND value=?",
                (project_id, kind, platform, value),
            ).fetchone():
                return
            if (
                c.execute(
                    "SELECT count(*) FROM project_links WHERE project_id=?", (project_id,)
                ).fetchone()[0]
                >= 100
            ):
                raise ValueError("Maximum 100 source groups per project")
            c.execute(
                "INSERT INTO project_links VALUES (?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, project_id, kind, platform, value, row["title"], utc_now()),
            )
            self._event(
                c, project_id, "source_linked", {"kind": kind, "platform": platform, "value": value}
            )

    def unlink(self, project_id, link_id):
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._project(c, project_id, True)
            row = c.execute(
                "SELECT * FROM project_links WHERE id=? AND project_id=?", (link_id, project_id)
            ).fetchone()
            if not row:
                raise ValueError("Source group not found")
            c.execute("DELETE FROM project_links WHERE id=?", (link_id,))
            self._event(c, project_id, "source_unlinked", dict(row))

    def pin(self, project_id, record_id, remove=False):
        if type(remove) is not bool or not isinstance(record_id, str):
            raise ValueError("Invalid record association")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._project(c, project_id, True)
            if not c.execute("SELECT 1 FROM import_records WHERE id=?", (record_id,)).fetchone():
                raise ValueError("Record not found")
            if remove:
                changed = c.execute(
                    "DELETE FROM project_records WHERE project_id=? AND record_id=?",
                    (project_id, record_id),
                ).rowcount
            else:
                if (
                    c.execute(
                        "SELECT count(*) FROM project_records WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                    >= 5000
                ):
                    raise ValueError("Maximum 5,000 individual pins; link a source group instead")
                changed = c.execute(
                    "INSERT OR IGNORE INTO project_records VALUES (?,?,?)",
                    (project_id, record_id, utc_now()),
                ).rowcount
            if changed:
                self._event(
                    c, project_id, "unpinned" if remove else "pinned", {"record_id": record_id}
                )

    def item(
        self,
        project_id,
        kind,
        note,
        record_id=None,
        quote="",
        item_id=None,
        revision=None,
        status="open",
    ):
        note = short_text(note, "Note", 2000)
        if record_id is not None and not isinstance(record_id, str):
            raise ValueError("Invalid supporting record")
        if not isinstance(quote, str) or len(quote) > 2000:
            raise ValueError("Quote must be at most 2,000 characters")
        if kind not in {"decision", "next_step", "question"} or status not in {
            "open",
            "done",
            "superseded",
            "archived",
        }:
            raise ValueError("Invalid item kind or status")
        if item_id is not None and (not isinstance(item_id, str) or type(revision) is not int):
            raise ValueError("Item edits need an ID and revision")
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._project(c, project_id, True)
            before = None
            if item_id:
                row = c.execute(
                    "SELECT * FROM project_items WHERE id=? AND project_id=?", (item_id, project_id)
                ).fetchone()
                if not row or row["revision"] != revision:
                    raise ValueError("Item changed; refresh before editing")
                before = dict(row)
            retiring = (
                before is not None
                and status in {"done", "superseded", "archived"}
                and before["record_id"] == record_id
                and before["quote"] == quote
            )
            if record_id and not retiring:
                if not current_record(c, record_id):
                    raise ValueError(
                        "Supporting evidence was withdrawn or is inactive; choose its current version"
                    )
                row = c.execute(
                    "SELECT content FROM import_records WHERE id=?", (record_id,)
                ).fetchone()
                if not row or not quote.strip() or quote not in row["content"]:
                    raise ValueError("Evidence needs an exact supporting quote from the record")
                if not c.execute(
                    "SELECT 1 FROM project_members WHERE project_id=? AND record_id=? LIMIT 1",
                    (project_id, record_id),
                ).fetchone():
                    raise ValueError("Add this record to the project before citing it")
            elif quote and not record_id:
                raise ValueError("A quote needs a source record")
            now = utc_now()
            if item_id:
                c.execute(
                    "UPDATE project_items SET kind=?,note=?,status=?,record_id=?,quote=?,revision=revision+1,updated_at=? WHERE id=?",
                    (kind, note, status, record_id or None, quote, now, item_id),
                )
            else:
                if (
                    c.execute(
                        "SELECT count(*) FROM project_items WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                    >= 1000
                ):
                    raise ValueError("Maximum 1,000 tracked items per project")
                item_id = uuid.uuid4().hex
                c.execute(
                    "INSERT INTO project_items VALUES (?,?,?,?,?,?,?,1,?,?)",
                    (item_id, project_id, kind, note, status, record_id or None, quote, now, now),
                )
            self._event(
                c,
                project_id,
                "item_updated" if before else "item_created",
                {"item_id": item_id, "before": before, "note": note, "status": status},
            )
        return item_id

    def get(self, project_id):
        with self.db.connect() as c:
            project = self._project(c, project_id)
            project["links"] = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM project_links WHERE project_id=? ORDER BY created_at,id",
                    (project_id,),
                )
            ]
            project["items"] = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM project_items WHERE project_id=? ORDER BY updated_at DESC,id LIMIT 1000",
                    (project_id,),
                )
            ]
            project["conversations"] = [
                dict(r)
                for r in c.execute(
                    "SELECT c.id,c.title,c.updated_at FROM conversations c JOIN conversation_projects p ON p.conversation_id=c.id WHERE p.project_id=? ORDER BY c.updated_at DESC,c.id DESC LIMIT 100",
                    (project_id,),
                )
            ]
            project["events"] = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM project_events WHERE project_id=? ORDER BY id DESC LIMIT 50",
                    (project_id,),
                )
            ]
            for item in project["items"]:
                item["evidence_current"] = self.item_evidence_current(c, item, project_id)
        return project

    def chats(self, project_id, query="", before=None, limit=40):
        """Literal user/title search and bounded creation-ID paging inside one project."""
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Project chat search must contain at most 200 characters")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid project chat page limit")
        if before is not None and (type(before) is not int or not 1 <= before <= 2**63 - 1):
            raise ValueError("Invalid project chat cursor")
        query = query.strip()
        clauses, args = ["p.project_id=?"], [project_id]
        if before is not None:
            clauses.append("c.id<?")
            args.append(before)
        if query:
            pattern = (
                "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            )
            clauses.append(
                "(c.title LIKE ? ESCAPE '\\' OR EXISTS(SELECT 1 FROM messages m "
                "WHERE m.conversation_id=c.id AND m.role='user' AND m.content LIKE ? ESCAPE '\\'))"
            )
            args.extend([pattern, pattern])
        with self.db.connect() as c:
            c.execute("BEGIN")
            self._project(c, project_id)
            if (
                before is not None
                and not c.execute(
                    "SELECT 1 FROM conversation_projects WHERE project_id=? AND conversation_id=?",
                    (project_id, before),
                ).fetchone()
            ):
                raise ValueError("Chat cursor belongs to another project or is unavailable")
            rows = c.execute(
                "SELECT c.* FROM conversations c JOIN conversation_projects p ON p.conversation_id=c.id WHERE "
                + " AND ".join(clauses)
                + " ORDER BY c.id DESC LIMIT ?",
                [*args, limit + 1],
            ).fetchall()
        items = [dict(row) for row in rows[:limit]]
        return {
            "items": items,
            "next_before": items[-1]["id"] if len(rows) > limit else None,
            "has_more": len(rows) > limit,
            "limit": limit,
            "search": query,
            "order": "created_desc",
        }

    def timeline(self, project_id, offset=0):
        if type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("Invalid timeline page")
        with self.db.connect() as c:
            self._project(c, project_id)
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT r.id,r.title,r.author,r.role,r.platform,r.thread_id,r.occurred_at,substr(r.content,1,700) AS preview,"
                    " EXISTS(SELECT 1 FROM project_records p WHERE p.project_id=? AND p.record_id=r.id) AS pinned"
                    " FROM import_records r WHERE r.id IN (SELECT record_id FROM project_members WHERE project_id=?)"
                    " AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0 AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0"
                    " ORDER BY coalesce(julianday(r.occurred_at),julianday(r.created_at)) DESC,r.id DESC LIMIT 51 OFFSET ?",
                    (project_id, project_id, offset),
                )
            ]
        return {"records": rows[:50], "offset": offset, "has_more": len(rows) > 50}

    def new_conversation(self, project_id, title):
        now = utc_now()
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            self._project(c, project_id, True)
            conversation = c.execute(
                "INSERT INTO conversations(title,created_at,updated_at) VALUES (?,?,?)",
                (title[:120] or "Project chat", now, now),
            ).lastrowid
            c.execute("INSERT INTO conversation_projects VALUES (?,?)", (conversation, project_id))
        return conversation

    def for_conversation(self, conversation_id):
        with self.db.connect() as c:
            return conversation_project(c, conversation_id)
