"""v0.4 routes; called only after the existing authentication/origin guard."""

from urllib.parse import parse_qs, urlsplit

from . import inbox_memory
from .identity import OwnerIdentityService
from .knowledge import neighbors
from .profile import ProfileService, token
from .warm_runner import release_idle


def route(handler, method, path):
    if not path.startswith("/api/continuity/"):
        return False
    app = handler.server.app
    jobs = app.background
    profile = ProfileService(app.agent.database)
    action = path.removeprefix("/api/continuity/")
    query = parse_qs(urlsplit(handler.path).query)
    if method == "GET" and action == "state":
        handler._json(
            {
                "jobs": jobs.list(),
                "imports_paused": jobs.imports_paused(),
                "summaries": jobs.summaries.list(),
                "profile": profile.snapshot(),
                "new_memory_token": token(None),
            }
        )
    elif method == "GET" and action == "inbox-memory":
        handler._json(inbox_memory.status(app.agent.database))
    elif method == "GET" and action == "context":
        handler._json(neighbors(app.agent.database, query.get("id", [""])[0]))
    elif method == "GET" and action == "owner-aliases":
        handler._json(OwnerIdentityService(app.agent.database).snapshot())
    elif method == "POST":
        body = handler._body()
        if action == "inbox-lookup":
            from .inbox_lookup import lookup, preview

            handler._keys(body, {"query", "platform", "owner_only", "page"}, {"query"})
            agent = app.agent
            handler._json(preview(lookup(agent.database, agent.settings.inbox, **body)))
        elif action == "search":
            handler._keys(body, {"query", "filters", "semantic"}, {"query"})
            if type(body.get("semantic", False)) is not bool:
                raise ValueError("semantic must be boolean")
            if body.get("semantic"):
                # Avoid competing with chat or a background model request.
                import fcntl

                with open(str(app.agent.database.path) + ".agent.lock", "a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as exc:
                        raise ValueError("A model is busy. Use text search or wait.") from exc
                    release_idle(app.agent.database.path)
                    result = app.agent.retriever.search(body["query"], 10, body.get("filters"))
            else:
                result = app.agent.retriever.search(
                    body["query"], 10, body.get("filters"), semantic=False
                )
            handler._json(result)
        elif action == "inbox-memory":
            handler._keys(body, {"model"}, {"model"})
            inbox_memory.configure(jobs, body["model"])
            handler._json(inbox_memory.status(app.agent.database))
        elif action == "enqueue":
            handler._keys(body, {"kind", "scope", "options"}, {"kind", "scope"})
            handler._json(
                {"id": jobs.enqueue(body["kind"], body["scope"], body.get("options"))}, 202
            )
        elif action == "control":
            handler._keys(body, {"id", "action"}, {"id", "action"})
            jobs.control(body["id"], body["action"])
            handler._json({"ok": True})
        elif action == "imports":
            handler._keys(body, {"paused"}, {"paused"})
            jobs.set_imports_paused(body["paused"])
            handler._json({"ok": True})
        elif action == "summary":
            handler._keys(body, {"id", "status"}, {"id", "status"})
            jobs.summaries.review(body["id"], body["status"])
            handler._json({"ok": True})
        elif action == "profile":
            handler._keys(body, {"key", "value", "review_token", "delete"}, {"key", "review_token"})
            if type(body.get("delete", False)) is not bool:
                raise ValueError("delete must be boolean")
            profile.update(
                body["key"], body.get("value"), body["review_token"], body.get("delete", False)
            )
            handler._json({"ok": True})
        elif action == "unlink":
            handler._keys(body, {"platform", "author"}, {"platform", "author"})
            profile.unlink(body["platform"], body["author"])
            handler._json({"ok": True})
        elif action == "owner-aliases":
            handler._keys(body, {"aliases", "review_token"}, {"aliases", "review_token"})
            handler._json(
                OwnerIdentityService(app.agent.database).replace_aliases(
                    body["aliases"], body["review_token"]
                )
            )
        else:
            handler._json({"error": "Not found"}, 404)
    else:
        handler._json({"error": "Not found"}, 404)
    return True
