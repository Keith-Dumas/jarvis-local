import json
from unittest.mock import patch

import test_release

from jarvis.import_service import ImportService


class ScaleTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)

    def test_partial_commit_retry_and_persistent_input_receipt(self):
        path = self.root / "many.json"
        path.write_text(json.dumps([{"id": i, "text": f"record {i}"} for i in range(2200)]))
        commit = self.service._commit
        calls = 0

        def interrupted(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("Simulated interruption between batches")
            return commit(*args)

        with patch.object(self.service, "_commit", side_effect=interrupted):
            result = self.service.import_path(path)
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.service.store.summary()["records"], 1000)
        result = self.service.retry(result["id"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["new_records"], 1200)
        self.assertEqual(result["report"]["duplicates"], 1000)
        restarted = ImportService(self.settings, self.db)
        with patch.object(
            restarted, "preserve", side_effect=AssertionError("Unchanged archive was copied again")
        ):
            self.assertTrue(restarted.import_path(path)["duplicate"])

    def test_malformed_member_does_not_publish_its_partial_records(self):
        path = self.root / "bad.json"
        path.write_text('[{"text":"Good first row"}, {"text":')
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(self.service.store.summary()["records"], 0)

    def test_failed_commit_rolls_back_records_search_and_origins_before_retry(self):
        path = self.root / "rollback.json"
        path.write_text(json.dumps([{"text": "Cedar first"}, {"text": "Cedar second"}]))
        with self.db.connect() as connection:
            connection.execute(
                "CREATE TRIGGER reject_second BEFORE INSERT ON import_records "
                "WHEN (SELECT count(*) FROM import_records) = 1 "
                "BEGIN SELECT RAISE(ABORT, 'fixture commit failure'); END"
            )
        result = self.service.import_path(path)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["report"]["new_records"], 0)
        self.assertEqual((self.service.originals / result["id"]).read_bytes(), path.read_bytes())
        with self.db.connect() as connection:
            for table in (
                "import_records",
                "documents",
                "chunks",
                "record_origins",
                "import_events",
            ):
                self.assertEqual(
                    connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0
                )
            connection.execute("DROP TRIGGER reject_second")
        self.assertEqual(self.db.lexical_search("Cedar"), [])
        self.assertEqual(list(self.service.organized.rglob("*.md")), [])
        self.assertEqual(list(self.service.root.glob(".stage-*")), [])

        result = ImportService(self.settings, self.db).retry(result["id"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["new_records"], 2)
        self.assertEqual(result["report"]["duplicates"], 0)
        self.assertEqual(len(self.db.lexical_search("Cedar")), 2)

    def test_cancel_between_batches_keeps_original_and_resumes_after_restart(self):
        path = self.root / "cancel.json"
        path.write_text(json.dumps([{"text": f"Cedar record {i}"} for i in range(1001)]))
        commit = self.service._commit

        def cancel_after_commit(*args):
            result = commit(*args)
            self.service.cancel.set()
            return result

        with patch.object(self.service, "_commit", side_effect=cancel_after_commit):
            result = self.service.import_path(path)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["report"]["phase"], "interrupted")
        self.assertEqual(result["report"]["new_records"], 1000)
        self.assertEqual(self.service.store.summary()["records"], 1000)
        self.assertEqual((self.service.originals / result["id"]).read_bytes(), path.read_bytes())
        self.assertEqual(self.service.progress, {})
        self.assertEqual(list(self.service.root.glob(".stage-*")), [])

        result = ImportService(self.settings, self.db).retry(result["id"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["report"]["new_records"], 1)
        self.assertEqual(result["report"]["duplicates"], 1000)
        self.assertEqual(self.service.store.summary()["records"], 1001)

    def test_quoted_code_does_not_propose_another_person_as_user(self):
        path = self.root / "chat.json"
        text = "An example:\n```text\nMy name is Someone Else.\n```\nMy name is Robin."
        path.write_text(
            json.dumps(
                [
                    {
                        "id": "chat",
                        "mapping": {
                            "one": {
                                "message": {
                                    "id": "one",
                                    "author": {"role": "user"},
                                    "content": {"parts": [text]},
                                }
                            }
                        },
                    }
                ]
            )
        )
        self.service.import_path(path)
        self.assertEqual([p["value"] for p in self.service.store.proposals()], ["Robin"])
