"""Authenticated, local-only People directory and timeline routes."""

from urllib.parse import parse_qs, urlsplit

from . import people


def route(handler, method, path):
    prefix = "/api/people/"
    if not path.startswith(prefix):
        return False
    action = path.removeprefix(prefix)
    db = handler.server.app.agent.database
    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
    if any(len(values) != 1 for values in query.values()):
        raise ValueError("Repeated timeline query field")
    options = {name: values[0] for name, values in query.items()}
    if method == "GET" and action == "timeline":
        handler._keys(
            options,
            {"person", "platform", "author", "from_date", "to_date", "order", "after"},
            set(),
        )
        result = people.timeline(db, **options)
    elif method == "GET" and action == "senders":
        handler._keys(options, {"platform", "prefix"}, {"platform"})
        result = people.senders(db, **options)
    elif method == "GET" and action == "directory":
        handler._keys(options, set(), set())
        result = people.directory(db)
    elif method == "POST" and action in {"link", "unlink"}:
        handler._keys(options, set(), set())
        body = handler._body(maximum=4096)
        if action == "link":
            handler._keys(body, {"person", "record", "name", "confirmed"}, {"record", "confirmed"})
            result = people.link(db, **body)
        else:
            required = {"person", "link", "confirmed"}
            handler._keys(body, required, required)
            result = people.unlink(db, **body)
    else:
        return False
    handler._json(result)
    return True
