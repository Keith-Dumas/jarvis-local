"""Synthetic cross-export comparisons without loading archives, media or models."""

import json
import zipfile
from unittest.mock import patch

import test_instagram_people
from test_instagram_profiles import DM, PROFILE, profile_data

from jarvis.identity import OwnerIdentityService, exclude_account
from jarvis.instagram_matches import compare


class ComparisonTests(test_instagram_people.InstagramFixture):
    def export(
        self,
        author,
        suffix,
        *,
        handle=None,
        profile=None,
        thread="inbox/test",
        repeat=False,
        shift=0,
        count=4,
        extras=(),
        attached=False,
    ):
        file = self.root / ("instagram-" + suffix + ".zip")
        messages = [
            {
                "sender_name": author,
                "timestamp_ms": 1700000000000 + i * 1000 + shift,
                "content": f"A synthetic private example number {0 if repeat else i}",
                **({"photos": [{"uri": "photos/private.jpg"}]} if attached else {}),
            }
            for i in range(count)
        ]
        with zipfile.ZipFile(file, "w") as archive:
            archive.writestr(
                DM, json.dumps({"thread_path": thread, "messages": messages + list(extras)})
            )
            if handle is not None:
                data = profile_data(profile or author)
                data["profile_user"][0]["string_map_data"]["Username"]["value"] = handle
                archive.writestr(PROFILE, json.dumps(data))
            archive.writestr("other.txt", suffix)
        return self.imports.import_path(file)["id"]

    def test_profile_match_uses_each_archives_own_active_message(self):
        self.export("Robin", "first", handle="case_1")
        self.export("Later", "second", handle="CASE_1", thread="inbox/new")
        self.export(
            "Unrelated",
            "third",
            handle="case_1",
            profile="No such sender",
            thread="inbox/unrelated",
        )
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("accessed original")):
            response = compare(self.db)
        self.assertEqual(response["profiles_checked"], 2)
        (row,) = response["matches"]
        self.assertEqual((row["confirmed"], row["candidate"]), ("Robin", "Later"))
        self.assertEqual(row["matching_profiles"], 2)
        self.assertEqual(row["matching_events"], 0)
        self.assertNotIn("case_1", json.dumps(response).lower())
        self.assertNotIn("private", json.dumps(response))
        self.assertEqual(self.imports.store.record(row["candidate_record"])["author"], "Later")
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET metadata=? WHERE author='Later'", ('{"withdrawn":true}',)
            )
        self.assertFalse(compare(self.db)["matches"])

    def test_exact_repeated_events_require_distinct_current_exports(self):
        self.export("Robin", "first")
        self.export("Renamed", "second")
        self.export("Renamed", "copy")
        owner = OwnerIdentityService(self.db)
        before = owner.snapshot()
        (row,) = compare(self.db)["matches"]
        self.assertEqual(row["matching_events"], 4)
        self.assertEqual(row["matching_profiles"], 0)
        self.assertEqual(owner.snapshot(), before)
        self.assertFalse(self.imports.store.record(row["candidate_record"])["author_is_self"])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM import_identities").fetchone()[0], 0)
            c.execute("UPDATE imports SET status='error' WHERE filename='instagram-first.zip'")
        self.assertFalse(compare(self.db)["matches"])

    def test_ambiguous_excluded_and_already_confirmed_senders_are_skipped(self):
        self.export("Robin", "original", handle="example")
        for n, author in enumerate(("Instagram User", "Deleted Account", "Avery", "Excluded")):
            self.export(author, str(n), handle="example", thread=f"t{n}")
        with self.db.connect() as c:
            exclude_account(c, "instagram", "excluded")
        self.assertFalse(compare(self.db)["matches"])
        self.export("New", "before", handle="example", thread="different")
        self.assertEqual(compare(self.db)["matches"][0]["candidate"], "New")
        self.imports.store.identify("instagram", "New")
        self.assertFalse(compare(self.db)["matches"])

    def test_conflicting_profile_suppresses_even_an_exact_overlap(self):
        self.export("Robin", "first", handle="my_account")
        self.export("Later", "second", handle="other_account")
        self.assertFalse(compare(self.db)["matches"])
        self.export("Later", "third", handle="my_account", thread="different")
        response = compare(self.db)
        self.assertGreater(response["profile_conflicts"], 0)
        self.assertFalse(response["matches"])

    def test_repeated_shortcut_ties_and_media_do_not_count(self):
        self.export("Robin", "original")
        self.export("One", "later", count=2)
        self.export("Other", "same", shift=20)
        self.export("More", "other-thread", thread="new")
        self.export("Photo", "media", attached=True)
        self.export("Robin", "repeats", repeat=True, thread="repeat")
        self.export("Repeated", "repeated", repeat=True, thread="repeat")
        self.assertFalse(compare(self.db)["matches"])
        self.export("One", "conflict")
        self.export("Two", "conflict2")
        self.assertFalse(compare(self.db)["matches"])

    def test_same_source_can_never_corroborate_itself(self):
        extras = [
            {
                "sender_name": "Another",
                "timestamp_ms": 1700000000000 + i * 1000,
                "content": f"A synthetic private example number {i}",
            }
            for i in range(4)
        ]
        self.export("Robin", "first", extras=extras)
        self.export("Robin", "second")
        self.assertFalse(compare(self.db)["matches"])

    def test_samples_on_later_pages_and_validates_cursor(self):
        self.export("Robin", "alone", thread="a")
        self.export("Robin", "earlier", thread="z")
        self.export("New name", "later", thread="z")
        with patch("jarvis.instagram_matches.MAX_THREADS", 1):
            first = compare(self.db)
            self.assertEqual(first["matches"], [])
            self.assertEqual(first["next"], "a")
            second = compare(self.db, after=first["next"])
            self.assertEqual(second["matches"][0]["candidate"], "New name")
            self.assertIsNone(second["next"])
        with self.assertRaises(ValueError):
            compare(self.db, after="bad\x00cursor")

    def test_private_prefix_and_limit(self):
        self.export("Robin", "one", handle="a")
        self.export("Other", "two", handle="a")
        with patch("jarvis.instagram_matches.MAX_PROFILES", 1):
            with self.assertRaisesRegex(ValueError, "Too many"):
                compare(self.db)
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO app_settings VALUES('private_archive_prefixes',?)",
                (json.dumps(["your_instagram_activity/messages/"]),),
            )
        self.assertFalse(compare(self.db)["matches"])

    def test_interior_alias_overlap_in_long_thread_has_no_edge_support(self):
        # The export begins and ends well outside the overlapping period.
        outside = [
            {
                "sender_name": "Other participant",
                "timestamp_ms": 1700000000000 + i * 1000,
                "content": "Non-overlapping note",
            }
            for i in (*range(-150, -70), *range(70, 151))
        ]
        self.export("Robin", "first", extras=outside)
        self.export("Renamed", "second")
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("archive access")):
            (match,) = compare(self.db)["matches"]
        self.assertEqual(match["matching_events"], 4)
        self.assertEqual(match["candidate"], "Renamed")
        self.assertFalse(self.imports.store.record(match["candidate_record"])["author_is_self"])

    def test_mixed_label_exports_do_not_corroborate_themselves_across_events(self):
        def extra(label):
            return [
                {
                    "sender_name": label,
                    "timestamp_ms": 1700001000000 + i * 1000,
                    "content": f"Second synthetic example {i}",
                }
                for i in range(4)
            ]

        self.export("Robin", "first", extras=extra("Other"))
        self.export("Other", "second", extras=extra("Robin"))
        self.assertEqual(compare(self.db)["matches"], [])

    def test_spacing_and_case_alone_are_not_independent_overlap_evidence(self):
        variants = [
            "A synthetic private example",
            "A SYNTHETIC PRIVATE EXAMPLE",
            "A  synthetic private example",
        ]
        for i, label in enumerate(("Robin", "New")):
            messages = [
                {"sender_name": label, "timestamp_ms": 1700000000000 + n * 1000, "content": value}
                for n, value in enumerate(variants)
            ]
            self.export(label, str(i), count=0, extras=messages)
        self.assertEqual(compare(self.db)["matches"], [])
