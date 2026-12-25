"""Library query optimizations must preserve exact visibility, attribution and paging."""

from contextlib import contextmanager
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis.knowledge import lexical


class LibraryFastPathTests(LibraryFixture):
    def bulk(self, count=5000):
        """Build distinct documents with a common token, all imported at the same time."""
        with self.db.connect() as c:
            c.execute(
                """WITH RECURSIVE numbers(n) AS (VALUES(1) UNION ALL
                    SELECT n+1 FROM numbers WHERE n<?)
                INSERT INTO documents(id,path,sha256,mime_type,ingested_at)
                SELECT n,'import://test/'||n,printf('%064x',n),'text/plain','2026-10-01'
                FROM numbers""",
                (count,),
            )
            c.execute(
                """INSERT INTO chunks(document_id,ordinal,start_line,end_line,text)
                SELECT id,0,1,1,'Cedar' FROM documents"""
            )
            c.execute(
                """INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,
                author,role,occurred_at,content,document_id,created_at)
                SELECT sha256,'github','document',id,'thread','Synthetic','Fixture','user',
                datetime('2026-09-01', '+'||id||' seconds'),'Cedar',id,ingested_at
                FROM documents"""
            )

    @contextmanager
    def bounded_queries(self, instructions=50000):
        # Count SQLite instructions, which are independent of machine speed.
        # A scan, or a materialization of every match, will exceed this budget.
        connect = self.db.connect

        @contextmanager
        def limited():
            with connect() as c:
                c.set_progress_handler(lambda: 1, instructions)
                yield c

        with patch.object(self.db, "connect", side_effect=limited):
            yield

    def test_small_import_and_common_word_pages_do_not_walk_the_whole_library(self):
        self.bulk()
        target = f"{5000:064x}"
        import_id = self.origin(9, target)
        self.origin(9, target, member="also-here.txt")
        filters = {"platform": "github"}
        with self.bounded_queries():
            for query in ("", "Cedar"):
                page = self.store.records_page(import_id=import_id, query=query, filters=filters)
                self.assertEqual(self.ids(page), [target])
                self.assertFalse(page["has_more"])
                legacy = self.store.records(import_id=import_id, query=query, platform="github")
                self.assertEqual(self.ids(legacy), [target])
                self.assertEqual(legacy["total"], 1)
            self.assertFalse(self.store.records_page(import_id="c" * 64)["records"])
            for scope in (None, filters):
                first = self.store.records_page(query="Cedar", filters=scope, limit=5)
                second = self.store.records_page(
                    query="Cedar", filters=scope, limit=3, cursor=first["next_cursor"]
                )
                self.assertEqual(
                    self.ids(first) + self.ids(second), [f"{i:064x}" for i in range(1, 9)]
                )
                self.assertTrue(second["has_more"])

    def test_memory_discovery_only_walks_selected_import_and_deduplicates_origins(self):
        self.bulk()
        target = f"{5000:064x}"
        import_id = self.origin(9, target)
        self.origin(9, target, member="also-here.txt")
        self.origin(9, f"{4999:064x}")
        with self.db.connect() as c:
            c.execute("INSERT INTO import_identities VALUES ('github','Fixture','now')")
            c.execute("UPDATE import_records SET role='assistant' WHERE id=?", (f"{4999:064x}",))
        with self.bounded_queries():
            for scope in ((None, None), ("github", "Fixture")):
                rows = self.store._proposal_records(*scope, import_id)
                self.assertEqual([row["id"] for row in rows], [target])
            self.assertFalse(list(self.store._proposal_records(None, None, "c" * 64)))

    def test_discovery_keeps_id_order_across_duplicate_origins_at_page_boundary(self):
        self.bulk(502)
        import_id = self.origin(9, f"{500:064x}", member="also-here.txt")
        with self.db.connect() as c:
            c.execute("INSERT INTO import_identities VALUES ('github','Fixture','now')")
            c.execute(
                "INSERT INTO record_origins SELECT ?,id,'main','row' FROM import_records",
                (import_id,),
            )
        rows = self.store._proposal_records(None, None, import_id)
        self.assertEqual([row["id"] for row in rows], [f"{i:064x}" for i in range(1, 503)])

    def test_review_uses_one_lookup_for_multiple_keys_including_off_page_revisions(self):
        self.proposals(125)
        with self.db.connect() as c:
            c.execute("UPDATE memory_proposals SET key='test.'||id")
            c.execute("UPDATE memory_proposals SET status='rejected' WHERE id=?", (f"{1:064x}",))
            c.executemany(
                "INSERT INTO memory_proposal_revisions(proposal_id,key,value,created_at) "
                "VALUES (?,?,?,'now')",
                [
                    (f"{i:064x}", f"test.{key:064x}", value)
                    for i, key, value in (
                        (101, 1, "One"),
                        (102, 1, "Two"),
                        (103, 2, "Different"),
                        (104, 3, "Value 3"),
                    )
                ],
            )
        statements = []
        connect = self.db.connect

        @contextmanager
        def traced():
            with connect() as c:
                c.set_trace_callback(statements.append)
                yield c

        with patch.object(self.db, "connect", side_effect=traced):
            page = self.store.proposals_page(status="all", limit=100)
        reads = [sql for sql in statements if "effective_memory_proposals" in sql]
        self.assertLessEqual(len(reads), 2)
        self.assertEqual(
            [row["id"] for row in page["proposals"] if row["alternatives"]],
            [f"{1:064x}", f"{2:064x}"],
        )

    def test_common_term_falls_back_if_hidden_or_unmatched_rows_exhaust_prefix(self):
        expected = [self.record(1, extra_chunk=True), self.record(2)]
        self.record(3, metadata={"withdrawn": True})
        self.record(4, metadata={"active_branch": False})
        self.record(5, kind="file")
        self.record(6, content="Maple")
        expected.append(self.record(7))
        for filters in ({}, {"platform": "github"}):
            kwargs = dict(query="Cedar", kind="document", filters=filters, limit=2)
            normal = self.store.records_page(**kwargs)
            with patch("jarvis.import_store.SPARSE_PAGE_MATCHES", 1):
                first = self.store.records_page(**kwargs)
                last = self.store.records_page(**kwargs, cursor=first["next_cursor"])
            self.assertEqual(first, normal)
            self.assertEqual(self.ids(first) + self.ids(last), expected)
            self.assertFalse(last["has_more"])

    def test_filtered_latest_search_stops_early_and_keeps_chunk_ties_and_visibility(self):
        self.bulk()
        newest = self.record(6001, occurred_at="2026-09-02T00:00:00Z", extra_chunk=True)
        self.record(6002, occurred_at="2026-09-03", metadata={"withdrawn": True})
        self.record(6003, occurred_at="2026-09-04", metadata={"active_branch": False})
        self.record(6004, occurred_at="2026-09-05", platform="other")
        with self.bounded_queries():
            for filters in (
                {"platform": "github"},
                {"platform": "github", "author": "Fixture", "from_date": "2026-08-01"},
                {"to_date": "2026-09-04"},
            ):
                hits = lexical(self.db, "", filters=filters, limit=3)
                self.assertEqual(
                    [row["record_id"] for row in hits], [newest, newest, f"{5000:064x}"]
                )
                self.assertEqual([row["ordinal"] for row in hits], [1, 0, 0])

    def test_latest_search_falls_back_across_cutoff_ties_and_missing_dates(self):
        self.bulk(600)
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET occurred_at='2026-09-01'")
        newer = self.record(601, occurred_at="2026-09-02")
        undated = self.record(602, occurred_at=None, author="Sparse")
        rare = self.record(603, occurred_at="2026-09-01", author="Sparse")
        hits = lexical(self.db, "", filters={"platform": "github"}, limit=2)
        self.assertEqual([row["record_id"] for row in hits], [newer, rare])
        hits = lexical(self.db, "", filters={"author": "Sparse"}, limit=2)
        self.assertEqual([row["record_id"] for row in hits], [rare, undated])
        self.assertEqual(lexical(self.db, "", filters={"platform": "github"}, owner_only=True), [])

    def test_benchmark_reader_can_reuse_a_caller_owned_transaction(self):
        self.record(1)
        with self.db.connect() as c:
            c.execute("BEGIN")

            @contextmanager
            def already_open():
                yield c

            with patch.object(self.db, "connect", side_effect=already_open):
                for _ in range(2):
                    self.assertEqual(self.store.records()["total"], 1)
                    self.assertEqual(len(self.store.records_page(query="Cedar")["records"]), 1)
                    self.assertEqual(len(lexical(self.db, "", filters={"platform": "github"})), 1)
                    self.assertTrue(c.in_transaction)

    def test_counts_and_author_cache_are_isolated_and_track_external_commits(self):
        wanted = self.record(1)
        self.record(2, author="assistant")
        self.record(3, author="Fixture", kind="message", platform="chatgpt")
        self.origin(9, wanted)
        summary = self.store.summary()
        authors = self.store.authors()
        self.assertEqual(summary["records"], 3)
        self.assertEqual(summary["imports"], 1)
        self.assertEqual([r["is_self"] for r in authors], [1, 0])
        summary["categories"][0].clear()
        authors[0].clear()
        self.assertEqual(self.store.summary()["categories"][0]["records"], 1)
        self.assertEqual(self.store.authors()[0]["is_self"], 1)
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET role='assistant' WHERE platform='chatgpt'")
            c.execute("DELETE FROM import_records WHERE author='assistant'")
        self.assertEqual(self.store.summary()["records"], 2)
        self.assertEqual([r["is_self"] for r in self.store.authors()], [0, 0])

    def test_sender_and_conversation_seek_without_explicit_platform(self):
        self.bulk()
        single = self.record(5010, platform="instagram", thread_id="rare", author="Only here")
        with self.bounded_queries():
            for field, name in (("author", "Only here"), ("thread_id", "rare")):
                scope = {field: name}
                self.assertEqual(self.ids(self.store.records_page(filters=scope)), [single])
                hits = lexical(self.db, "", filters=scope)
                self.assertEqual([item["record_id"] for item in hits], [single])
            for scope in ({"author": "Fixture"}, {"thread_id": "thread"}):
                page = self.store.records_page(filters=scope, limit=3)
                self.assertEqual(self.ids(page), [f"{i:064x}" for i in range(1, 4)])
            for scope in (
                {"platform": "instagram", "from_date": "2025-01-01"},
                {"thread_id": "missing"},
                {"repository": "missing"},
            ):
                hits = lexical(self.db, "", filters=scope)
                self.assertEqual(
                    [item["record_id"] for item in hits], [single] if "platform" in scope else []
                )

    def test_platform_seek_preserves_cross_platform_cursor_and_visibility(self):
        wanted = self.record(1, author="Same", thread_id="Same")
        self.record(
            2, author="Same", thread_id="Same", platform="instagram", metadata={"withdrawn": True}
        )
        self.record(
            3,
            author="Same",
            thread_id="Same",
            platform="chatgpt",
            metadata={"active_branch": False},
        )
        another = self.record(4, author="Same", thread_id="Same", platform="other")
        self.record(5, platform="unrelated")
        for scope in ({"author": "Same"}, {"thread_id": "Same"}):
            first = self.store.records_page(filters=scope, limit=1)
            last = self.store.records_page(filters=scope, cursor=first["next_cursor"])
            self.assertEqual(self.ids(first) + self.ids(last), [wanted, another])
            self.assertEqual(
                [item["record_id"] for item in lexical(self.db, "", filters=scope)],
                [another, wanted],
            )

    def test_platform_seek_falls_back_when_source_set_is_large(self):
        self.bulk(100)
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET platform=printf('source-%03d',rowid)")
            c.execute("UPDATE import_records SET author='Last',thread_id='last' WHERE rowid=100")
        for scope in ({"author": "Last"}, {"thread_id": "last"}):
            self.assertEqual(self.ids(self.store.records_page(filters=scope)), [f"{100:064x}"])
            hits = lexical(self.db, "", filters=scope)
            self.assertEqual([item["record_id"] for item in hits], [f"{100:064x}"])

    def test_dense_keyword_scattered_scope_avoids_unrelated_record_reads(self):
        self.bulk(12000)
        with self.db.connect() as c:
            c.execute(
                """UPDATE import_records SET author='Rare', thread_id='Scattered',
                   metadata='{"repository":"fixture/rare"}', occurred_at='2026-10-01'
                   WHERE document_id=1 OR document_id%800=0"""
            )
        for filters in (
            {"author": "Rare"},
            {"thread_id": "Scattered"},
            {"platform": "github", "author": "Rare"},
            {"repository": "fixture/rare"},
            {"from_date": "2026-10-01", "to_date": "2026-10-01"},
        ):
            with self.subTest(filters=filters):
                # Compare the complete results and BM25 scores with the ordinary
                # ranking query. Only the optimized path should fit this budget.
                with patch("jarvis.knowledge._dense", return_value=False):
                    expected = lexical(self.db, "Cedar", filters=filters, limit=50)
                self.assertEqual(len(expected), 16)
                with self.bounded_queries(150000):
                    self.assertEqual(lexical(self.db, "Cedar", filters=filters, limit=50), expected)

    @patch("jarvis.knowledge.RANK_WINDOW", 2)
    def test_scattered_scope_keeps_owner_inbox_project_and_window_constraints(self):
        options = dict(author="Shared", platform="instagram", kind="message")
        self.bulk(900)
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET author='Shared', platform='instagram', "
                "kind='message' WHERE document_id=1"
            )
            c.execute("INSERT INTO import_identities VALUES ('instagram','Shared','now')")
        active = self.record(901, **options, extra_chunk=True)
        denied = self.record(902, **options)
        withdrawn = self.record(903, **options, metadata={"withdrawn": True})
        inactive = self.record(904, **options, metadata={"active_branch": False})
        outside_project = self.record(905, **options)
        outside_inbox = self.record(906, **options)
        another = self.record(907, author="Shared", kind="message", platform="github")
        old = f"{1:064x}"
        project = "a" * 32
        rows = [old, active, denied, withdrawn, inactive, outside_project, outside_inbox, another]
        for key in rows:
            if key != outside_inbox:
                batch = self.origin(9, key)
        with self.db.connect() as c:
            c.execute("UPDATE import_records SET role='assistant' WHERE id=?", (denied,))
            c.execute("INSERT INTO import_inputs VALUES ('/inbox/a.zip','fixture',?)", (batch,))
            c.execute(
                "INSERT INTO projects VALUES (?, 'Demo','','active',1,'now','now')", (project,)
            )
            c.executemany(
                "INSERT INTO project_records VALUES (?,?,'now')",
                [(project, key) for key in rows if key != outside_project],
            )
        filters = {"author": "Shared", "project_id": project}
        hits = lexical(self.db, "Cedar", filters=filters, inbox="/inbox", owner_only=True)
        self.assertEqual([(r["record_id"], r["ordinal"]) for r in hits], [(active, 0), (active, 1)])
        self.assertTrue(all(r["search_limited"] and r["author_is_self"] for r in hits))
        with patch("jarvis.knowledge._dense", return_value=False):
            self.assertEqual(
                hits, lexical(self.db, "Cedar", filters=filters, inbox="/inbox", owner_only=True)
            )

    def test_small_platform_stays_bounded_inside_a_scattered_date_or_repository(self):
        self.bulk(12000)
        with self.db.connect() as c:
            c.execute(
                """UPDATE import_records SET occurred_at='2026-10-01',
                   metadata='{"repository":"fixture/shared"}'
                   WHERE document_id IN (1,6000,12000) OR document_id%800=0"""
            )
            c.execute(
                "UPDATE import_records SET platform='tiny' WHERE document_id BETWEEN 5990 AND 6010"
            )
        for field in ({"from_date": "2026-10-01"}, {"repository": "fixture/shared"}):
            with self.subTest(field=field), self.bounded_queries():
                hits = lexical(self.db, "Cedar", filters={"platform": "tiny", **field})
                self.assertEqual([hit["record_id"] for hit in hits], [f"{6000:064x}"])
