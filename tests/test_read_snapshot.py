"""Local read snapshots isolate consumers and expire on any committed write."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from test_instagram_people import InstagramFixture

from jarvis.instagram_people import InstagramPeople
from jarvis.learning_dataset import LearningDataset
from jarvis.learning_review import instagram_sample
from jarvis.qwen4_trial import Reader
from jarvis.read_snapshot import snapshot


class SnapshotTests(unittest.TestCase):
    def test_read_only_isolated_views_and_replaced_database(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second = Path(folder) / "one.sqlite", Path(folder) / "two.sqlite"
            for number, path in enumerate((first, second)):
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"PRAGMA user_version={number}")
            reader = Reader(first)
            with snapshot(reader, "one") as (observer, cache):
                self.assertTrue(observer.in_transaction)
                with self.assertRaises(sqlite3.OperationalError):
                    observer.execute("CREATE TABLE blocked(id INTEGER)")
                cache["count"] = 6
            self.assertFalse(observer.in_transaction)
            with snapshot(reader, "two") as (_, cache):
                self.assertEqual(cache, {})
            with snapshot(reader, "one") as (_, cache):
                self.assertEqual(cache, {"count": 6})
            second.replace(first)
            with snapshot(reader, "one") as (db, cache):
                self.assertEqual(cache, {})
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                observer.execute("SELECT 1")

    def test_exception_never_leaves_a_partial_entry_or_transaction(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.sqlite"
            path.touch()
            reader = Reader(path)
            with self.assertRaises(ValueError):
                with snapshot(reader) as (db, cache):
                    cache["partial"] = 1
                    raise ValueError
            self.assertFalse(db.in_transaction)
            with snapshot(reader) as (_, cache):
                self.assertEqual(cache, {})


class ConcurrentCoverageTests(InstagramFixture):
    def test_index_seek_includes_empty_thread_and_preserves_different_sort_tiebreaks(self):
        for i in range(21):
            self.add_thread(f"chat-{i:02}", ["Taylor", "Robin"])
        with self.db.connect() as db:
            db.execute("UPDATE import_records SET thread_id='' WHERE thread_id='chat-00'")
        with snapshot(self.db) as (db, cache):
            totals, direct, _, selected = self.people._coverage_index(db, cache)
        self.assertEqual((totals["threads"], totals["ambiguous"]), (21, 1))
        self.assertEqual(direct[0]["thread_id"], "chat-01")
        self.assertEqual(selected, tuple(f"chat-{i:02}" for i in range(20, 2, -1)))

    def test_one_scan_across_concurrent_library_learning_and_recreated_services(self):
        self.add_thread("one", ["Taylor", "Robin"])
        gate = Barrier(8)

        def read(number):
            gate.wait(timeout=10)
            if number % 2:
                return InstagramPeople(self.imports).coverage()
            return instagram_sample(LearningDataset(self.db))

        with patch.object(
            InstagramPeople, "_coverage_rows", wraps=InstagramPeople._coverage_rows
        ) as scan:
            with ThreadPoolExecutor(max_workers=8) as pool:
                values = list(pool.map(read, range(8)))
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(len(values[0]["candidates"]), 1)
            self.assertEqual(values[1]["threads"], 1)
            for index in range(2, len(values)):
                self.assertEqual(values[index], values[index % 2])
            values[1]["conversations"][0]["peer"] = "changed"
            values[1]["conversations"].clear()
            self.assertEqual(self.people.coverage(), values[3])
            self.add_thread("two", ["Taylor", "Robin"])
            self.assertEqual(self.people.coverage()["threads"], 2)
            self.assertEqual(scan.call_count, 2)
