"""Bounded Library browsing on synthetic, temporary databases only."""

from __future__ import annotations

import base64
import json
import threading
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import urlencode

import test_release

from jarvis.database import Database
from jarvis.import_store import ImportStore
from jarvis.knowledge import lexical
from jarvis.web import LocalServer, WebApp


class LibraryFixture(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.store = ImportStore(self.db)

    def record(
        self,
        ident,
        *,
        created_at="2026-10-01T12:00:00+00:00",
        occurred_at="2026-09-01T12:00:00+00:00",
        platform="github",
        kind="document",
        author="Fixture",
        thread_id="thread-one",
        content="Cedar evidence",
        metadata=None,
        extra_chunk=False,
    ):
        record_id = f"{ident:064x}"
        chunks = [{"ordinal": 0, "start_line": 1, "end_line": 1, "text": content}]
        if extra_chunk:
            chunks.append({"ordinal": 1, "start_line": 2, "end_line": 2, "text": content})
        document_id = self.db.replace_document(
            f"import://fixture/{record_id}", record_id, "text/plain", chunks
        )
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO import_records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record_id,
                    platform,
                    kind,
                    str(ident),
                    thread_id,
                    f"Fixture record {ident}",
                    author,
                    "user",
                    occurred_at,
                    content,
                    json.dumps(metadata or {}),
                    document_id,
                    created_at,
                ),
            )
        return record_id

    def origin(self, import_number, record_id, member="fixture.txt"):
        import_id = f"{import_number:064x}"
        now = "2026-10-01T12:00:00+00:00"
        with self.db.connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO imports VALUES (?,?,?,?,?,?,?,?)",
                (import_id, "fixture.zip", "/synthetic/original", 10, "complete", "{}", now, now),
            )
            connection.execute(
                "INSERT INTO record_origins VALUES (?,?,?,?)",
                (import_id, record_id, member, "fixture"),
            )
        return import_id

    def proposals(self, count, *, key="profile.fixture", value=None):
        record_id = self.record(1000000)
        rows = []
        for ident in reversed(range(1, count + 1)):
            day = 3 if ident <= 200 else 2 if ident <= 400 else 1
            rows.append(
                (
                    f"{ident:064x}",
                    key,
                    value if value is not None else f"Value {ident}",
                    record_id,
                    "Cedar evidence",
                    "user_selected",
                    "pending",
                    f"2026-10-0{day}T12:00:00+00:00",
                    None,
                )
            )
        with self.db.connect() as connection:
            connection.executemany("INSERT INTO memory_proposals VALUES (?,?,?,?,?,?,?,?,?)", rows)
        return record_id

    @staticmethod
    def ids(page):
        return [row["id"] for row in page["records"]]


