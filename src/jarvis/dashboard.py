"""Bounded, read-only overview of existing inbox, memory and project state."""

import os
import time
from pathlib import Path

from .database import utc_now
from .health import snapshot as health_snapshot
from .projects import ProjectService


def inbox_snapshot(app, limit=1000):
    service = app.imports
    counts = {k: 0 for k in ("waiting", "uploading", "complete", "partial", "error", "importing")}
    files, scanned, folders, truncated = [], 0, 0, False
    deadline = time.monotonic() + 1
    with service.db.connect() as c:
        for directory, dirs, names in os.walk(service.settings.inbox, followlinks=False):
            folders += 1
            dirs[:] = [
                d for d in dirs if not d.startswith(".") and not (Path(directory) / d).is_symlink()
            ]
            if folders > 250 or time.monotonic() > deadline:
                truncated = True
                break
            for name in names:
                if scanned >= limit or time.monotonic() > deadline:
                    truncated = True
                    break
                path = Path(directory) / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                scanned += 1
                status = "waiting"
                try:
                    signature = service.signature(path)
                    receipt = c.execute(
                        "SELECT i.status FROM import_inputs x JOIN imports i ON i.id=x.import_id WHERE x.path=? AND x.signature=?",
                        (str(path.absolute()), signature),
                    ).fetchone()
                    if receipt:
                        status = receipt[0]
                    elif name.endswith((".part", ".crdownload", ".tmp", ".download")):
                        status = "uploading"
                except OSError:
                    status = "error"
                status = status if status in counts else "importing"
                counts[status] += 1
                if status != "complete" and len(files) < 20:
                    files.append(
                        {"name": str(path.relative_to(service.settings.inbox)), "status": status}
                    )
            if truncated:
                break
    return {
        "counts": counts,
        "files": files,
        "scanned": scanned,
        "truncated": truncated,
        "path": str(service.settings.inbox),
        "progress": dict(service.progress),
        "watcher_error": app.watcher.error,
        "watching": bool(app.watcher.thread and app.watcher.thread.is_alive()),
    }


def _pending_counts(connection):
    # Compare each key once, using the latest user revisions. Values are non-null,
    # so differing extremes mean at least two alternatives. Otherwise the one
    # shared value only conflicts if a different approved memory exists.
    return tuple(
        connection.execute(
            """WITH pending AS (
                SELECT key, count(*) AS proposals, min(value) AS lo, max(value) AS hi
                FROM effective_memory_proposals WHERE status='pending' GROUP BY key
            )
            SELECT coalesce(sum(p.proposals), 0),
                   count(CASE WHEN p.lo != p.hi OR p.lo != m.value THEN 1 END)
            FROM pending p LEFT JOIN memories m ON m.key=p.key"""
        ).fetchone()
    )


def _recent_conversations(connection):
    return [
        dict(row)
        for row in connection.execute(
            "SELECT id,title,created_at,updated_at FROM conversations "
            "ORDER BY updated_at DESC,id DESC LIMIT 5"
        )
    ]


def snapshot(app):
    db = app.agent.database
    with db.connect() as c:
        pending, conflicts = _pending_counts(c)
        memory = {
            "approved": c.execute("SELECT count(*) FROM memories").fetchone()[0],
            "pending": pending,
            "conflicts": conflicts,
            "sources_needing_review": c.execute(
                "SELECT count(*) FROM memories m JOIN effective_memory_proposals p ON p.id=substr(m.source,17) JOIN import_records r ON r.id=p.record_id WHERE m.source LIKE 'approved_import:%' AND (coalesce(json_extract(r.metadata,'$.withdrawn'),0)!=0 OR coalesce(json_extract(r.metadata,'$.active_branch'),1)=0)"
            ).fetchone()[0],
        }
        imports = {
            row[0]: row[1]
            for row in c.execute("SELECT status,count(*) FROM imports GROUP BY status")
        }
        ocr = {
            row[0]: row[1]
            for row in c.execute("SELECT status,count(*) FROM ocr_pages GROUP BY status")
        }
        conversations = _recent_conversations(c)
    return {
        "as_of": utc_now(),
        "inbox": inbox_snapshot(app),
        "imports": imports,
        "memory": memory,
        "ocr": ocr,
        "health": health_snapshot(app),
        "jobs": app.background.list()[:10],
        "projects": ProjectService(db).list(),
        "conversations": conversations,
    }


def project_brief(app, project_id):
    service = ProjectService(app.agent.database)
    project = service.get(project_id)
    current = [
        item for item in project["items"] if item["status"] == "open" and item["evidence_current"]
    ]
    notes = app.background.summaries.list("saved", project_id)
    recent_notes = app.background.summaries.list(None, project_id)
    return {
        "as_of": utc_now(),
        "project": {key: project[key] for key in ("id", "name", "description", "status")},
        "items": current[:12],
        "open_items": len(current),
        "selection": {"limit": 12, "selected": len(current[:12]), "has_more": len(current) > 12},
        "missing_categories": [
            kind
            for kind in ("decision", "next_step", "question")
            if not any(item["kind"] == kind for item in current)
        ],
        "current_item_counts": {
            kind: sum(item["kind"] == kind for item in current)
            for kind in ("decision", "next_step", "question")
        },
        "needs_review": sum(
            item["status"] == "open" and not item["evidence_current"] for item in project["items"]
        ),
        "notes": [note for note in notes if note["evidence_current"]][:3],
        "note_review_gaps": sum(not note["evidence_current"] for note in recent_notes),
        "note_review_limit": 50,
        "evidence": service.timeline(project_id)["records"][:5],
        "conversations": project["conversations"][:5],
    }
