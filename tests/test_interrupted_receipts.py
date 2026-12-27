import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.inbox_lookup import lookup


class TestCrashRecovery(unittest.TestCase):
    def test_recovery(self):
        for situation in ("early", "unchanged", "moved", "replaced", "symlink"):
            with self.subTest(situation=situation):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    s = Settings(
                        root,
                        root / "workspace",
                        root / "test.sqlite3",
                        "http://unused",
                        "test",
                        "none",
                        4,
                        20,
                        import_watch=False,
                    )
                    s.initialize()
                    s.inbox.mkdir(exist_ok=True)
                    f = s.inbox / "instagram-example.zip"
                    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as out:
                        out.writestr(
                            "your_instagram_activity/messages/inbox/thread/message_1.json",
                            json.dumps(
                                {
                                    "messages": [
                                        {
                                            "sender_name": ("Alice" if n % 2 else "Bob"),
                                            "timestamp_ms": 1700000000000 + n * 1000,
                                            "content": f"Birchmark{n}",
                                        }
                                        for n in range(2500)
                                    ]
                                }
                            ),
                        )
                    pid = os.fork()
                    if pid == 0:
                        try:
                            importer = ImportService(s, Database(s.database))
                            commit = importer._commit

                            def crash(*args):
                                commit(*args)
                                os._exit(73)

                            def early_crash(*args):
                                os._exit(73)

                            if situation == "early":
                                importer._remember_stage = early_crash
                            else:
                                importer._commit = crash
                            importer.import_path(f)
                        except Exception:
                            pass
                        os._exit(1)
                    _, exitstatus = os.waitpid(pid, 0)
                    self.assertEqual(os.waitstatus_to_exitcode(exitstatus), 73)
                    if situation == "moved":
                        moved = root / "moved.zip"
                        f.rename(moved)
                    elif situation == "replaced":
                        f.unlink()
                        f.write_bytes(b"replaced")
                    elif situation == "symlink":
                        moved = root / "moved.zip"
                        f.rename(moved)
                        f.unlink(missing_ok=True)
                        f.symlink_to(moved)
                    db = Database(s.database)
                    service = ImportService(s, db)
                    marker = service.root / ".stage-foreign"
                    marker.mkdir()
                    self.assertEqual(service.recover_interrupted(), 1)
                    self.assertEqual(service.recover_interrupted(), 0)
                    result = service.retry(service.store.batches()[0]["id"])
                    self.assertEqual(result["status"], "complete")
                    self.assertEqual(len(db.lexical_search("Birchmark1100")), 1)
                    if situation in ("early", "unchanged"):
                        self.assertEqual(len(lookup(db, s.inbox, "Birchmark1100")), 1)
                    else:
                        self.assertEqual(len(lookup(db, s.inbox, "Birchmark1100")), 0)
                    stages = list(service.root.glob(".stage-*"))
                    self.assertEqual(len(stages), 1)
                    self.assertEqual(stages[0].name, ".stage-foreign")
