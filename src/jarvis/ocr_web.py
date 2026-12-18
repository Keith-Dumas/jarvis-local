"""OCR routes run behind the shared bearer-token and origin guard."""

from urllib.parse import parse_qs, urlsplit


def route(handler, method, path):
    if not path.startswith("/api/ocr/"):
        return False
    jobs = handler.server.app.background
    service = jobs.ocr
    query = {key: values[0] for key, values in parse_qs(urlsplit(handler.path).query).items()}
    action = path.removeprefix("/api/ocr/")
    if method == "GET":
        if action == "status":
            handler._json(service.engine.doctor())
        elif action == "candidates":
            handler._json(service.candidates(query.get("q", ""), query.get("after", "")))
        elif action == "pages":
            handler._json(
                service.pages(
                    query.get("parent"), query.get("status", "pending"), query.get("after", "")
                )
            )
        elif action == "page":
            handler._json(service.page(query.get("id", "")))
        elif action == "jobs":
            handler._json([job for job in jobs.list() if job["kind"] == "ocr"])
        else:
            handler._json({"error": "Not found"}, 404)
    elif method == "POST" and action == "review":
        body = handler._body()
        handler._keys(body, {"id", "revision", "action", "text"}, {"id", "revision", "action"})
        handler._json(
            service.review(body["id"], body["revision"], body["action"], body.get("text"))
        )
    else:
        handler._json({"error": "Not found"}, 404)
    return True
