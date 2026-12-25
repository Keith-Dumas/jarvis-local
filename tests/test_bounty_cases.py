"""Offline issue notes in a disposable private home, without a JARVIS database."""

import json
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from jarvis import bounty_cases
from jarvis.bounty_cases import Cases


def report(**changes):
    return dict(
        {
            "id": "",
            "revision": "",
            "title": "Heading wraps in large text mode",
            "program": "Demo library",
            "scope": "",
            "contact": "",
            "valid_until": "",
            "status": "draft",
            "observed": "",
            "impact": "",
            "evidence": "",
            "mitigation": "",
        },
        **changes,
    )


class CaseTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "private"
        self.home.mkdir(mode=0o700)
        self.root = self.home / "bounty-reports"
        self.cases = Cases(self.home)
        for target in (
            "socket.getaddrinfo",
            "socket.create_connection",
            "sqlite3.connect",
            "subprocess.Popen",
        ):
            self.enterContext(
                patch(target, side_effect=AssertionError("Unexpected external action."))
            )

    def test_preview_accepts_incomplete_forms_but_applies_the_same_masks_and_limits(self):
        incoming = report(
            title="",
            program="",
            status="submitted",
            contact="editor@example.invalid",
            id="a" * 32,
            revision="b" * 64,
            updated="2026-03-04",
        )
        preview = bounty_cases.clean(incoming, preview=True)
        self.assertNotIn("updated", preview)
        self.assertEqual(preview["contact"], "[redacted]")
        self.assertEqual(incoming["contact"], "editor@example.invalid")
        self.assertEqual(preview["id"], incoming["id"])
        self.assertEqual(preview["revision"], incoming["revision"])
        with self.assertRaises(ValueError):
            bounty_cases.clean(incoming)
        for bad in (
            dict(status="unknown"),
            dict(scope=123),
            dict(evidence="!" * 4001),
            dict(valid_until="2026-02-29"),
            dict(id=""),
            dict(extra=True),
        ):
            with self.assertRaises(ValueError):
                bounty_cases.clean(dict(incoming, **bad), preview=True)
        self.assertFalse(self.root.exists())

    def test_round_trip_independent_of_database_and_summary_has_no_details(self):
        self.assertEqual(self.cases.list(), [])
        initial = report(
            scope="Fictional community program",
            valid_until="2020-02-29",
            observed="A heading moves to a second line.\nThe second line is clipped.",
            impact="Readers miss a word.",
            evidence="Type <example> in the sample form.",
            mitigation="Allow the header to grow.",
            status="ready",
        )
        row = self.cases.save(initial)
        self.assertEqual(initial["id"], "")
        self.assertEqual(row.keys(), set(initial) | {"updated"})
        self.assertRegex(row["id"], "^[0-9a-f]{32}$")
        self.assertRegex(row["revision"], "^[0-9a-f]{64}$")
        self.assertEqual(datetime.fromisoformat(row["updated"]).tzinfo, timezone.utc)
        self.assertEqual(Cases(self.home).get(row["id"]), row)
        self.assertEqual(
            self.cases.list(),
            [
                {
                    key: row[key]
                    for key in ("id", "title", "program", "status", "updated", "revision")
                }
            ],
        )
        self.assertEqual(list(self.home.iterdir()), [self.root])
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        (file,) = self.root.iterdir()
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertEqual(file.name, row["id"] + ".json")
        updated = self.cases.save(dict(row, status="submitted", updated="2099-01-01"))
        self.assertEqual(updated["id"], row["id"])
        self.assertGreater(updated["updated"], row["updated"])
        self.assertNotIn("2099-01-01", updated["updated"])
        self.assertNotEqual(updated["revision"], row["revision"])
        self.assertEqual(self.cases.save(dict(updated, status="resolved"))["status"], "resolved")

    def test_redacted_before_writing_every_free_text_field(self):
        sample = "editor@example.invalid"
        row = self.cases.save(report(**{k: sample for k in bounty_cases._LIMITS}))
        for key in bounty_cases._LIMITS:
            self.assertEqual(row[key], "[redacted]")
        updated = self.cases.save(dict(row, evidence="Draft from " + sample))
        self.assertNotIn(sample, str(updated))
        self.assertNotIn(sample, str(self.cases.list()))
        self.assertNotIn(sample, str(self.cases.get(row["id"])))
        for path in self.root.iterdir():
            self.assertNotIn(sample.encode(), path.read_bytes())
        with patch.object(bounty_cases, "redact", return_value="x" * 141):
            with self.assertRaises(ValueError):
                self.cases.save(dict(updated, title="Change"))
        self.assertEqual(self.cases.get(row["id"]), updated)

    def test_schema_types_and_required_fields(self):
        for key in report():
            bad = report()
            del bad[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.cases.save(bad)
            for value in (True, [], None, 1, {}):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.cases.save(report(**{key: value}))
        for invalid in (
            [],
            None,
            report(unknown="x"),
            report(title=" \n"),
            report(program="\t"),
            report(status="published"),
            report(evidence="\x00"),
            report(title="\ud800"),
            report(id="a" * 32),
            report(revision="b" * 64),
            report(id="A" * 32, revision="b" * 64),
            report(id="a" * 32, revision="c" * 63),
            report(id="a" * 32, revision="b" * 64),
        ):
            with self.assertRaises(ValueError):
                self.cases.save(invalid)
        for value in ("2024-02-30", "20240229", "2024-W02-3", "123", "2024-01-01Z"):
            with self.assertRaises(ValueError):
                self.cases.save(report(valid_until=value))
        for status in ("ready", "submitted"):
            for key in ("scope", "observed", "impact"):
                row = report(scope="s", observed="o", impact="i", status=status)
                row[key] = "  "
                with self.assertRaises(ValueError):
                    self.cases.save(row)
        self.assertEqual(self.cases.list(), [])

    def test_limits_count_characters_and_bound_disk_reads(self):
        sizes = dict(
            title=140,
            program=120,
            scope=2000,
            contact=200,
            observed=4000,
            impact=2000,
            evidence=4000,
            mitigation=2000,
        )
        row = self.cases.save(report(**{k: "💬" * length for k, length in sizes.items()}))
        self.assertEqual(self.cases.get(row["id"]), row)
        for key, length in sizes.items():
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.cases.save(dict(row, **{key: "x" * (length + 1)}))
        self.assertEqual(self.cases.get(row["id"]), row)

    def test_listing_shows_latest_200_and_leaves_older_files_available(self):
        with patch.object(os, "fsync"):
            rows = [self.cases.save(report(title=f"Page {i}")) for i in range(202)]
        latest = self.cases.save(dict(rows[0], title="Rechecked"))
        self.assertEqual(
            [r["id"] for r in self.cases.list()], [latest["id"]] + [r["id"] for r in rows[-1:2:-1]]
        )
        self.assertEqual(self.cases.get(rows[1]["id"]), rows[1])
        self.assertEqual(len(list(self.root.iterdir())), 202)

    def test_concurrent_updates_only_one_writer_and_no_overwrite_on_new_id_collision(self):
        row = self.cases.save(report())
        barrier = threading.Barrier(2)

        def update(title):
            barrier.wait(timeout=3)
            try:
                return Cases(self.home).save(dict(row, title=title))
            except ValueError as exc:
                self.assertIn("changed", str(exc))

        with ThreadPoolExecutor(2) as pool:
            winners = [result for result in pool.map(update, ("First", "Second")) if result]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.cases.get(row["id"]), winners[0])
        with patch.object(bounty_cases.secrets, "token_hex", return_value=row["id"]):
            with self.assertRaises(ValueError):
                self.cases.save(report())
        with self.assertRaises(ValueError):
            self.cases.save(row)
        self.assertEqual(self.cases.get(row["id"]), winners[0])
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_bad_file_types_tamper_and_links_fail_closed(self):
        row = self.cases.save(report())
        path = self.root / (row["id"] + ".json")
        outside = self.base / "outside"
        path.rename(outside)
        original = outside.read_bytes()

        def refused():
            self.assertEqual(self.cases.list(), [])
            with self.assertRaises(ValueError):
                self.cases.get(row["id"])
            with self.assertRaises(ValueError):
                self.cases.save(row)
            self.assertEqual(outside.read_bytes(), original)
            path.unlink()

        path.symlink_to(outside)
        refused()
        path.hardlink_to(outside)
        refused()
        os.mkfifo(path, 0o600)
        refused()
        path.write_bytes(original)
        path.chmod(0o640)
        refused()
        for content in (b"{", b"x" * 70000, json.dumps(dict(row, title="Changed")).encode()):
            path.write_bytes(content)
            path.chmod(0o600)
            refused()
        for key in ("", None, True, "../outside", "a" * 31, "b" * 33, "1" * 32 + "\n"):
            with self.assertRaises(ValueError):
                self.cases.get(key)

    def test_private_directory_and_parent_symlinks(self):
        outside = self.base / "other"
        outside.mkdir(mode=0o700)
        self.root.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.cases.save(report())
        self.root.unlink()
        self.root.mkdir(mode=0o750)
        self.root.chmod(0o750)
        with self.assertRaises(ValueError):
            self.cases.list()
        self.root.chmod(0o700)
        with (
            patch.object(os, "getuid", return_value=os.getuid() + 1),
            self.assertRaises(ValueError),
        ):
            self.cases.save(report())
        alias = self.base / "alias"
        alias.symlink_to(outside)
        with self.assertRaises(ValueError):
            Cases(alias / "home").save(report())
        self.assertFalse(list(outside.iterdir()))

    def test_failure_and_directory_swap_leave_the_previous_record_intact(self):
        row = self.cases.save(report())
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(ValueError):
            self.cases.save(dict(row, title="Interrupted"))
        self.assertEqual(self.cases.get(row["id"]), row)
        displaced = self.base / "moved"

        def move(fd):
            self.root.rename(displaced)
            self.root.mkdir(mode=0o700)

        with patch.object(os, "fsync", side_effect=move), self.assertRaises(ValueError):
            self.cases.save(dict(row, title="Unexpected"))
        self.assertEqual(list(self.root.iterdir()), [])
        (path,) = displaced.iterdir()
        self.assertEqual(json.loads(path.read_text()), row)
