"""Authenticated inbox and profile review routes for the local interface."""

from __future__ import annotations

import os
import secrets
import shutil
import stat
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .import_changes import compare_imports
from .inbox_images import IMAGE_REASON, IMAGE_SAMPLE, image_name, image_suffix


def download(handler, service, batch):
    original = service.originals / batch["id"]
    fd = os.open(original, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Invalid original file")
        handler._headers(
            content_type="application/octet-stream",
            length=info.st_size,
            download_name=batch["filename"],
        )
        shutil.copyfileobj(stream, handler.wfile, 1024**2)


def route(handler, method, path):
    if not path.startswith("/api/import"):
        return False
    app = handler.server.app
    service = app.imports
    store = service.store
    query = {k: v[0] for k, v in parse_qs(urlsplit(handler.path).query).items()}
    if method == "GET":
        if path == "/api/imports":
            handler._json(
                {
                    "inbox": str(service.settings.inbox),
                    "organized": str(service.organized),
                    "watching": service.settings.import_watch,
                    "paused": app.background.imports_paused(),
                    "watcher_error": app.watcher.error,
                    "progress": dict(service.progress),
                    "summary": store.summary(),
                    "imports": store.batches(),
                }
            )
        elif path == "/api/import-changes":
            values = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
            if set(values) != {"current", "previous"} or any(len(v) != 1 for v in values.values()):
                raise ValueError("Choose two imports to compare")
            handler._json(compare_imports(service.db, values["current"][0], values["previous"][0]))
        elif path == "/api/import-record-page":
            values = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
            filter_keys = {
                "platform",
                "author",
                "from_date",
                "to_date",
                "thread_id",
                "repository",
                "project_id",
            }
            allowed = filter_keys | {"q", "import_id", "kind", "limit", "cursor"}
            if set(values) - allowed or any(len(value) != 1 for value in values.values()):
                raise ValueError("Unknown or repeated record page parameters")
            handler._json(
                store.records_page(
                    import_id=query.get("import_id"),
                    query=query.get("q", ""),
                    kind=query.get("kind", ""),
                    filters={key: value[0] for key, value in values.items() if key in filter_keys},
                    limit=int(values.get("limit", ["50"])[0]),
                    cursor=values.get("cursor", [None])[0],
                )
            )
        elif path == "/api/import-records":
            handler._json(
                store.records(
                    import_id=query.get("import_id"),
                    query=query.get("q", "")[:4000],
                    platform=query.get("platform", ""),
                    kind=query.get("kind", ""),
                    offset=int(query.get("offset", 0)),
                    limit=50,
                )
            )
        elif path.startswith("/api/import-record/"):
            handler._json(store.record(path.rsplit("/", 1)[1]))
        elif path == "/api/import-authors":
            handler._json(store.authors())
        elif path == "/api/import-proposals":
            handler._json(store.proposals(query.get("status", "pending")))
        elif path == "/api/import-proposal-page":
            values = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
            if set(values) - {"status", "q", "limit", "cursor"} or any(
                len(value) != 1 for value in values.values()
            ):
                raise ValueError("Unknown or repeated proposal page parameters")
            handler._json(
                store.proposals_page(
                    status=values.get("status", ["pending"])[0],
                    query=values.get("q", [""])[0],
                    limit=int(values.get("limit", ["50"])[0]),
                    cursor=values.get("cursor", [None])[0],
                )
            )
        elif path.startswith("/api/import-proposal-history/"):
            handler._json(store.proposal_history(path.rsplit("/", 1)[1]))
        elif path.startswith("/api/import-proposal/"):
            handler._json(store.proposal(path.rsplit("/", 1)[1]))
        elif path.startswith("/api/import-original/"):
            batch = store.batch(path.rsplit("/", 1)[1])
            download(handler, service, batch)
        elif path.startswith("/api/import-download/"):
            with app.lock:
                ticket = app.import_downloads.pop(path.rsplit("/", 1)[1], None)
            if ticket is None or ticket["expires"] <= time.monotonic():
                raise ValueError("Download expired or already used. Request the original again.")
            download(handler, service, store.batch(ticket["id"]))
        else:
            handler._json({"error": "Not found"}, 404)
    elif method == "POST" and path == "/api/import-upload":
        lengths = handler.headers.get_all("Content-Length")
        if handler.headers.get("Transfer-Encoding") or not lengths or len(lengths) != 1:
            raise ValueError("A single Content-Length is required")
        size = int(lengths[0])
        if not 0 < size <= service.settings.import_max_mb * 1024**2:
            raise ValueError(
                f"Upload must be between 1 byte and {service.settings.import_max_mb} MiB"
            )
        if handler.headers.get_content_type() != "application/octet-stream":
            raise ValueError("Upload requires application/octet-stream")
        name = query.get("name", "")
        if (
            not name
            or len(name.encode()) > 180
            or Path(name).name != name
            or "\\" in name
            or any(ord(c) < 32 for c in name)
            or name.startswith(".")
        ):
            raise ValueError("Invalid upload filename")
        if image_name(name):
            raise ValueError(IMAGE_REASON)
        if shutil.disk_usage(service.settings.inbox).free < size * 2 + 256 * 1024**2:
            raise ValueError("Not enough free storage to upload and preserve this file")
        if not app.upload_lock.acquire(blocking=False):
            raise ValueError("Another upload is in progress; wait for it to finish")
        try:
            folder = service.settings.inbox / ("upload-" + uuid.uuid4().hex[:12])
            folder.mkdir(mode=0o700)
            temporary = folder / (name + ".part")
            try:
                with temporary.open("xb") as stream:
                    os.chmod(temporary, 0o600)
                    remaining = size
                    while remaining:
                        chunk = handler.rfile.read(min(1024**2, remaining))
                        if not chunk:
                            raise ValueError("Upload was interrupted")
                        if remaining == size and image_suffix(chunk[:IMAGE_SAMPLE]):
                            raise ValueError(IMAGE_REASON)
                        stream.write(chunk)
                        remaining -= len(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.rename(folder / name)
            finally:
                temporary.unlink(missing_ok=True)
                if not any(folder.iterdir()):
                    folder.rmdir()
        finally:
            app.upload_lock.release()
        handler._json(
            {"queued": True, "filename": name, "watching": service.settings.import_watch}, 202
        )
    elif method == "POST":
        body = handler._body()
        if path == "/api/import-download":
            handler._keys(body, {"id"}, {"id"})
            batch = store.batch(body["id"])
            now = time.monotonic()
            with app.lock:
                app.import_downloads = {
                    key: value
                    for key, value in app.import_downloads.items()
                    if value["expires"] > now
                }
                if len(app.import_downloads) >= 64:
                    raise ValueError("Too many pending downloads. Try again in a minute.")
                ticket = secrets.token_hex(32)
                app.import_downloads[ticket] = {"id": batch["id"], "expires": now + 60}
            handler._json({"url": "/api/import-download/" + ticket, "expires_in": 60})
        elif path == "/api/import-review":
            handler._keys(
                body, {"id", "decision", "review_token"}, {"id", "decision", "review_token"}
            )
            handler._json(store.review(body["id"], body["decision"], body["review_token"]))
        elif path == "/api/import-proposal-edit":
            handler._keys(
                body, {"id", "key", "value", "review_token"}, {"id", "key", "value", "review_token"}
            )
            handler._json(store.edit(body["id"], body["key"], body["value"], body["review_token"]))
        elif path == "/api/import-identity":
            handler._keys(body, {"platform", "author"}, {"platform", "author"})
            handler._json({"proposals_created": store.identify(body["platform"], body["author"])})
        elif path == "/api/import-propose":
            handler._keys(
                body, {"key", "value", "record_id", "quote"}, {"key", "value", "record_id", "quote"}
            )
            handler._json({"created": store.propose(**body)})
        elif path in {"/api/import-scan", "/api/import-retry"}:
            handler._keys(
                body,
                {"id"} if path.endswith("retry") else set(),
                {"id"} if path.endswith("retry") else set(),
            )
            batch = store.batch(body["id"]) if "id" in body else None

            def work():
                try:
                    if batch:
                        service.retry(batch["id"])
                    else:
                        service.scan()
                except Exception as exc:
                    app.watcher.error = str(exc)[:500]

            with app.lock:
                if app.import_thread and app.import_thread.is_alive():
                    raise ValueError("An inbox scan or retry is already running")
                app.import_thread = threading.Thread(
                    target=work, daemon=True, name="jarvis-import-request"
                )
                app.import_thread.start()
            handler._json({"queued": True}, 202)
        else:
            handler._json({"error": "Not found"}, 404)
    else:
        handler._json({"error": "Not found"}, 404)
    return True