class LibraryPagingTests(LibraryFixture):
    def test_existing_library_builds_indexes_without_changing_records_or_version(self):
        wanted = self.record(1)
        self.record(2, platform="instagram")
        with self.db.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            connection.execute("DROP INDEX import_records_platform_recent")
            connection.execute("DROP INDEX import_records_event_date")

        reopened = Database(self.db.path)

        with reopened.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
            self.assertTrue(
                {"import_records_platform_recent", "import_records_event_date"}.issubset(
                    row["name"] for row in connection.execute("PRAGMA index_list(import_records)")
                )
            )
            self.assertEqual(
                connection.execute("SELECT count(*) FROM import_records").fetchone()[0], 2
            )
        page = ImportStore(reopened).records_page(filters={"platform": "github"})
        self.assertEqual(self.ids(page), [wanted])

    def test_created_at_desc_id_asc_ties_have_no_duplicates_or_missing_rows(self):
        old = "2026-09-30T12:00:00+00:00"
        for ident in (5, 2, 4, 1, 6, 3):
            self.record(ident, created_at=old if ident > 3 else "2026-10-01T12:00:00+00:00")
        cursor = None
        found = []
        for limit in (2, 1, 2, 2):
            page = self.store.records_page(limit=limit, cursor=cursor)
            found.extend(self.ids(page))
            self.assertEqual(page["limit"], limit)
            self.assertNotIn("total", page)
            self.assertNotIn("offset", page)
            cursor = page["next_cursor"]
        self.assertEqual(found, [f"{ident:064x}" for ident in range(1, 7)])
        self.assertFalse(page["has_more"])
        self.assertIsNone(cursor)

    def test_newer_import_between_pages_does_not_shift_existing_rows(self):
        expected = [self.record(ident) for ident in (1, 2, 3, 4)]
        first = self.store.records_page(limit=2)
        newest = self.record(9, created_at="2026-10-02T12:00:00+00:00")
        second = self.store.records_page(limit=2, cursor=first["next_cursor"])
        self.assertEqual(self.ids(first) + self.ids(second), expected)
        self.assertEqual(self.ids(self.store.records_page(limit=1)), [newest])

    def test_withdrawn_inactive_and_changed_eligibility_are_excluded(self):
        current = self.record(1)
        self.record(2, metadata={"withdrawn": True})
        self.record(3, metadata={"active_branch": False})
        changed = self.record(4)
        last = self.record(5)
        first = self.store.records_page(limit=1)
        self.assertEqual(self.ids(first), [current])
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET metadata=? WHERE id=?",
                (json.dumps({"withdrawn": True}), changed),
            )
        next_page = self.store.records_page(cursor=first["next_cursor"])
        self.assertEqual(self.ids(next_page), [last])
        self.assertEqual(self.ids(self.store.records_page(query="Cedar")), [current, last])
        # Historical source details remain available, even when no longer retrieved.
        self.assertEqual(self.store.record(changed)["id"], changed)

    def test_combined_filters_match_existing_search_date_and_repository_semantics(self):
        wanted = self.record(
            1,
            occurred_at="2026-09-30T23:59:59+00:00",
            metadata={"repository": "fixture/repository"},
        )
        self.record(2, occurred_at="2026-10-01T00:00:00+00:00")
        self.record(3, platform="instagram")
        self.record(4, author="Other")
        self.record(5, thread_id="thread-two")
        self.record(6, kind="code")
        page = self.store.records_page(
            query="Cedar",
            kind="document",
            filters={
                "platform": "github",
                "author": "Fixture",
                "from_date": "2026-09-01",
                "to_date": "2026-09-30",
                "thread_id": "thread-one",
                "repository": "fixture/repository",
            },
        )
        self.assertEqual(self.ids(page), [wanted])
        self.assertEqual(page["records"][0]["repository"], "fixture/repository")
        self.assertEqual(page["records"][0]["thread_id"], "thread-one")

    def test_date_pages_keep_utc_boundaries_and_import_order_in_both_plans(self):
        first_id = self.record(1, occurred_at="2026-10-02T01:00:00+02:00")
        second_id = self.record(2, platform="instagram", occurred_at="2026-10-01T00:00:00Z")
        self.record(3, occurred_at="2026-10-01T01:59:00+02:00")
        self.record(4, occurred_at="2026-10-02T00:00:00Z")
        self.record(5, occurred_at=None)
        self.record(6, occurred_at="2026-10-01T12:00:00Z", metadata={"withdrawn": True})
        window = {"from_date": "2026-10-01", "to_date": "2026-10-01"}
        first = self.store.records_page(filters=window, limit=1, query="Cedar")
        self.assertEqual(self.ids(first), [first_id])
        with patch("jarvis.import_store.SPARSE_PAGE_MATCHES", 1):
            second = self.store.records_page(
                filters=window, query="Cedar", cursor=first["next_cursor"]
            )
        self.assertEqual(self.ids(second), [second_id])
        self.assertIsNone(second["next_cursor"])

    def test_project_membership_and_import_origins_never_duplicate_records(self):
        wanted = self.record(1)
        excluded = self.record(2)
        import_id = self.origin(100, wanted)
        self.origin(100, wanted, "second.txt")
        self.origin(200, excluded)
        project_id = "a" * 32
        now = "2026-10-01T12:00:00+00:00"
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO projects VALUES (?,?,?,'active',1,?,?)",
                (project_id, "Fixture project", "Synthetic", now, now),
            )
            connection.execute(
                "INSERT INTO project_records VALUES (?,?,?)", (project_id, wanted, now)
            )
        self.assertEqual(self.ids(self.store.records_page(import_id=import_id)), [wanted])
        self.assertEqual(
            self.ids(self.store.records_page(filters={"project_id": project_id})), [wanted]
        )
        self.assertEqual(self.store.records_page(import_id="f" * 64)["records"], [])
        self.assertEqual(len(self.store.record(wanted)["origins"]), 2)

    def test_author_without_platform_matches_all_platforms_with_other_filters_and_cursor(self):
        wanted = self.record(1)
        other_platform = self.record(2, platform="instagram")
        self.record(3, author="Other")
        self.record(4, content="Maple evidence")
        filters = {"author": "Fixture", "thread_id": "thread-one", "from_date": "2026-09-01"}
        first = self.store.records_page(filters=filters, query="Cedar", limit=1)
        self.assertEqual(self.ids(first), [wanted])
        second = self.store.records_page(
            filters=filters, query="Cedar", cursor=first["next_cursor"]
        )
        self.assertEqual(self.ids(second), [other_platform])
        self.assertFalse(second["has_more"])

    def test_fts_matches_tokens_not_substrings_and_deduplicates_multiple_chunks(self):
        wanted = self.record(1, extra_chunk=True)
        self.record(2, content="Maple evidence")
        self.assertEqual(self.ids(self.store.records_page(query="Cedar")), [wanted])
        self.assertEqual(self.store.records_page(query="Ced")["records"], [])
        self.assertEqual(self.store.records_page(query="the and ???")["records"], [])
        self.assertEqual(self.ids(self.store.records_page(query='"Cedar" OR *')), [wanted])
        self.assertEqual(self.store.records_page(query="Cedar")["search_mode"], "lexical")

    def test_platform_search_uses_same_cursor_for_sparse_and_dense_matches(self):
        wanted = self.record(1, extra_chunk=True)
        self.record(2, platform="instagram")
        last = self.record(3)
        self.record(4, metadata={"withdrawn": True})
        filters = {"platform": "github"}
        first = self.store.records_page(query="Cedar", filters=filters, limit=1)
        self.assertEqual(self.ids(first), [wanted])

        with patch("jarvis.import_store.SPARSE_PAGE_MATCHES", 1):
            second = self.store.records_page(
                query="Cedar", filters=filters, cursor=first["next_cursor"]
            )
        self.assertEqual(self.ids(second), [last])
        self.assertFalse(second["has_more"])
        self.assertEqual(self.ids(self.store.records_page(query="missing", filters=filters)), [])

    def test_sparse_platform_filters_do_not_scan_remainder_of_platform(self):
        wanted = self.record(
            1, platform="instagram", kind="attachment", metadata={"repository": "fixture/repo"}
        )
        with self.db.connect() as connection:
            connection.execute(
                """
                WITH RECURSIVE numbers(n) AS (VALUES(2) UNION ALL SELECT n+1 FROM numbers WHERE n<5000)
                INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,
                   content,created_at,occurred_at)
                SELECT printf('%064x', n),'instagram','message',CAST(n AS TEXT),'another-thread',
                   'Synthetic record','Another sender','participant','','2026-10-02T00:00:00Z',
                   '2026-10-02T00:00:00Z'
                FROM numbers
                """
            )
        connect = self.db.connect

        @contextmanager
        def limited_connection():
            with connect() as connection:
                # A selective lookup fits. A scan of the common platform does not.
                connection.set_progress_handler(lambda: 1, 10000)
                yield connection

        with patch.object(self.db, "connect", side_effect=limited_connection):
            for additional in (
                {"kind": "attachment"},
                {"author": "Fixture"},
                {"thread_id": "thread-one"},
                {"repository": "fixture/repo"},
                {"from_date": "2026-09-01", "to_date": "2026-09-01"},
            ):
                with self.subTest(additional=additional):
                    filters = {"platform": "instagram", **additional}
                    kind = filters.pop("kind", "")
                    page = self.store.records_page(filters=filters, kind=kind)
                    self.assertEqual(self.ids(page), [wanted])
            self.assertEqual(
                self.ids(self.store.records_page(filters={"to_date": "2026-09-01"})), [wanted]
            )
            self.assertEqual(
                [
                    item["record_id"]
                    for item in lexical(self.db, "", filters={"to_date": "2026-09-01"})
                ],
                [wanted],
            )

    def test_cursor_is_bound_to_query_and_all_filters_but_not_page_size(self):
        for ident in (1, 2, 3):
            self.record(ident)
        import_id = self.origin(100, f"{1:064x}")
        cursor = self.store.records_page(query=" Cedar ", limit=1)["next_cursor"]
        for changes in (
            {"query": "Maple"},
            {"query": "Cedar", "kind": "document"},
            {"query": "Cedar", "import_id": import_id},
            {"query": "Cedar", "filters": {"platform": "github"}},
            {"query": "Cedar", "filters": {"author": "Fixture"}},
            {"query": "Cedar", "filters": {"from_date": "2026-09-01"}},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "cursor"):
                self.store.records_page(cursor=cursor, **changes)
        page = self.store.records_page(
            query="Cedar", limit=2, cursor=cursor, filters={"author": ""}
        )
        self.assertEqual(self.ids(page), [f"{2:064x}", f"{3:064x}"])

    def test_invalid_or_tampered_cursor_is_rejected(self):
        self.record(1)
        self.record(2)
        cursor = self.store.records_page(limit=1)["next_cursor"]
        payload = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        invalid = ["", "!invalid!", "a" * 1025, 42, "bnVsbA"]
        for changes in (
            {"v": True},
            {"v": 2},
            {"scope": "wrong"},
            {"created_at": "not-a-date"},
            {"created_at": None},
            {"id": "wrong"},
            {"offset": 100},
        ):
            invalid.append(
                base64.urlsafe_b64encode(json.dumps({**payload, **changes}).encode()).decode()
            )
        for value in invalid:
            with self.subTest(cursor=value), self.assertRaises(ValueError):
                self.store.records_page(cursor=value)

    def test_invalid_limits_queries_and_filter_values_are_rejected(self):
        for changes in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"limit": "2"},
            {"query": None},
            {"query": "x" * 4001},
            {"kind": None},
            {"kind": "x" * 501},
            {"import_id": "bad"},
            {"filters": {"unknown": "value"}},
            {"filters": {"author": 42}},
            {"filters": {"platform": "x" * 501}},
            {"filters": {"project_id": "bad"}},
            {"filters": {"from_date": "2026-02-30"}},
            {"filters": {"from_date": "2026-10-01", "to_date": "2026-09-01"}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.records_page(**changes)

    def test_queries_are_bounded_without_count_offset_or_content_like(self):
        self.record(1)
        self.record(2)
        statements = []
        original = self.db.connect

        @contextmanager
        def traced():
            with original() as connection:
                connection.set_trace_callback(statements.append)
                yield connection

        self.db.connect = traced
        first = self.store.records_page(limit=1)
        self.store.records_page(limit=1, cursor=first["next_cursor"])
        self.store.records_page(query="Cedar", limit=1)
        selects = [sql.lower() for sql in statements if " FROM import_records r WHERE " in sql]
        self.assertEqual(len(selects), 3)
        self.assertTrue(all("limit 2" in sql for sql in selects))
        self.assertTrue(
            all(
                "count(" not in sql and "offset" not in sql and "like" not in sql for sql in selects
            )
        )
        self.assertIn("chunks_fts match", selects[-1])
        self.assertIn("r.created_at<=", selects[1])

    def test_legacy_records_offset_and_total_remain_available(self):
        self.record(1)
        self.record(2, metadata={"withdrawn": True})
        result = self.store.records(query="Ceda", limit=1, offset=1)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["offset"], 1)
        self.assertEqual(self.ids(result), [f"{2:064x}"])


