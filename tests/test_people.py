"""A People link only changes private navigation. All records are synthetic."""

import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import test_release

from jarvis import people
from jarvis.importers.formats import digest
from jarvis.web import LocalServer, WebApp


class PeopleTests(test_release.Fixture):
    def add(
        self,
        label,
        *,
        author="Alex",
        thread="a",
        source="instagram",
        role="participant",
        kind="message",
        stamp="2025-03-10T12:00:00Z",
        body=None,
        **metadata,
    ):
        record = digest(label)
        with self.db.connect() as c:
            c.execute(
                """INSERT INTO import_records
                (id,platform,kind,native_id,thread_id,title,author,role,occurred_at,content,metadata,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record,
                    source,
                    kind,
                    label,
                    thread,
                    "Test thread",
                    author,
                    role,
                    stamp,
                    body if body is not None else label,
                    json.dumps(metadata),
                    "2025-03-11",
                ),
            )
        return record

    def all_ids(self, **options):
        ids, after = [], ""
        for _ in range(100):
            data = people.timeline(self.db, **options, after=after)
            ids.extend(row["id"] for row in data["events"])
            after = data["next"]
            if not after:
                return ids
        self.fail("Timeline did not converge")

    def test_read_only_no_schema_and_empty(self):
        self.assertEqual(people.directory(self.db), {"people": []})
        self.assertEqual(people.timeline(self.db), {"events": [], "next": ""})
        with self.db.connect() as c:
            self.assertFalse(people._exists(c))

    def test_link_and_unlink_are_scoped_without_ownership_or_approval(self):
        anchor = self.add("anchor")
        self.add("another", thread="other")
        self.add("case", author="alex")
        self.add("another account", source="meta")
        second = self.add("second", author="A.", source="meta")
        self.add("different role", role="assistant")
        self.add("removed", withdrawn=True)
        third = self.add("third")

        def unchanged():
            with self.db.connect() as c:
                return {
                    table: [tuple(row) for row in c.execute("SELECT * FROM " + table)]
                    for (table,) in c.execute("""SELECT name FROM sqlite_schema
                         WHERE type='table' AND (name LIKE 'learning_%' OR name IN
                         ('import_records','record_origins','import_identities','app_settings','memory_proposals'))""")
                }

        before = unchanged()
        link = people.link(self.db, record=anchor, confirmed=True, name="  A person  ")
        person = link["person"]
        with self.assertRaisesRegex(ValueError, "already"):
            people.link(self.db, record=third, confirmed=True, name="Other")
        alias = people.link(self.db, record=second, confirmed=True, person=person)
        self.assertEqual(set(self.all_ids(person=person)), {anchor, third, second})
        self.assertEqual(self.all_ids(person=person, platform="meta"), [second])
        self.assertEqual(self.all_ids(person=person, platform="chatgpt"), [])
        directory = people.directory(self.db)["people"]
        self.assertEqual(len(directory), 1)
        self.assertEqual(directory[0]["name"], "A person")
        self.assertEqual(len(directory[0]["links"]), 2)
        self.assertNotIn("anchor", json.dumps(directory))
        for row in people.timeline(self.db)["events"]:
            self.assertEqual(row.get("person") == person, row["id"] in {anchor, second, third})
            self.assertFalse(row["author_is_self"])
        self.assertEqual(unchanged(), before)
        for invalid in [
            {**alias, "person": "0" * 32, "confirmed": True},
            {**alias, "confirmed": 1},
        ]:
            with self.assertRaises(ValueError):
                people.unlink(self.db, **invalid)
        self.assertFalse(people.unlink(self.db, **alias, confirmed=True)["removed_person"])
        self.assertEqual(set(self.all_ids(person=person)), {anchor, third})
        self.assertTrue(people.unlink(self.db, **link, confirmed=True)["removed_person"])
        self.assertEqual(people.directory(self.db)["people"], [])
        self.assertEqual(unchanged(), before)

    def test_renamed_participant_does_not_drop_boundary_messages(self):
        ids = [self.add(f"message-{i}", author=("A" if i % 2 else "B")) for i in range(62)]
        person = people.link(self.db, record=ids[0], confirmed=True, name="One person")["person"]
        people.link(self.db, record=ids[1], confirmed=True, person=person)
        self.assertEqual(self.all_ids(person=person), sorted(ids, reverse=True))
        self.assertEqual(self.all_ids(person=person, order="oldest"), sorted(ids))

    def test_private_path_after_import_stays_out_of_derived_views(self):
        record = self.add("later hidden")
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO imports VALUES ('one','export.zip','unused',0,'complete','{}','now','now')"
            )
            c.execute(
                "INSERT INTO record_origins VALUES ('one',?,'private/chat.json','a')", (record,)
            )
            c.execute(
                "INSERT INTO app_settings VALUES ('private_archive_prefixes',?)",
                (json.dumps(["private/"]),),
            )
        self.assertEqual(self.all_ids(), [])
        self.assertEqual(self.all_ids(platform="instagram"), [])
        self.assertEqual(people.senders(self.db, platform="instagram")["authors"], [])
        with self.assertRaises(ValueError):
            people.link(self.db, record=record, confirmed=True, name="A")

    def test_no_implicit_or_placeholder_links(self):
        for i, kwargs in enumerate(
            [
                {"author": " Instagram   USER "},
                {"author": "[deleted]"},
                {"author": "Facebook User"},
                {"author": "Deleted Account"},
                {"author": "instagrammer"},
                {"author": " "},
                {"thread": ""},
                {"role": "assistant"},
                {"source": "chatgpt", "role": "user"},
                {"source": "github"},
                {"withdrawn": True},
                {"active_branch": False},
                {"kind": "media"},
                {"stamp": None},
            ]
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                people.link(self.db, record=self.add(str(i), **kwargs), name="Name", confirmed=True)
        anchor = self.add("anchor")
        for name, confirmation in [
            ("", True),
            ("x" * 81, True),
            ("a", 1),
            ("x", "yes"),
            ([], True),
            ("x", False),
        ]:
            with self.assertRaises(ValueError):
                people.link(self.db, record=anchor, confirmed=confirmation, name=name)
        self.assertEqual(people.directory(self.db), {"people": []})

    def test_visibility_timezones_and_suggestions(self):
        self.add("media", source="files")
        self.add("ocr", kind="ocr_page")
        self.add("inactive", active_branch=False, author="Alert")
        self.add("removed", withdrawn=True, author="Amy")
        self.add("undated", stamp=None)
        self.add("invalid", stamp="bad")
        first = self.add("one", stamp="2025-03-10T00:01:02+01:00", body="z" * 1000)
        second = self.add(
            "two", source="chatgpt", author="user", role="user", stamp="2025-03-10T00:00:00Z"
        )
        third = self.add("three", source="meta", stamp="2025-03-10T23:59:59.999Z")
        self.assertEqual(self.all_ids(), [third, second, first])
        self.assertEqual(self.all_ids(platform="instagram", author="Alex"), [first])
        self.assertEqual(
            self.all_ids(order="oldest", from_date="2025-03-10", to_date="2025-03-10"),
            [second, third],
        )
        self.assertEqual(
            people.senders(self.db, platform="instagram", prefix="A"), {"authors": ["Alex"]}
        )
        rows = people.timeline(self.db)["events"]
        self.assertLessEqual(len(rows[-1]["excerpt"]), 241)
        self.assertTrue(rows[1]["author_is_self"])
        self.assertFalse(rows[1]["linkable"])

    def test_stable_forward_and_reverse_pages_and_sparse_filters(self):
        records = [
            self.add(
                str(i), author="Alex" if i % 4 else "Bea", source="instagram" if i % 2 else "meta"
            )
            for i in range(72)
        ]
        person = people.link(self.db, name="Alex", record=records[1], confirmed=True)["person"]
        people.link(self.db, person=person, record=records[2], confirmed=True)
        with patch.object(people, "PAGE", 4), patch.object(people, "SCAN_LIMIT", 6):
            for order in ("newest", "oldest"):
                first = list(records)
                if order == "newest":
                    first.reverse()
                self.assertEqual(self.all_ids(order=order), first)
                self.assertEqual(
                    self.all_ids(order=order, platform="meta", author="Bea"),
                    [r for r in first if r in records[::4]],
                )
                self.assertEqual(
                    self.all_ids(order=order, person=person),
                    sorted(set(records) - set(records[::4]), reverse=order == "newest"),
                )

    def test_older_source_beyond_scan_window_still_populates_first_page(self):
        chat = [self.add(str(i), source="chatgpt", author="user", role="user") for i in range(16)]
        for i in range(16):
            self.add(f"newer-{i}")
        with patch.object(people, "SCAN_LIMIT", 8), patch.object(people, "PAGE", 4):
            page = people.timeline(self.db, platform="chatgpt")
            self.assertEqual([r["id"] for r in page["events"]], chat[::-1][:4])
            self.assertEqual(self.all_ids(platform="chatgpt"), chat[::-1])

    def test_racing_links_and_stale_removal_cannot_merge_two_cards(self):
        anchor = self.add("race")
        ready = threading.Barrier(2)

        def confirm(name):
            ready.wait(timeout=5)
            try:
                return people.link(self.db, record=anchor, name=name, confirmed=True)
            except ValueError as exc:
                self.assertIn("already", str(exc))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(confirm, ("First", "Second")))
        self.assertEqual(attempts.count(None), 1)
        self.assertEqual(len(people.directory(self.db)["people"]), 1)
        old = next(result for result in attempts if result)
        people.unlink(self.db, **old, confirmed=True)
        current = people.link(self.db, record=anchor, name="New", confirmed=True)
        with self.assertRaises(ValueError):
            people.unlink(self.db, **old, confirmed=True)
        self.assertEqual(self.all_ids(person=current["person"]), [anchor])

    def test_recheck_withdrawal_and_include_only_future_matches(self):
        anchor = self.add("anchor")
        card = people.link(self.db, record=anchor, name="Alex", confirmed=True)
        same = self.add("future")
        self.add("future other", thread="another")
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"withdrawn": True}), anchor),
            )
        self.assertEqual(self.all_ids(person=card["person"]), [same])
        people.unlink(self.db, **card, confirmed=True)
        with self.assertRaises(ValueError):
            people.link(self.db, record=anchor, name="New", confirmed=True)
        self.assertEqual(people.directory(self.db)["people"], [])

    def test_invalid_filters(self):
        for opts in [
            {"order": "random"},
            {"author": "No platform"},
            {"to_date": "2024-02-30"},
            {"from_date": "2024-01-03", "to_date": "2024-01-02"},
            {"after": "abc"},
            {"after": "0" * 64},
            {"person": "0" * 32},
        ]:
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                people.timeline(self.db, **opts)

    def test_authenticated_web_routes(self):
        self.agent.settings = replace(self.settings, import_watch=False)
        app = WebApp(self.agent, "t" * 40)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def request(path, body=None, auth=True):
            con = http.client.HTTPConnection(*server.server_address)
            headers = {"Authorization": "Bearer " + app.token} if auth else {}
            headers["Content-Type"] = "application/json"
            try:
                con.request(
                    "GET" if body is None else "POST",
                    "/api/people/" + path,
                    None if body is None else json.dumps(body),
                    headers,
                )
                response = con.getresponse()
                return response.status, json.loads(response.read())
            finally:
                con.close()

        record = self.add("request")
        good = {"record": record, "name": "Sample", "confirmed": True}
        for route in ("timeline", "directory", "senders?platform=instagram"):
            self.assertEqual(request(route, auth=False)[0], 403)
            self.assertEqual(request(route)[0], 200)
        self.assertEqual(request("link", good, False)[0], 403)
        self.assertEqual(request("timeline?person=a&person=b")[0], 400)
        self.assertEqual(request("timeline?include_hidden=true")[0], 400)
        self.assertEqual(request("link", {**good, "author": "Other"})[0], 400)
        self.assertEqual(request("link", {"record": record, "name": "Other"})[0], 400)
        status, link = request("link", good)
        self.assertEqual(status, 200)
        self.assertEqual(request("unlink", {**link, "confirmed": True})[0], 200)
