"""Project routes behind the existing web authentication and origin checks."""

from urllib.parse import parse_qs, urlsplit

from .projects import ProjectService


def route(handler, method, path):
    if not path.startswith("/api/projects/"):
        return False
    app = handler.server.app
    service = ProjectService(app.agent.database)
    action = path.removeprefix("/api/projects/")
    query = parse_qs(urlsplit(handler.path).query)
    if method == "GET" and action == "list":
        handler._json(service.list())
    elif method == "GET" and action == "imports":
        with app.agent.database.connect() as c:
            handler._json(
                [
                    dict(r)
                    for r in c.execute(
                        "SELECT id,filename FROM imports ORDER BY created_at DESC,id LIMIT 200"
                    )
                ]
            )
    elif method == "GET" and action == "get":
        handler._json(service.get(query.get("id", [""])[0]))
    elif method == "GET" and action == "chats":
        values = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
        if set(values) - {"id", "q", "before", "limit"} or any(
            len(value) != 1 for value in values.values()
        ):
            raise ValueError("Unknown or repeated project chat parameters")
        handler._json(
            service.chats(
                values.get("id", [""])[0],
                values.get("q", [""])[0],
                int(values["before"][0]) if "before" in values else None,
                int(values.get("limit", ["40"])[0]),
            )
        )
    elif method == "GET" and action == "notes":
        values = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
        if set(values) != {"id"} or len(values["id"]) != 1:
            raise ValueError("Project notes require one project ID")
        project_id = values["id"][0]
        with app.agent.database.connect() as c:
            service._project(c, project_id)
            has_more = (
                c.execute(
                    "SELECT 1 FROM summaries WHERE json_extract(scope,'$.filters.project_id')=? "
                    "ORDER BY updated_at DESC LIMIT 1 OFFSET 50",
                    (project_id,),
                ).fetchone()
                is not None
            )
        handler._json(
            {
                "items": app.background.summaries.list(None, project_id),
                "limit": 50,
                "has_more": has_more,
            }
        )
    elif method == "GET" and action == "timeline":
        handler._json(
            service.timeline(query.get("id", [""])[0], int(query.get("offset", ["0"])[0]))
        )
    elif method == "POST":
        body = handler._body()
        fields = {
            "create": ({"name", "description"}, {"name"}),
            "update": (
                {"project_id", "revision", "name", "description", "status"},
                {"project_id", "revision", "name", "description", "status"},
            ),
            "link": ({"project_id", "kind", "value", "platform"}, {"project_id", "kind", "value"}),
            "unlink": ({"project_id", "link_id"}, {"project_id", "link_id"}),
            "pin": ({"project_id", "record_id", "remove"}, {"project_id", "record_id"}),
            "item": (
                {
                    "project_id",
                    "kind",
                    "note",
                    "record_id",
                    "quote",
                    "item_id",
                    "revision",
                    "status",
                },
                {"project_id", "kind", "note"},
            ),
        }
        if action not in fields:
            handler._json({"error": "Not found"}, 404)
            return True
        handler._keys(body, *fields[action])
        result = getattr(service, action)(**body)
        handler._json({"ok": True, "id": result})
    else:
        handler._json({"error": "Not found"}, 404)
    return True
