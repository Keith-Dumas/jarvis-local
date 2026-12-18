"""Profile corroboration never turns an archive into an automatic identity link."""

import json
import os
import zipfile
from unittest.mock import patch

import test_instagram_people

from jarvis.identity import OwnerIdentityService
from jarvis.instagram_profiles import MAX_PROFILE_BYTES, profile_name_match

PROFILE = "personal_information/personal_information/personal_information.json"
DM = "your_instagram_activity/messages/inbox/friend/message_1.json"


def profile_data(name):
    return {
        "profile_user": [
            {
                "string_map_data": {
                    "Name": {"value": name},
                    "Username": {"value": "private-handle"},
                    "Bio": {"value": "private-bio"},
                }
            }
        ]
    }


class ProfileCheckTests(test_instagram_people.InstagramFixture):
    def make_archive(self, *, profile="Robin", filename="instagram.zip", messages=True, extra=None):
        source = self.root / filename
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if messages:
                archive.writestr(
                    DM,
                    json.dumps(
                        {
                            "thread_path": "inbox/friend",
                            "messages": [
                                {
                                    "sender_name": "Casey",
                                    "content": "private prompt",
                                    "timestamp_ms": 1,
                                },
                                {
                                    "sender_name": "Robin",
                                    "content": "private response",
                                    "timestamp_ms": 2,
                                },
                            ],
                        }
                    ),
                )
            if profile is not None:
                archive.writestr(PROFILE, json.dumps(profile_data(profile)))
            if extra is not None:
                archive.writestr(*extra)
        result = self.imports.import_path(source)
        return self.imports.originals / result["id"]

    def test_positive_match_exposes_only_boolean_and_never_changes_identity(self):
        self.make_archive()
        owner = OwnerIdentityService(self.db)
        before = owner.snapshot()
        result = self.people.coverage()
        self.assertIs(result["profile_name_match"], True)
        self.assertEqual(result["owner_messages"], 1)
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("Robin", json.dumps(result))
        self.assertEqual(before, owner.snapshot())
        owner.replace_aliases([], before["review_token"])
        self.assertNotIn("profile_name_match", self.people.coverage())
        with self.db.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM import_identities").fetchone()[0], 0)

    def test_requires_same_archive_and_exact_message_label_even_for_confirmed_alias(self):
        self.make_archive(profile="Avery")
        self.make_archive(messages=False, filename="instagram-another.zip")
        self.assertNotIn("profile_name_match", self.people.coverage())

    def test_ignored_when_profile_is_withdrawn_or_not_indexed(self):
        self.make_archive()
        self.assertTrue(self.people.coverage()["profile_name_match"])
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata='{\"withdrawn\":true}' WHERE platform='documents'"
            )
        self.assertNotIn("profile_name_match", self.people.coverage())
        with self.db.connect() as db:
            db.execute("UPDATE import_records SET metadata='{}' WHERE platform='documents'")
            db.execute("DELETE FROM record_origins WHERE member=?", (PROFILE,))
        self.assertNotIn("profile_name_match", self.people.coverage())

    def test_skips_duplicate_profiles_and_oversize_metadata(self):
        self.make_archive(extra=("personal_information.json", json.dumps(profile_data("Robin"))))
        self.assertNotIn("profile_name_match", self.people.coverage())
        raw = json.dumps(profile_data("Robin")) + " " * MAX_PROFILE_BYTES
        self.make_archive(profile=None, filename="instagram-heavy.zip", extra=(PROFILE, raw))
        self.assertNotIn("profile_name_match", self.people.coverage())

    def test_untrusted_original_cannot_redirect_file_access(self):
        original = self.make_archive()
        self.assertTrue(self.people.coverage()["profile_name_match"])
        alternate = self.root / "alternate"
        original.rename(alternate)
        original.symlink_to(alternate)
        with patch("jarvis.instagram_profiles.checked_zip") as opened:
            self.assertNotIn("profile_name_match", self.people.coverage())
            original.unlink()
            os.link(alternate, original)
            self.assertNotIn("profile_name_match", self.people.coverage())
            original.unlink()
            alternate.rename(original)
            original.chmod(0o644)
            self.assertNotIn("profile_name_match", self.people.coverage())
            original.chmod(0o400)
            with self.db.connect() as db:
                db.execute("UPDATE imports SET blob_path='../outside'")
            self.assertNotIn("profile_name_match", self.people.coverage())
            opened.assert_not_called()

    def test_cached_match_rechecks_missing_restored_and_changed_files_without_db_writes(self):
        original = self.make_archive()
        self.assertTrue(self.people.coverage()["profile_name_match"])
        with patch("jarvis.instagram_profiles.checked_zip") as opened:
            self.assertTrue(self.people.coverage()["profile_name_match"])
            opened.assert_not_called()
        hidden = self.root / "hidden"
        original.rename(hidden)
        self.assertNotIn("profile_name_match", self.people.coverage())
        hidden.rename(original)
        self.assertTrue(self.people.coverage()["profile_name_match"])
        info = original.stat()
        original.chmod(0o600)
        original.write_bytes(b"!" * info.st_size)
        original.chmod(0o400)
        os.utime(original, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertNotIn("profile_name_match", self.people.coverage())

    def test_rechecks_traversal_in_replaced_archive(self):
        original = self.make_archive()
        original.chmod(0o600)
        with zipfile.ZipFile(original, mode="a") as archive:
            archive.writestr("../outside", "unsafe")
        original.chmod(0o400)
        with self.db.connect() as db:
            db.execute("UPDATE imports SET size=?", (original.stat().st_size,))
        self.assertNotIn("profile_name_match", self.people.coverage())
        self.assertFalse((self.root / "outside").exists())

    def test_never_opens_a_profile_archive_without_a_current_confirmed_message(self):
        self.make_archive()
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata='{\"active_branch\":false}' WHERE author='Robin'"
            )
            with patch("jarvis.instagram_profiles.checked_zip") as opened:
                self.assertFalse(
                    profile_name_match(db, self.settings.home, [{"thread_id": "inbox/friend"}])
                )
                opened.assert_not_called()
