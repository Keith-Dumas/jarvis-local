"""Project chat search, scoped notes and reviewed-state API contracts."""

import http.client
import json
import threading

import test_release

from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.web import LocalServer, WebApp


class ProjectWorkspaceTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.projects = ProjectService(self.db)
        self.project = self.projects.create("Cedar")
        self.other = self.projects.create("Other")

    def test_project_chats_page_all_created_ids_without_duplicates_or_other_projects(self):
        expected = [self.projects.new_conversation(self.project, f"Chat {i}") for i in range(125)]
        outside = self.projects.new_conversation(self.other, "Outside sentinel")
        result, before = [], None
        while True:
            page = self.projects.chats(self.project, before=before, limit=17)
            result.extend(row["id"] for row in page["items"])
            self.assertLessEqual(len(page["items"]), 17)
            self.assertNotIn("total", page)
            if not page["has_more"]:
                break
            before = page["next_before"]
        self.assertEqual(result, list(reversed(expected)))
        self.assertNotIn(outside, result)
        self.assertEqual(len(set(result)), 125)

    def test_literal_search_uses_titles_and_user_messages_only(self):
        first = self.projects.new_conversation(self.project, "Title 100% literal_name")
        second = self.projects.new_conversation(self.project, "Another title")
        self.db.add_message(second, "user", r"Remember 100% of literal_name\path")
        for role in ("assistant", "tool", "system"):
            chat = self.projects.new_conversation(self.project, "Other text")
            self.db.add_message(chat, role, "Only generated needle")
        self.projects.new_conversation(self.other, "Title 100% literal_name")
        self.assertEqual(
            [row["id"] for row in self.projects.chats(self.project, "100%")["items"]],
            [second, first],
        )
        self.assertEqual(self.projects.chats(self.project, "Only generated needle")["items"], [])
        self.assertEqual(self.projects.chats(self.project, "not-present")["items"], [])
        self.assertEqual(len(self.projects.chats(self.project, "literal_name")["items"]), 2)

    def test_cursor_cannot_cross_projects_and_invalid_limits_are_rejected(self):
        foreign = self.projects.new_conversation(self.other, "Not in Cedar")
        with self.assertRaises(ValueError):
            self.projects.chats(self.project, before=foreign)
        for kwargs in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"before": 0},
            {"query": "x" * 201},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.projects.chats(self.project, **kwargs)

    def test_archived_project_chats_remain_searchable_without_creating_new_chats(self):
        existing = self.projects.new_conversation(self.project, "Saved history")
        p = self.projects.get(self.project)
        self.projects.update(self.project, p["revision"], p["name"], p["description"], "archived")
        self.assertEqual(self.projects.chats(self.project)["items"][0]["id"], existing)
        with self.assertRaisesRegex(ValueError, "Restore"):
            self.projects.new_conversation(self.project, "Blocked")

    def test_item_quote_changes_and_withdrawal_are_visible_as_review_needed(self):
        path = self.root / "evidence.txt"
        path.write_text("Cedar uses SQLite.")
        service = ImportService(self.settings, self.db)
        batch = service.import_path(path)
        record = service.store.records(import_id=batch["id"])["records"][0]["id"]
        self.projects.pin(self.project, record)
        item = self.projects.item(self.project, "decision", "Use SQLite", record, "uses SQLite")
        self.assertTrue(self.projects.get(self.project)["items"][0]["evidence_current"])
        with self.db.connect() as c:
            c.execute("UPDATE project_items SET quote='missing quote' WHERE id=?", (item,))
        self.assertFalse(self.projects.get(self.project)["items"][0]["evidence_current"])
        with self.db.connect() as c:
            c.execute("UPDATE project_items SET quote='uses SQLite' WHERE id=?", (item,))
            c.execute(
                "UPDATE import_records SET metadata=? WHERE id=?", ('{"withdrawn":true}', record)
            )
        self.assertFalse(self.projects.get(self.project)["items"][0]["evidence_current"])

    def test_authenticated_routes_and_project_note_scope_are_bounded(self):
        # Sources are deliberately empty here: the catalog reports freshness;
        # publication/retrieval validation has its own real-source tests.
        with self.db.connect() as c:
            for i in range(52):
                c.execute(
                    "INSERT INTO summaries VALUES (?,?,?,?,?,?,?,'draft',?,?)",
                    (
                        f"{i:032x}",
                        f"Cedar {i}",
                        "<img src=x> raw note",
                        json.dumps({"filters": {"project_id": self.project}}),
                        "[]",
                        '{"excerpts":0}',
                        "fake",
                        f"2026-10-01T00:{i:02}:00+00:00",
                        f"2026-10-01T00:{i:02}:00+00:00",
                    ),
                )
            c.execute(
                "INSERT INTO summaries VALUES (?,?,?,?,?,?,?,'saved',?,?)",
                (
                    "f" * 32,
                    "Other private sentinel",
                    "Other project",
                    json.dumps({"filters": {"project_id": self.other}}),
                    "[]",
                    '{"excerpts":0}',
                    "fake",
                    "then",
                    "then",
                ),
            )
        app = WebApp(self.agent, "synthetic-project-api-token-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()

        def request(path, auth=True):
            connection = http.client.HTTPConnection(*server.server_address)
            connection.request(
                "GET", path, headers={"Authorization": "Bearer " + app.token} if auth else {}
            )
            response = connection.getresponse()
            data = json.loads(response.read())
            connection.close()
            return response.status, data

        try:
            self.assertEqual(request("/api/projects/notes?id=" + self.project, False)[0], 403)
            status, data = request("/api/projects/notes?id=" + self.project)
            self.assertEqual(status, 200)
            self.assertEqual(len(data["items"]), 50)
            self.assertTrue(data["has_more"])
            self.assertTrue(
                all(row["scope"]["filters"]["project_id"] == self.project for row in data["items"])
            )
            for route in (
                "/api/projects/chats?id=" + self.project + "&limit=0",
                "/api/projects/chats?id=" + self.project + "&q=a&q=b",
                "/api/projects/chats?id=" + self.project + "&bad=1",
                "/api/projects/notes?id=" + self.project + "&id=" + self.other,
            ):
                self.assertEqual(request(route)[0], 400)
            self.assertEqual(request("/api/projects/chats?id=" + self.project)[0], 200)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(2)
