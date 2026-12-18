"""Recovery routes; caller has already checked authentication and request origin."""

from urllib.parse import urlsplit

from .operations import RecoveryService


def route(handler, method, path):
    if not path.startswith("/api/recovery/"):
        return False
    app = handler.server.app
    service = RecoveryService(app.agent.settings, app.agent.database)
    if urlsplit(handler.path).query:
        raise ValueError("Recovery requests take no query parameters")
    if method == "GET" and path == "/api/recovery/state":
        handler._json(service.snapshot())
    elif method == "POST" and path == "/api/recovery/backup":
        body = handler._body()
        handler._keys(body, {"mode"}, {"mode"})
        service.validate(body, None)
        plan = service.plan(body["mode"])
        if not plan["can_start"]:
            raise ValueError(plan["unavailable_reason"])
        handler._json({"id": app.background.enqueue("backup", body)}, 202)
    else:
        handler._json({"error": "Not found"}, 404)
    return True
