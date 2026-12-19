"""Synthetic regressions for bounded reads and disposable import views."""

import struct
from contextlib import contextmanager
from unittest.mock import patch

from test_library_paging import LibraryFixture

from jarvis import semantic
from jarvis.import_service import ImportService
from jarvis.importers.formats import Record
from jarvis.knowledge import conversation_attribution, neighbors


class QueryCostTests(LibraryFixture):
    @contextmanager
    def budget(self, instructions):
        # Fail a linear scan without relying on CPU speed or storage latency.
        connect = self.db.connect

        @contextmanager
        def checked():
            with connect() as c:
                c.set_progress_handler(lambda: 1, instructions)
                yield c

        with patch.object(self.db, "connect", side_effect=checked):
            yield

    def test_large_history_seeks_turns_from_the_page_and_keeps_ties(self):
        chat = self.db.create_conversation("Synthetic")
        with self.db.connect() as c:
            c.execute(
                "WITH RECURSIVE ids(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM ids WHERE n<12000)"
                " INSERT INTO turns(id,conversation_id,status,created_at)"
                " SELECT printf('%032x',n),?,'complete','same' FROM ids",
                (chat,),
            )
            c.execute(
                "INSERT INTO messages(conversation_id,role,content,created_at,turn_id)"
                " SELECT ?, 'user','hello','now',id FROM turns ORDER BY rowid",
                (chat,),
            )
        with self.budget(30000):
            page = self.db.transcript_page(chat, limit=80, before=400)
            delta = self.db.transcript_page(chat, limit=80, after=11997)
        for data, expected in [(page, range(320, 400)), (delta, range(11998, 12001))]:
            self.assertEqual([item["id"] for item in data["messages"]], list(expected))
            self.assertEqual([t["id"] for t in data["turns"]], [f"{i:032x}" for i in expected])

    def test_common_keyword_preserves_sender_import_and_cursor_without_global_sort(self):
        source = "a" * 64
        with self.db.connect() as c:
            c.executescript("""
                WITH RECURSIVE ids(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM ids WHERE n<12000)
                INSERT INTO documents(id,path,sha256,mime_type,ingested_at)
                SELECT n,'import://test/'||n,printf('%064x',n),'text/plain','2026-01-01' FROM ids;
                INSERT INTO chunks(document_id,ordinal,start_line,end_line,text)
                SELECT id,0,1,1,'Cedar' FROM documents;
                INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,
                                            occurred_at,content,document_id,created_at)
                SELECT sha256,'sample','message',id,'thread','Test',id%2,'user',
                       '2026-01-01','Cedar',id,ingested_at FROM documents;
                UPDATE import_records SET metadata='{"withdrawn":true}' WHERE document_id=2;
                UPDATE import_records SET thread_id='medium' WHERE document_id<=2500;
                UPDATE import_records SET thread_id='rare' WHERE document_id=12000;
            """)
            c.execute(
                "INSERT INTO imports VALUES (?,'test.zip','fixture',1,'complete','{}','now','now')",
                (source,),
            )
            c.execute(
                "INSERT INTO record_origins SELECT ?, id, 'row','one' FROM import_records WHERE author='0'",
                (source,),
            )
        with self.budget(100000):
            for scope in ({"filters": {"author": "0"}}, {"import_id": source}):
                first = self.store.records_page(query="Cedar", limit=5, **scope)
                last = self.store.records_page(
                    query="Cedar", limit=4, cursor=first["next_cursor"], **scope
                )
                self.assertEqual(
                    self.ids(first) + self.ids(last), [f"{n:064x}" for n in range(4, 22, 2)]
                )
            # A medium conversation fits the ordinary sort threshold but
            # must not trigger a separate FTS probe for all 2,500 rows.
            medium = self.store.records_page(
                query="Cedar", filters={"thread_id": "medium"}, limit=5
            )
            self.assertEqual(self.ids(medium), [f"{n:064x}" for n in (1, 3, 4, 5, 6)])
            self.assertTrue(medium["has_more"])
            hit = self.store.records_page(query="Cedar", filters={"thread_id": "rare"})
            self.assertEqual(self.ids(hit), [f"{12000:064x}"])

    def test_project_context_matches_direct_membership_and_skips_unrelated_exports(self):
        project = "c" * 32
        rows = [
            self.record(
                n,
                kind="message",
                author=str(n),
                metadata={"repository": "sample"} if n == 4 else {},
            )
            for n in range(1, 9)
        ]
        batch = self.origin(33, rows[1])
        with self.db.connect() as c:
            c.execute("INSERT INTO projects VALUES (?,'P','','active',1,'now','now')", (project,))
            c.executemany(
                "INSERT INTO project_records VALUES (?,?,'now')",
                [(project, rows[2]), (project, rows[6])],
            )
            c.executemany(
                "INSERT INTO project_items VALUES (?,?,'note','item',?,?,'Cedar',1,'now','now')",
                [("archived", project, "archived", rows[5]), ("saved", project, "open", rows[4])],
            )
            c.executemany(
                "INSERT INTO project_links VALUES (?,?,?,?,?,'link','now')",
                [
                    ("import", project, "import", "", batch),
                    ("repo", project, "repository", "github", "sample"),
                    ("thread", project, "thread", "github", "elsewhere"),
                ],
            )
            c.execute(
                """WITH RECURSIVE ids(n) AS (VALUES(100) UNION ALL SELECT n+1 FROM ids WHERE n<5100)
                INSERT INTO import_records(id,platform,kind,native_id,thread_id,title,author,role,
                                            occurred_at,content,created_at)
                SELECT printf('%064x',n),'github','message',n,'elsewhere','Test','Other','user',
                        '2026-01-01','Cedar','now' FROM ids"""
            )
        with self.budget(30000):
            roster = conversation_attribution(self.db, "github", "thread-one", project)
            window = neighbors(self.db, rows[3], project_id=project)
        self.assertEqual([person["author"] for person in roster["observed_senders"]], list("23457"))
        self.assertEqual([row["id"] for row in window], [rows[i] for i in (1, 2, 4, 6)])

    def test_bad_dimensions_and_legacy_vectors_do_not_hide_valid_matches(self):
        for i in range(1, 5):
            self.record(i)
        with self.db.connect() as c:
            c.executemany(
                "INSERT INTO semantic_vectors VALUES (?, 'model', ?, ?)",
                [
                    (1, 2, struct.pack("<2f", 1, 0)),
                    (2, 1, struct.pack("<2f", 1, 0)),
                    (3, 2, b"bad"),
                ],
            )
            c.execute("UPDATE chunks SET embedding_model='model',embedding='[1,0]' WHERE id=4")
        with patch.object(self.provider, "embed", return_value=[[1.0, 0.0]]):
            hits = semantic.search(self.db, self.provider, "model", "topic", 5)
        self.assertEqual([item["id"] for item in hits], [4, 1])
        self.assertTrue(all(item["semantic_score"] == 1.0 for item in hits))

    def test_views_reject_linked_folders_and_keep_local_edits(self):
        service = ImportService(self.settings, self.db)
        first = Record(
            "test", "message", "id", "thread", "title", "user", "user", None, "Cedar", "locator"
        )
        folder = service.organized / "test"
        external = self.root / "external"
        external.mkdir()
        folder.symlink_to(external, target_is_directory=True)
        plans = {("test", "message"): {first.id: first}}
        self.assertTrue(service._write_views(plans))
        self.assertFalse(list(external.iterdir()))
        folder.unlink()
        self.assertFalse(service._write_views(plans))
        target = folder / "message" / (first.id + ".md")
        self.assertIn(first.id, target.read_text())
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        target.write_text("Keep local edits")
        self.assertFalse(service._write_views(plans))
        self.assertEqual(target.read_text(), "Keep local edits")
