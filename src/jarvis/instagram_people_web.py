"""Authenticated Instagram transcript browsing and local snapshot requests."""

import logging
import threading
from urllib.parse import parse_qs, urlsplit

from .instagram_matches import compare
from .instagram_people import InstagramPeople


class InstagramExports:
    def __init__(self, imports):
        self.people = InstagramPeople(imports)
        self.lock = threading.Lock()
        self.coverage_lock = threading.Lock()
        self.compare_lock = threading.Lock()
        self.job = {"status": "idle", "files": 0, "messages": 0, "directory": None}

    def snapshot(self):
        with self.lock:
            job = dict(self.job)
        if job["status"] in {"idle", "complete"}:
            latest = self.people.latest_export()
            return (
                {"status": "complete", **latest}
                if latest is not None
                else {"status": "idle", "files": 0, "messages": 0, "directory": None}
            )
        return job

    def start(self, author=None, thread=None):
        with self.lock:
            if self.job["status"] == "running":
                raise ValueError("An Instagram transcript snapshot is already running")
            self.job = {"status": "running", "files": 0, "messages": 0, "directory": None}
            worker = threading.Thread(
                target=self._run, args=(author, thread), daemon=True, name="jarvis-instagram-export"
            )
            worker.start()
            return dict(self.job)

    def _run(self, author, thread):
        def progress(directory, files, messages):
            with self.lock:
                self.job.update(directory=directory, files=files, messages=messages)

        try:
            self.people.export(author, thread, progress)
        except ValueError as exc:
            with self.lock:
                self.job.update(status="error", error=str(exc))
        except Exception:
            logging.exception("Instagram transcript snapshot failed")
            with self.lock:
                self.job.update(status="error", error="The local transcript snapshot failed")
        else:
            with self.lock:
                self.job.update(status="complete")


def route(handler, method, path):
    prefix = "/api/instagram-people/"
    if not path.startswith(prefix):
        return False
    exports = handler.server.app.instagram_exports
    people = exports.people
    action = path.removeprefix(prefix)
    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
    if any(len(values) != 1 for values in query.values()):
        raise ValueError("Repeated Instagram transcript query field")
    options = {name: values[0] for name, values in query.items()}
    if method == "GET" and action == "authors":
        handler._keys(options, {"query", "after"}, set())
        result = people.authors(**options)
    elif method == "GET" and action == "matches":
        handler._keys(options, {"after"}, set())
        if not exports.compare_lock.acquire(blocking=False):
            handler._json({"error": "Instagram comparison already running"}, 409)
            return True
        try:
            result = compare(people.database, **options)
        finally:
            exports.compare_lock.release()
    elif method == "GET" and action == "coverage":
        handler._keys(options, set(), set())
        if not exports.coverage_lock.acquire(blocking=False):
            handler._json({"error": "Instagram coverage is already being checked"}, 409)
            return True
        try:
            result = people.coverage()
        finally:
            exports.coverage_lock.release()
    elif method == "GET" and action == "threads":
        handler._keys(options, {"author", "after"}, {"author"})
        result = people.threads(**options)
    elif method == "GET" and action == "messages":
        handler._keys(options, {"author", "thread", "after"}, {"author", "thread"})
        result = people.messages(**options)
    elif method == "GET" and action == "export":
        handler._keys(options, set(), set())
        result = exports.snapshot()
    elif method == "POST" and action == "export":
        handler._keys(options, set(), set())
        body = handler._body()
        if body == {"all": True} and body["all"] is True:
            result = exports.start()
        else:
            handler._keys(body, {"author", "thread"}, {"author", "thread"})
            if not all(isinstance(body[field], str) and body[field] for field in body):
                raise ValueError("Choose an Instagram participant and thread to save")
            result = exports.start(**body)
        handler._json(result, 202)
        return True
    else:
        handler._json({"error": "Instagram participant action not found"}, 404)
        return True
    handler._json(result)
    return True