class LibraryPagingWebTests(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        super().tearDown()

    request = test_release.WebTests.request

    def test_authenticated_page_route_and_legacy_route(self):
        expected = [self.record(1), self.record(2)]
        status, raw, _ = self.request("/api/import-record-page?limit=1&q=Cedar")
        self.assertEqual(status, 200)
        first = json.loads(raw)
        self.assertEqual(self.ids(first), expected[:1])
        self.assertTrue(first["has_more"])
        status, raw, _ = self.request(
            "/api/import-record-page?"
            + urlencode({"limit": 1, "q": "Cedar", "cursor": first["next_cursor"]})
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.ids(json.loads(raw)), expected[1:])
        self.assertEqual(
            self.request("/api/import-record-page", headers={"Authorization": ""})[0], 403
        )
        status, raw, _ = self.request("/api/import-records?offset=1&q=Ceda")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["total"], 2)
        self.assertEqual(self.ids(json.loads(raw)), expected[1:])

    def test_route_rejects_unknown_duplicate_and_invalid_parameters(self):
        for query in (
            "offset=0",
            "unexpected=value",
            "limit=1&limit=2",
            "author=A&author=B",
            "limit=0",
            "limit=101",
            "limit=wrong",
            "cursor=",
            "from_date=2026-02-30",
            "project_id=wrong",
            "q=" + "x" * 4001,
        ):
            with self.subTest(query=query):
                self.assertEqual(self.request("/api/import-record-page?" + query)[0], 400)

    def test_proposal_page_route_and_legacy_list(self):
        self.proposals(3)
        status, raw, _ = self.request("/api/import-proposal-page?status=pending&limit=1&q=fixture")
        self.assertEqual(status, 200)
        first = json.loads(raw)
        self.assertEqual(first["proposals"][0]["id"], f"{1:064x}")
        self.assertTrue(first["has_more"])
        status, raw, _ = self.request(
            "/api/import-proposal-page?"
            + urlencode(
                {"status": "pending", "limit": 2, "q": "fixture", "cursor": first["next_cursor"]}
            )
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [p["id"] for p in json.loads(raw)["proposals"]], [f"{2:064x}", f"{3:064x}"]
        )
        self.assertEqual(
            self.request("/api/import-proposal-page", headers={"Authorization": ""})[0], 403
        )
        status, raw, _ = self.request("/api/import-proposals")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(raw), list)
        self.assertEqual(len(json.loads(raw)), 3)

    def test_proposal_route_rejects_invalid_or_repeated_parameters(self):
        for query in (
            "offset=0",
            "unexpected=value",
            "status=pending&status=all",
            "q=A&q=B",
            "limit=0",
            "limit=101",
            "limit=wrong",
            "cursor=",
            "status=",
            "status=unknown",
            "q=" + "x" * 301,
        ):
            with self.subTest(query=query):
                self.assertEqual(self.request("/api/import-proposal-page?" + query)[0], 400)

    def test_authenticated_single_proposal_is_available_beyond_the_legacy_list_cap(self):
        self.proposals(507)
        ident = f"{507:064x}"
        status, raw, _ = self.request("/api/import-proposal/" + ident)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), self.store.proposal(ident))
        self.assertTrue(json.loads(raw)["alternatives"])
        self.assertEqual(
            self.request("/api/import-proposal/" + ident, headers={"Authorization": ""})[0], 403
        )
        self.assertEqual(self.request("/api/import-proposal/invalid")[0], 400)
        self.assertEqual(self.request("/api/import-proposal/" + "f" * 64)[0], 400)


