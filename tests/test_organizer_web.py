import json
import threading
import zipfile

import test_release

from jarvis.web import LocalServer, WebApp


class OrganizerWebTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "fixture-organizer-" * 4)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_scope_auth_validation_and_readonly_preview(self):
        source = self.settings.inbox / "note.md"
        source.write_text("Synthetic note")
        self.assertEqual(
            self.request("/api/organizer/state", headers={"Authorization": ""})[0], 403
        )
        for path in ("discover?path=.", "manifest?query=fixture", "state"):
            self.assertEqual(self.request("/api/organizer/" + path)[0], 200)
        for path in ("discover?limit=0", "manifest?query=a&query=b", "discover?extra=unused"):
            self.assertEqual(self.request("/api/organizer/" + path)[0], 400)
        self.assertEqual(self.request("/api/organizer/preview", {"path": "unknown"})[0], 400)
        self.assertEqual(self.request("/api/organizer/preview")[0], 404)
        status, raw, _ = self.request("/api/organizer/preview", {"path": source.name})
        self.assertEqual(status, 200)
        preview = json.loads(raw)
        self.assertTrue(source.exists())
        self.assertFalse((self.settings.inbox / preview["destination"]).exists())
        source.write_text("Updated after preview")
        body = {"path": source.name, "sha256": preview["sha256"]}
        self.assertEqual(self.request("/api/organizer/move", body)[0], 400)
        self.assertTrue(source.exists())

    def test_queue_validates_digest_and_reports_background_failure(self):
        url = "/api/organizer/ingest"
        self.assertEqual(self.request(url, {"path": "fake.md", "sha256": "unreviewed"})[0], 400)
        self.assertEqual(self.request(url, {"path": "missing.md", "sha256": "0" * 64})[0], 202)
        self.app.import_thread.join(3)
        state = json.loads(self.request("/api/organizer/state")[1])
        self.assertEqual(state["job"]["status"], "error")
        self.assertFalse(state["scan_active"])

    def test_archive_coverage_is_authenticated_and_read_only(self):
        path = self.settings.inbox / "fixture.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("note.txt", "synthetic archive")
        url = "/api/organizer/coverage?path=fixture.zip"
        self.assertEqual(self.request(url, headers={"Authorization": ""})[0], 403)
        self.assertEqual(self.request(url + "&path=other.zip")[0], 400)
        self.assertEqual(self.request("/api/organizer/coverage?path=../other.zip")[0], 400)
        status, raw, _ = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "unindexed")
        self.assertEqual(self.app.imports.store.summary()["records"], 0)
        self.assertTrue(path.is_file())

    def test_bulk_route_persists_review_and_freezes_selection_on_apply(self):
        file = self.settings.inbox / "review.txt"
        file.write_text("Synthetic bulk route")
        url = "/api/organizer/batch"
        self.assertEqual(self.request(url + "-preview", {}, headers={"Authorization": ""})[0], 403)
        self.assertEqual(self.request(url + "-apply", {"id": None})[0], 400)
        status, raw, _ = self.request(url + "-preview", {})
        self.assertEqual(status, 202)
        id = json.loads(raw)["id"]
        self.app.import_thread.join(3)
        plan = json.loads(self.request(f"{url}?id={id}")[1])
        item = plan["items"][0]
        self.assertTrue(file.exists())
        self.assertEqual(plan["selected"], 1)
        self.assertEqual(self.request(url + "-apply", {"id": id})[0], 202)
        self.app.import_thread.join(3)
        self.assertFalse(file.exists())
        body = {"id": item["id"], "selected": False}
        self.assertEqual(self.request(url + "-select", body)[0], 400)
        self.assertEqual(self.request(url + "-undo", {"id": id})[0], 202)
        self.app.import_thread.join(3)
        self.assertEqual(file.read_text(), "Synthetic bulk route")
