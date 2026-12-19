"""Changed export replay and comparison use only synthetic conversations."""

import json
import zipfile
from unittest.mock import patch

import test_release
from test_imports import export_message

from jarvis.import_changes import _compare, compare_imports
from jarvis.import_reuse import ArchiveReuse
from jarvis.import_service import ImportService
from jarvis.import_staging import stage
from jarvis.importers import streaming

META = "messages/inbox/test/message_1.json"
CHAT = "conversations.json"


def chat(thread, text, ident="u", role="user"):
    return dict(export_message(text, role, ident), id=thread, title=thread)


def messages(text="A repeated message"):
    return {
        "title": "Thread",
        "messages": [{"sender_name": "Sender", "content": text, "timestamp_ms": 12345}],
    }


def archive(root, filename, members):
    path = root / filename
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in members.items():
            out.writestr(name, data if isinstance(data, bytes) else json.dumps(data))
    return path


class ImportChanges(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.service = ImportService(self.settings, self.db)

    def load(self, filename, members, status="complete", inbox=True):
        root = self.settings.inbox if inbox else self.root
        result = self.service.import_path(archive(root, filename, members))
        self.assertEqual(result["status"], status, result["report"])
        return result

    def policy(self, *prefixes):
        with self.db.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO app_settings(name,value) VALUES('private_archive_prefixes',?)",
                (json.dumps(prefixes),),
            )

    def test_replay_with_different_archive_and_new_origins(self):
        rows = messages()
        rows["messages"] = [{"sender_name": "Sender", "content": str(i)} for i in range(1001)]
        first = self.load("instagram-1.zip", {CHAT: [chat("chat", "old")], META: rows})
        self.service = ImportService(self.settings, self.db)
        with patch.object(
            streaming, "iter_json_records", wraps=streaming.iter_json_records
        ) as parser:
            second = self.load("instagram-2.zip", {CHAT: [chat("chat", "new")], META: rows})
        self.assertEqual(
            [call.args[1] for call in parser.call_args_list], ["instagram-2.zip/conversations.json"]
        )
        report = second["report"]
        self.assertEqual(report["records"], 1002)
        self.assertEqual(report["new_records"], 1)
        self.assertEqual(report["duplicates"], 1001)
        self.assertEqual(report["reused_members"], 1)
        self.assertEqual(report["reused_records"], 1001)
        self.assertEqual(report["text_bytes"], first["report"]["text_bytes"])
        with self.db.connect() as c:
            for batch in (first, second):
                links = c.execute(
                    "SELECT record_id,locator FROM record_origins WHERE import_id=? AND member=? ORDER BY locator",
                    (batch["id"], META),
                ).fetchall()
                self.assertEqual(len(links), 1001)
                if batch is first:
                    before = links
                else:
                    self.assertEqual(links, before)

    def test_changed_digest_path_parser_context_and_skip_policy_never_hit(self):
        self.load("instagram-a.zip", {META: messages()})
        for name, member, value, inbox in (
            ("instagram-b.zip", META, messages("B repeated message"), True),
            ("instagram-c.zip", META.replace("test", "next"), messages(), True),
            ("other.zip", META, messages(), True),
            ("instagram-d.zip", META, messages(), False),
        ):
            row = self.load(name, {member: value, "extra.txt": name.encode()}, inbox=inbox)
            self.assertFalse(row.get("duplicate"))
            self.assertEqual(row["report"]["reused_members"], 0)
        self.assertEqual(
            self.load("instagram-e.zip", {META: messages(), "other.txt": b"two"})["report"][
                "reused_members"
            ],
            1,
        )
        with patch("jarvis.import_reuse.PARSER_REVISION", 2):
            row = self.load("instagram-f.zip", {META: messages(), "other.txt": b"three"})
        self.assertEqual(row["report"]["reused_members"], 0)
        self.policy("somewhere/")
        row = self.load("instagram-g.zip", {META: messages(), "other.txt": b"four"})
        self.assertEqual(row["report"]["reused_members"], 0)
        self.policy("messages/")
        row = self.load("instagram-h.zip", {META: messages(), "other.txt": b"five"})
        self.assertEqual(row["report"]["ignored_private"], 1)
        self.assertEqual(row["report"]["reused_members"], 0)

    def test_root_meta_title_and_bare_chatgpt(self):
        items = {"root.json": {"messages": messages()["messages"]}, CHAT: [chat("one", "same")]}
        self.load("instagram-first.zip", items)
        with patch.object(
            streaming, "iter_json_records", wraps=streaming.iter_json_records
        ) as parser:
            result = self.load("instagram-last.zip", dict(items, **{"other.txt": b"abc"}))
        self.assertEqual(result["report"]["reused_members"], 1)
        self.assertEqual(
            [call.args[1] for call in parser.call_args_list], ["instagram-last.zip/root.json"]
        )

    def test_tighter_parser_and_partial_revisions_do_not_skip_guards(self):
        items = {CHAT: [chat("one", "hello")]}
        self.load("first.zip", items)
        with patch.object(streaming, "MAX_DEPTH", 1):
            row = self.load("limit.zip", {**items, "more.txt": b"visible"}, "partial")
        self.assertIn("nesting", row["report"]["errors"][0]["error"])
        self.assertEqual(row["report"]["reused_members"], 0)
        self.assertEqual(row["report"]["records"], 1)

    def test_unknown_json_is_reparsed_and_images_remain_excluded(self):
        items = {"array.json": [{"code": "document"}], "image.jpg": b"placeholder"}
        self.load("first.zip", items)
        row = self.load("next.zip", {**items, "more.txt": b"visible"})
        self.assertEqual(row["report"]["ignored_images"], 1)
        self.assertEqual(row["report"]["reused_members"], 0)

    def test_stale_receipt_reparses_from_start(self):
        items = {CHAT: [chat("one", "hello"), chat("two", "there")]}
        first = self.load("first.zip", items)
        with self.db.connect() as c:
            c.execute("UPDATE record_origins SET locator='stale' WHERE import_id=?", (first["id"],))
        with patch.object(
            streaming, "iter_json_records", wraps=streaming.iter_json_records
        ) as parser:
            result = self.load("second.zip", {**items, "more.txt": b"extra"})
        self.assertEqual(parser.call_count, 1)
        self.assertEqual(result["report"]["reused_members"], 0)
        self.assertEqual(result["report"]["records"], 3)
        with self.db.connect() as c:
            self.assertFalse(
                c.execute(
                    "SELECT 1 FROM record_origins WHERE import_id=? AND locator='stale'",
                    (result["id"],),
                ).fetchone()
            )

    def test_stale_large_row_rechecks_real_member_before_applying_caps(self):
        items = {CHAT: [chat("one", "old")]}
        self.load("first.zip", items)
        with self.db.connect() as c:
            c.execute(
                "UPDATE import_records SET content='larger than original' WHERE platform='chatgpt'"
            )
        with patch("jarvis.import_staging.MAX_IMPORT_TEXT", 3):
            row = self.load("next.zip", {**items, "photo.jpg": b"placeholder"})
        self.assertEqual(row["report"]["reused_members"], 0)
        self.assertEqual(row["report"]["records"], 1)
        self.assertEqual(row["report"]["text_bytes"], 3)

    def test_stale_non_text_locator_reparses_instead_of_losing_a_member(self):
        items = {CHAT: [chat("one", "original"), chat("two", "more")]}
        first = self.load("first.zip", items)
        with self.db.connect() as c:
            c.execute(
                "UPDATE record_origins SET locator=CAST(locator AS BLOB) WHERE import_id=? AND locator LIKE 'conversation[1]%'",
                (first["id"],),
            )
        result = self.load("next.zip", {**items, "other.txt": b"extra"})
        self.assertEqual(result["report"]["reused_members"], 0)
        self.assertEqual(result["report"]["records"], 3)
        self.assertEqual(result["report"]["duplicates"], 2)

    def test_cancelled_receipt_read_does_not_start_a_fresh_parse(self):
        items = {CHAT: [chat("sample", "message")]}
        self.load("first.zip", items)
        next_zip = archive(self.root, "next.zip", {**items, "extra.txt": b"extra"})
        with self.db.connect() as c:
            cache = ArchiveReuse(c, next_zip.name, True, ())
            c.set_progress_handler(lambda: 1, 1)
            with (
                patch.object(streaming, "iter_json_records") as parser,
                self.assertRaises(InterruptedError),
            ):
                stage(
                    next_zip,
                    next_zip.name,
                    self.root,
                    lambda _: None,
                    skip_images=True,
                    reuse=cache,
                )
            parser.assert_not_called()

    def test_empty_export_has_a_cancellation_checkpoint(self):
        empty = archive(self.root, "empty.zip", {CHAT: []})

        def stop(_):
            raise InterruptedError("cancelled")

        with self.assertRaises(InterruptedError):
            stage(empty, empty.name, self.root, stop)

    def test_stage_never_follows_an_existing_spool_link(self):
        source = archive(self.root, "export.zip", {CHAT: [chat("example", "message")]})
        directory = self.root / "stage"
        directory.mkdir()
        original = self.root / "sentinel.txt"
        original.write_text("untouched")
        (directory / "records.jsonl").symlink_to(original)
        with self.assertRaises(FileExistsError):
            stage(source, source.name, directory, lambda _: None)
        self.assertEqual(original.read_text(), "untouched")

    def test_excluded_origin_filters_duplicates_even_outside_the_compared_pair(self):
        duplicate = [chat("excluded title", "same")]
        self.load("first.zip", {"hidden/" + CHAT: duplicate})
        self.policy("hidden/")
        items = {CHAT: duplicate, "hidden-other/" + CHAT: [chat("public", "visible")]}
        second = self.load("second.zip", items)
        third = self.load("third.zip", {**items, "extra.txt": b"extra"})
        self.assertEqual(third["report"]["reused_members"], 1)
        result = compare_imports(self.db, third["id"], second["id"])
        self.assertEqual(result["messages"]["repeated"], 1)
        self.assertEqual([row["title"] for row in result["threads"]], ["public"])

    def test_comparison_avoids_an_extra_query_for_each_chat_message(self):
        messages = [chat("thread", str(i), ident=str(i)) for i in range(50)]
        first = self.load("first.zip", {CHAT: messages})
        second = self.load("second.zip", {CHAT: messages, "extra.txt": b"extra"})
        with self.db.connect() as c:
            statements = []
            c.set_trace_callback(statements.append)
            result = _compare(c, second["id"], first["id"])
        self.assertEqual(result["messages"]["repeated"], 50)
        self.assertLess(len(statements), 10)

    def test_changed_text_checks_stay_batched_across_conversations(self):
        def chats(prefix):
            return [
                chat("first" if i < 180 else "second", prefix + str(i), ident=str(i))
                for i in range(270)
            ]

        first = self.load("first.zip", {CHAT: chats("before")})
        second = self.load("second.zip", {CHAT: chats("after")})
        with self.db.connect() as c:
            statements = []
            c.set_trace_callback(statements.append)
            result = _compare(c, second["id"], first["id"])
        self.assertEqual(result["messages"]["possible_edits"], 270)
        self.assertEqual([t["possible_edits"] for t in result["threads"]], [180, 90])
        self.assertLess(len(statements), 10)

    def test_incomplete_import_and_safety_checks(self):
        items = {CHAT: [chat("one", "hello")]}
        self.load("partial.zip", {**items, "bad.json": b"["}, "partial")
        full = self.load("complete.zip", items)
        self.assertEqual(full["report"]["reused_members"], 0)
        invalid = self.load("unsafe.zip", {**items, "../outside.txt": b"text"}, "error")
        self.assertEqual(invalid["report"]["records"], 0)
        for limit in ["MAX_IMPORT_TEXT", "MAX_IMPORT_RECORDS"]:
            with patch("jarvis.import_staging." + limit, 0):
                invalid = self.load("limit.zip", {**items, limit + ".txt": b"1"}, "error")
                self.assertIn("normalized text", invalid["report"]["error"])

    def test_comparison_uses_distinct_versions_and_active_messages(self):
        old = [chat("repeated", "same"), chat("revised", "before"), chat("missing", "absent")]
        new = [chat("repeated", "same"), chat("revised", "after"), chat("added", "new")]
        hidden = chat("inactive", "invisible")
        hidden["mapping"].update(chat("inactive", "visible", "current")["mapping"])
        hidden["current_node"] = "current"
        first = self.load(
            "instagram-first.zip", {CHAT: old, META: messages(), "duplicate.json": [old[0]]}
        )
        second = self.load(
            "instagram-next.zip",
            {
                CHAT: new + [hidden],
                META: messages("Another message"),
                "dup.json": [new[0]],
                "bad.json": b"[",
            },
            "partial",
        )
        data = compare_imports(self.db, second["id"], first["id"])
        self.assertEqual(
            data["messages"], dict(new=4, repeated=1, previous_only=3, possible_edits=1)
        )
        self.assertEqual(
            data["conversations"], dict(new=2, changed=2, unchanged=1, previous_only=1)
        )
        self.assertTrue(data["partial"])
        self.assertNotIn("Another message", json.dumps(data))
        self.assertEqual({r["title"] for r in data["threads"] if r["possible_edits"]}, {"revised"})
        self.policy("messages/")
        without_meta = compare_imports(self.db, second["id"], first["id"])
        self.assertEqual(without_meta["messages"]["new"], 3)
        self.assertNotIn("instagram", json.dumps(without_meta))

    def test_ambiguous_speaker_and_metadata_changes_are_not_edits(self):
        known = chat("metadata", "same text")
        altered = chat("metadata", "same text")
        altered["mapping"]["u"]["message"]["create_time"] = 200
        first = self.load(
            "first.zip", {CHAT: [known, chat("role", "before"), chat("ambiguous", "one")]}
        )
        second = self.load(
            "second.zip",
            {
                CHAT: [
                    altered,
                    chat("role", "after", role="assistant"),
                    chat("ambiguous", "two"),
                    chat("ambiguous", "three"),
                ]
            },
        )
        data = compare_imports(self.db, second["id"], first["id"])
        self.assertEqual(data["messages"]["possible_edits"], 0)
        with (
            patch("jarvis.import_changes._MAX_EDIT_KEYS", 1),
            patch("jarvis.import_changes._MAX_RESULTS", 2),
        ):
            data = compare_imports(self.db, second["id"], first["id"])
        self.assertTrue(data["edits_limited"])
        self.assertEqual(data["omitted"], 1)
        self.assertEqual(len(data["threads"]), 2)


class ImportChangesWeb(test_release.WebTests):
    def test_comparison_route(self):
        service = self.app.imports
        previous = service.import_path(
            archive(self.root, "first.zip", {CHAT: [chat("demo", "old")]})
        )["id"]
        current = service.import_path(
            archive(self.root, "second.zip", {CHAT: [chat("demo", "new")]})
        )["id"]
        route = f"/api/import-changes?current={current}&previous={previous}"
        self.assertEqual(self.request(route, headers={"Authorization": ""})[0], 403)
        self.assertEqual(self.request(route + "&current=" + previous)[0], 400)
        self.assertEqual(self.request(route.replace(current, previous))[0], 400)
        self.assertEqual(self.request(route.replace(current, "bad"))[0], 400)
        status, body, _ = self.request(route)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["messages"]["possible_edits"], 1)
