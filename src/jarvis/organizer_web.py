"""Authenticated local UI actions for the inbox organizer."""

import logging
import threading
import uuid
from urllib.parse import parse_qs, urlsplit

from . import archive_coverage
from .inbox_batch import PLAN, InboxBatch
from .inbox_organizer import InboxOrganizer, digest_arg, integer, relative


def queue_ingest(app, organizer, path, digest):
    path = relative(path)
    digest = digest_arg(digest)
    job_id = uuid.uuid4().hex
    queued = {"id": job_id, "status": "queued", "detail": f"Queued {path}"}

    def work():
        try:
            summary = organizer.ingest(path, digest)
            status = summary["status"]
            detail = (
                summary.get("error") or f"{path} · {status} · {summary.get('records', 0)} records"
            )
        except (ValueError, OSError) as exc:
            status, detail = "error", str(exc)
        except Exception:
            logging.exception("Inbox ingestion failed")
            status, detail = "error", "An internal error interrupted ingestion"
        with app.lock:
            app.organizer_job = {"id": job_id, "status": status, "detail": detail[:500]}

    with app.lock:
        if app.import_thread and app.import_thread.is_alive():
            raise ValueError("Another inbox import is running")
        app.organizer_job = queued
        app.import_thread = threading.Thread(target=work, daemon=True, name="jarvis-ingest-file")
        app.import_thread.start()
    return queued


def route(handler, method, path):
    if not path.startswith("/api/organizer/"):
        return False
    try:
        return _respond(handler, method, path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise ValueError("Inbox path is no longer available") from exc
    except FileExistsError as exc:
        raise ValueError(
            "The destination is occupied. Choose another file or undo the previous move."
        ) from exc


def queue_sort(app, batch, operation, id=None):
    def work():
        try:
            with batch.exclusive():
                try:
                    getattr(batch, operation)(id)
                except (ValueError, OSError) as exc:
                    plan = batch._get(id, PLAN)
                    batch._state(plan, plan["state"], str(exc)[:500])
        except Exception:
            logging.exception("Inbox sort plan failed")

    with app.lock:
        if app.import_thread and app.import_thread.is_alive():
            raise ValueError("Another inbox operation is running")
        with batch.exclusive():
            if id is None:
                id = batch.create()
            else:
                valid = {
                    "build": {"building"},
                    "apply": {"ready", "applying"},
                    "undo": {"applying", "applied", "undoing"},
                }[operation]
                plan = batch._get(id, PLAN)
                if plan["state"] not in valid:
                    raise ValueError("That action is unavailable for this inbox sort plan")
                # Freeze the selection before acknowledging the apply request.
                batch._state(
                    plan, {"build": "building", "apply": "applying", "undo": "undoing"}[operation]
                )
        app.import_thread = threading.Thread(target=work, daemon=True, name="jarvis-inbox-sort")
        app.import_thread.start()
    return {"id": id}


def _respond(handler, method, path):
    app = handler.server.app
    organizer = InboxOrganizer(app.imports)
    action = path.removeprefix("/api/organizer/")
    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
    if method == "GET" and action == "state":
        handler._keys(query, set(), set())
        result = {
            "inbox": str(app.imports.settings.inbox),
            "watching": app.imports.settings.import_watch,
            "watcher_error": app.watcher.error,
            "paused": app.background.imports_paused(),
            "scan_active": bool(app.import_thread and app.import_thread.is_alive()),
            "sort_active": bool(
                app.import_thread
                and app.import_thread.name == "jarvis-inbox-sort"
                and app.import_thread.is_alive()
            ),
            "progress": dict(app.imports.progress),
            "job": app.organizer_job,
            "history": organizer.history(),
            "sort_plans": InboxBatch(organizer).recent(),
            "limits": organizer.limits(),
        }
    elif method == "GET" and action == "batch":
        handler._keys(query, {"id", "limit", "offset"}, {"id"})
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Repeated sort plan query parameter")
        result = InboxBatch(organizer).page(
            int(query["id"][0]), int(query.get("limit", [30])[0]), int(query.get("offset", [0])[0])
        )
    elif method == "POST" and action in {
        "batch-preview",
        "batch-apply",
        "batch-undo",
        "batch-select",
    }:
        handler._keys(query, set(), set())
        body = handler._body()
        batch = InboxBatch(organizer)
        if action == "batch-select":
            handler._keys(body, {"id", "selected"}, {"id", "selected"})
            result = batch.select(body["id"], body["selected"])
        else:
            handler._keys(body, {"id"}, set() if action == "batch-preview" else {"id"})
            if "id" in body:
                integer(body["id"], 1, 2**63 - 1)
            operation = {"batch-preview": "build", "batch-apply": "apply", "batch-undo": "undo"}[
                action
            ]
            handler._json(queue_sort(app, batch, operation, body.get("id")), 202)
            return True
    elif method == "GET" and action == "coverage":
        handler._keys(query, {"path"}, {"path"})
        if len(query["path"]) != 1:
            raise ValueError("Choose one archive path")
        result = archive_coverage.inspect(organizer, query["path"][0])
    elif method == "GET" and action in {"discover", "manifest"}:
        key = "path" if action == "discover" else "query"
        handler._keys(query, {key, "limit", "offset"}, set())
        if any(len(v) != 1 for v in query.values()):
            raise ValueError("Repeated organizer query parameter")
        arg = query.get(key, ["." if action == "discover" else ""])[0]
        limit = int(query.get("limit", [30])[0])
        offset = int(query.get("offset", [0])[0])
        if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000 or len(arg) > 4096:
            raise ValueError("Organizer query exceeds limits")
        operation = organizer.discover if action == "discover" else organizer.manifest
        result = operation(arg, limit=limit, offset=offset)
    elif method == "POST" and action in {"preview", "move", "ingest", "undo", "limits"}:
        handler._keys(query, set(), set())
        body = handler._body()
        fields = {
            "preview": {"path"},
            "move": {"path", "sha256"},
            "ingest": {"path", "sha256"},
            "undo": {"id"},
            "limits": {"poll_seconds", "files_per_poll"},
        }[action]
        handler._keys(
            body,
            fields | ({"auto_sort", "auto_sort_scope"} if action == "limits" else set()),
            fields,
        )
        if action == "preview":
            result = organizer.preview(body["path"])
        elif action == "move":
            result = organizer.move(body["path"], body["sha256"])
        elif action == "ingest":
            handler._json(queue_ingest(app, organizer, body["path"], body["sha256"]), 202)
            return True
        elif action == "undo":
            result = organizer.undo(body["id"])
        else:
            if "auto_sort" in body and type(body["auto_sort"]) is not bool:
                raise ValueError("auto_sort must be true or false")
            result = organizer.set_limits(
                body["poll_seconds"],
                body["files_per_poll"],
                auto_sort=body.get("auto_sort"),
                auto_sort_scope=body.get("auto_sort_scope"),
            )
    else:
        handler._json({"error": "Not found"}, 404)
        return True
    handler._json(result)
    return True