class ProposalPagingTests(LibraryFixture):
    def test_single_lookup_matches_paged_effective_edits_and_reviewed_status(self):
        self.proposals(507)
        ident = f"{507:064x}"
        opened = self.store.proposal(ident)
        self.assertNotIn(ident, [p["id"] for p in self.store.proposals()])
        self.store.edit(ident, "preferences.updated", "Edited", opened["review_token"])
        latest = self.store.proposal(ident)
        self.assertEqual(latest, self.store.proposals_page(query="updated")["proposals"][0])
        self.assertEqual(latest["quote"], opened["quote"])
        self.assertNotEqual(latest["review_token"], opened["review_token"])
        self.db.upsert_memory("preferences.updated", "Changed elsewhere", "synthetic")
        changed = self.store.proposal(ident)
        self.assertTrue(changed["conflict"])
        self.assertNotEqual(changed["review_token"], latest["review_token"])
        self.store.review(ident, "approve", changed["review_token"])
        self.assertEqual(
            self.store.proposal(ident), self.store.proposals_page(status="approved")["proposals"][0]
        )
        for value in (None, [], "", "bad", "f" * 64):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.proposal(value)

    def test_more_than_500_suggestions_are_reachable_with_stable_ties(self):
        self.proposals(507)
        legacy = self.store.proposals()
        self.assertEqual(len(legacy), 500)
        found = []
        cursor = None
        while True:
            page = self.store.proposals_page(limit=37, cursor=cursor)
            found.extend(page["proposals"])
            self.assertLessEqual(len(page["proposals"]), 37)
            if not page["has_more"]:
                self.assertIsNone(page["next_cursor"])
                break
            cursor = page["next_cursor"]
        self.assertEqual([p["id"] for p in found], [f"{ident:064x}" for ident in range(1, 508)])
        self.assertEqual(found[:500], legacy)
        self.assertTrue(all(p["alternatives"] for p in found))

    def test_cursor_remains_valid_after_boundary_suggestion_is_approved(self):
        self.proposals(507)
        first = self.store.proposals_page(limit=10)
        boundary = first["proposals"][-1]
        self.store.review(boundary["id"], "approve", boundary["review_token"])
        next_page = self.store.proposals_page(limit=10, cursor=first["next_cursor"])
        self.assertEqual(
            [p["id"] for p in next_page["proposals"]], [f"{ident:064x}" for ident in range(11, 21)]
        )
        self.assertEqual(len(self.store.proposals_page(status="approved")["proposals"]), 1)
        self.assertTrue(all(p["conflict"] for p in next_page["proposals"]))

    def test_effective_edit_tokens_conflicts_and_original_quotes_match_legacy(self):
        self.proposals(3)
        opened = self.store.proposals_page(limit=1)["proposals"][0]
        self.db.upsert_memory("preferences.fixture", "Existing", "synthetic")
        self.store.edit(opened["id"], "preferences.fixture", "Edited value", opened["review_token"])
        latest = self.store.proposals_page(limit=1)["proposals"][0]
        legacy = self.store.proposals()[0]
        self.assertEqual(latest, legacy)
        self.assertTrue(latest["edited"])
        self.assertTrue(latest["conflict"])
        self.assertEqual(latest["quote"], opened["quote"])
        self.assertEqual(latest["original_value"], opened["value"])
        self.assertNotEqual(latest["review_token"], opened["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.review(opened["id"], "approve", opened["review_token"])
        self.db.upsert_memory("preferences.fixture", "Changed elsewhere", "synthetic")
        changed = self.store.proposals_page(limit=1)["proposals"][0]
        self.assertNotEqual(changed["review_token"], latest["review_token"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.edit(latest["id"], latest["key"], "Stale draft", latest["review_token"])
        self.assertEqual(changed, self.store.proposals()[0])

    def test_alternatives_are_visible_across_page_and_key_filter_boundaries(self):
        self.proposals(3)
        first = self.store.proposals_page(limit=1, query="fixture")["proposals"][0]
        self.assertTrue(first["alternatives"])
        # Reviewing one other value does not erase the remaining cross-page alternative.
        other = self.store.proposals_page(limit=3)["proposals"][-1]
        self.store.review(other["id"], "reject", other["review_token"])
        self.assertTrue(self.store.proposals_page(limit=1)["proposals"][0]["alternatives"])
        remaining = self.store.proposals_page(limit=2)["proposals"][-1]
        self.store.edit(
            remaining["id"], remaining["key"], first["value"], remaining["review_token"]
        )
        self.assertFalse(self.store.proposals_page(limit=1)["proposals"][0]["alternatives"])

    def test_reviewed_status_serialization_and_all_queue_match_legacy(self):
        self.proposals(4)
        opened = self.store.proposals()
        self.store.review(opened[0]["id"], "approve", opened[0]["review_token"])
        updated = self.store.proposals()
        self.store.review(updated[0]["id"], "reject", updated[0]["review_token"])
        for status in ("pending", "approved", "rejected", "all"):
            with self.subTest(status=status):
                self.assertEqual(
                    self.store.proposals_page(status=status)["proposals"],
                    self.store.proposals(status),
                )

    def test_withdrawn_source_remains_reviewable_for_rejection_but_not_approval(self):
        record_id = self.proposals(1)
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET metadata=? WHERE id=?", ('{"withdrawn":true}', record_id)
            )
        proposal = self.store.proposals_page()["proposals"][0]
        self.assertEqual(proposal, self.store.proposals()[0])
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.store.review(proposal["id"], "approve", proposal["review_token"])
        self.store.review(proposal["id"], "reject", proposal["review_token"])
        self.assertEqual(self.store.proposals_page()["proposals"], [])

    def test_key_search_uses_effective_key_and_escapes_literal_wildcards(self):
        self.proposals(2, key="profile.%_fixture\\")
        opened = self.store.proposals()[0]
        self.store.edit(opened["id"], "preferences.other", "Edited", opened["review_token"])
        page = self.store.proposals_page(query="%_fixture\\")
        self.assertEqual(len(page["proposals"]), 1)
        self.assertEqual(page["proposals"][0]["key"], "profile.%_fixture\\")
        self.assertEqual(
            self.store.proposals_page(query="other")["proposals"][0]["id"], opened["id"]
        )
        self.assertEqual(self.store.proposals_page(query="missing")["proposals"], [])

    def test_cursors_are_scoped_to_status_key_query_and_endpoint(self):
        self.proposals(3)
        first = self.store.proposals_page(limit=1, query=" fixture ")
        cursor = first["next_cursor"]
        for changes in ({"status": "all", "query": "fixture"}, {"query": "profile"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "cursor"):
                self.store.proposals_page(cursor=cursor, **changes)
        second = self.store.proposals_page(limit=2, query="fixture", cursor=cursor)
        self.assertEqual(len(second["proposals"]), 2)
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.store.records_page(cursor=cursor)
        self.record(1)
        record_cursor = self.store.records_page(limit=1)["next_cursor"]
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.store.proposals_page(cursor=record_cursor)

    def test_invalid_status_key_queries_limits_and_cursors_are_rejected(self):
        for changes in (
            {"status": "unknown"},
            {"status": []},
            {"query": None},
            {"query": "x" * 301},
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"limit": "2"},
            {"cursor": ""},
            {"cursor": "!invalid!"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.proposals_page(**changes)
