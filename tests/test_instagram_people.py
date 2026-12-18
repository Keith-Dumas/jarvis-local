"""Instagram peer transcripts preserve attribution, scope and local access."""

import http.client
import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import test_release

from jarvis.identity import OwnerIdentityService
from jarvis.import_service import ImportService
from jarvis.instagram_people import RECEIPT, InstagramPeople
from jarvis.instagram_people_web import InstagramExports
from jarvis.web import LocalServer, WebApp


class InstagramFixture(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.imports = ImportService(self.settings, self.db)
        self.people = InstagramPeople(self.imports)
        owner = OwnerIdentityService(self.db)
        owner.replace_aliases(["Robin", "Avery"], owner.snapshot()["review_token"])

    def add_thread(self, thread, authors, *, filename=None):
        source = self.root / ("instagram-" + (filename or thread) + ".json")
        source.write_text(
            json.dumps(
                {
                    "thread_path": thread,
                    "title": "Synthetic thread " + thread,
                    "messages": [
                        {
                            "sender_name": author,
                            "timestamp_ms": 1700000000000 + i * 1000,
                            "content": f"Example text {i} from {author}",
                        }
                        for i, author in enumerate(authors)
                    ],
                }
            )
        )
        self.imports.import_path(source)
        return source

    @staticmethod
    def read_transcripts(folder):
        return [
            [json.loads(line) for line in file.read_text().splitlines()]
            for file in sorted(Path(folder).glob("*.jsonl"))
        ]


class InstagramPeopleTests(InstagramFixture):
    def test_coverage_groups_visible_labels_and_rechecks_owner_decisions(self):
        self.assertEqual(self.people.coverage()["threads"], 0)
        self.add_thread("direct", ["Casey", "Robin", "Casey", "Inactive", "Retired"])
        self.add_thread("other", ["Casey", "Avery"])
        self.add_thread("owner", ["Avery"])
        self.add_thread("missing", ["Casey", "Taylor"])
        self.add_thread("group", ["Casey", "Robin", "Taylor"])
        self.add_thread("multiple", ["Casey", "Robin", "Avery"])
        self.add_thread("invisible", ["Retired"])
        with self.db.connect() as db:
            db.execute(
                "UPDATE import_records SET metadata='{\"withdrawn\":true}' WHERE author='Retired'"
            )
            db.execute(
                "UPDATE import_records SET metadata='{\"active_branch\":false}' WHERE author='Inactive'"
            )
            rows = {row["thread_id"]: row for row in self.people._coverage_rows(db)}
        self.assertEqual(rows["multiple"]["owner_labels"], 2)
        self.assertEqual(rows["group"]["peer_labels"], 2)
        self.assertNotIn("invisible", rows)
        result = self.people.coverage()
        self.assertEqual(
            result,
            {
                "messages": 14,
                "owner_messages": 6,
                "threads": 6,
                "direct": 2,
                "owner_only": 1,
                "owner_missing": 1,
                "ambiguous": 2,
                "unavailable": 0,
                "unavailable_conversations": [],
                "conversations": [
                    {
                        "thread_id": "direct",
                        "peer": "Casey",
                        "messages": 3,
                        "owner_messages": 1,
                        "peer_messages": 2,
                    },
                    {
                        "thread_id": "other",
                        "peer": "Casey",
                        "messages": 2,
                        "owner_messages": 1,
                        "peer_messages": 1,
                    },
                ],
            },
        )
        self.assertFalse(self.people.directory.exists())
        identities = OwnerIdentityService(self.db)
        identities.replace_aliases([], identities.snapshot()["review_token"])
        self.assertEqual(self.people.coverage()["owner_missing"], 6)

    def test_coverage_isolates_unavailable_peers_and_rejects_other_ambiguity(self):
        self.add_thread("old", ["Instagram User", "Robin", "Instagram User"])
        self.add_thread("new", ["Instagram User", "Robin"])
        self.add_thread("mixed", ["Instagram User", "Robin", "Casey"])
        self.add_thread("wrong-role", ["Instagram User", "Avery"])
        self.add_thread("missing", ["Instagram User"])
        self.add_thread("blank", [" ", "Robin"])
        self.add_thread("empty-peer", ["Casey", "Robin", "Anonymous"])
        self.add_thread("placeholder", ["Unknown", "Robin"])
        self.add_thread("conflict", ["Robin", "Robin"])
        with self.db.connect() as db:
            db.execute("UPDATE import_records SET author='' WHERE author='Anonymous'")
            db.execute(
                "UPDATE import_records SET role='system' WHERE thread_id='wrong-role' "
                "AND author='Instagram User'"
            )
            db.execute(
                "UPDATE import_records SET role='assistant' WHERE thread_id='conflict' "
                "AND content='Example text 0 from Robin'"
            )
            rows = {row["thread_id"]: row for row in self.people._coverage_rows(db)}
        self.assertTrue(all(row["uncertain"] for row in rows.values()))
        self.assertEqual(rows["empty-peer"]["messages"], 2)
        result = self.people.coverage()
        self.assertEqual(result["ambiguous"], 8)
        self.assertEqual(result["owner_missing"], 1)
        self.assertEqual(result["unavailable"], 2)
        self.assertEqual(result["conversations"], [])
        unavailable = result["unavailable_conversations"]
        self.assertEqual([item["thread_id"] for item in unavailable], ["old", "new"])
        self.assertEqual([item["peer_messages"] for item in unavailable], [2, 1])
        self.assertTrue(all(item["peer"] == "Instagram User" for item in unavailable))

    def test_coverage_limits_results_and_breaks_ties_by_thread(self):
        self.add_thread("template", ["Robin", "Casey"])
        with self.db.connect() as db:
            db.executemany(
                "INSERT INTO import_records "
                "(id,platform,kind,native_id,thread_id,title,author,role,content,created_at) "
                "SELECT ? || id,platform,kind,native_id,?,title,"
                "CASE WHEN author='Casey' THEN ? ELSE author END,role,content,created_at "
                "FROM import_records WHERE thread_id='template'",
                [
                    (f"{i:03}", f"thread-{i:03}", "Casey" if i < 101 else "Instagram User")
                    for i in range(203)
                ],
            )
        self.add_thread("zz-large", ["Avery", "Casey"] * 2)
        result = self.people.coverage()
        self.assertEqual(result["threads"], 205)
        self.assertEqual(result["direct"], 103)
        self.assertEqual(result["unavailable"], 102)
        self.assertEqual(len(result["conversations"]), 100)
        self.assertEqual(result["conversations"][0]["thread_id"], "zz-large")
        self.assertEqual(result["conversations"][1]["thread_id"], "template")
        self.assertEqual(result["conversations"][-1]["thread_id"], "thread-097")
        self.assertEqual(len(result["unavailable_conversations"]), 100)
        self.assertEqual(result["unavailable_conversations"][-1]["thread_id"], "thread-200")

    def test_snapshot_separates_identical_labels_and_scopes_group_messages(self):
        source = self.add_thread("one", ["Casey", "Robin", "Avery", "Casey"])
        self.add_thread("two", ["Avery", "Casey"])
        self.add_thread("group", ["Robin", "Casey", "Taylor", "Avery", "Taylor"])
        original = source.read_bytes()
        self.imports.import_path(source)
        self.assertEqual(self.people.authors()["authors"], ["Casey", "Taylor"])
        self.assertEqual(self.people.authors("tAY")["authors"], ["Taylor"])
        threads = self.people.threads("Casey")["threads"]
        self.assertEqual([item["thread"] for item in threads], ["group", "one", "two"])
        self.assertEqual([item["group"] for item in threads], [True, False, False])
        self.assertEqual([item["messages"] for item in threads], [3, 4, 2])
        result = self.people.messages("Casey", "group")
        self.assertEqual([m["author"] for m in result["messages"]], ["Robin", "Casey", "Avery"])
        self.assertEqual([m["is_self"] for m in result["messages"]], [True, False, True])
        self.assertEqual(result["summary"]["observed_participants"], 3)
        written = self.people.export()
        self.assertEqual(written["files"], 4)
        self.assertEqual(written["messages"], 13)
        transcripts = self.read_transcripts(written["directory"])
        self.assertEqual(len(transcripts), 4)
        self.assertEqual(source.read_bytes(), original)
        group = next(
            rows
            for rows in transcripts
            if rows[0]["thread"] == "group" and rows[0]["peer"] == "Casey"
        )
        self.assertEqual([row["author"] for row in group[1:]], ["Robin", "Casey", "Avery"])
        self.assertEqual(group[1]["record_id"], result["messages"][0]["record_id"])
        self.assertEqual(
            {row["author"] for row in group[0]["participants"]},
            {"Avery", "Robin", "Casey", "Taylor"},
        )

    def test_export_is_private_fresh_and_contains_complete_text(self):
        peer = "../../Péér"
        self.add_thread("a", [peer, "Robin"])
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET content=? WHERE author=?", ("x" * 801, peer)
            )
        preview = self.people.messages(peer, "a")
        self.assertEqual(len(preview["messages"][0]["content"]), 600)
        written = self.people.export(peer, "a")
        second = self.people.export(peer, "a")
        self.assertNotEqual(written["directory"], second["directory"])
        folder = Path(written["directory"])
        files = list(folder.glob("*.jsonl"))
        self.assertEqual(len(list(folder.iterdir())), 2)
        self.assertEqual(len(files), 1)
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(files[0]).st_mode & 0o777, 0o600)
        self.assertEqual(len(self.read_transcripts(folder)[0][1]["content"]), 801)
        with self.assertRaises(ValueError):
            self.people.export("Not a participant", "a")
        with self.assertRaises(ValueError):
            self.people.export("Robin", "a")

    def test_latest_export_requires_private_complete_marker(self):
        self.assertIsNone(self.people.latest_export())
        self.add_thread("one", ["Casey", "Robin"])
        written = self.people.export()
        root = self.people.directory
        partial = root / ("snapshot-" + "0" * 32)
        partial.mkdir(mode=0o700)
        (partial / ".unfinished.jsonl.partial").write_text("unfinished")
        self.assertEqual(
            InstagramExports(self.imports).snapshot(), {"status": "complete", **written}
        )
        marker = partial / RECEIPT
        marker.write_text('{"version":1,"files":99,"messages":1}')
        marker.chmod(0o600)
        self.assertEqual(self.people.latest_export(), written)
        marker.unlink()
        marker.symlink_to(Path(written["directory"]) / RECEIPT)
        self.assertEqual(self.people.latest_export(), written)
        Path(written["directory"], RECEIPT).unlink()
        self.assertIsNone(self.people.latest_export())

    def test_snapshot_refuses_symlink_and_public_destination(self):
        target = self.root / "other"
        target.mkdir(mode=0o755)
        self.people.directory.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            self.people.export()
        self.assertEqual(list(target.iterdir()), [])
        self.people.directory.unlink()
        self.people.directory.mkdir(mode=0o755)
        os.chmod(self.people.directory, 0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            self.people.export()
        self.assertEqual(list(self.people.directory.iterdir()), [])

    def test_pagination_and_withdrawal(self):
        self.add_thread("a", ["Casey", "Robin"] * 18 + ["Retired"])
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET metadata=? WHERE author=?",
                (json.dumps({"withdrawn": True}), "Retired"),
            )
            connection.execute("UPDATE import_records SET occurred_at=NULL WHERE author='Casey'")
        first = self.people.messages("Casey", "a")
        second = self.people.messages("Casey", "a", first["next"])
        rows = first["messages"] + second["messages"]
        self.assertEqual(len({row["record_id"] for row in rows}), 36)
        self.assertEqual(sum(row["occurred_at"] is None for row in rows), 18)
        self.assertEqual(self.people.authors()["authors"], ["Casey"])
        self.assertEqual(self.people.threads("Retired")["threads"], [])
        self.assertIsNone(second["next"])

    def test_owner_unconfirmed_sender_is_not_reassigned(self):
        self.add_thread("not-my-thread", ["Casey", "Taylor"])
        result = self.people.messages("Casey", "not-my-thread")
        self.assertFalse(result["summary"]["owner_observed"])
        self.assertFalse(result["summary"]["group"])
        self.assertEqual([row["author"] for row in result["messages"]], ["Casey"])

    def test_participant_counts_merge_only_roles_with_the_same_identity(self):
        self.add_thread("mixed-roles", ["Robin", "Robin", "Robin", "Casey", "Casey"])
        with self.db.connect() as connection:
            connection.execute(
                "UPDATE import_records SET role='assistant' WHERE content='Example text 1 from Robin'"
            )
            connection.execute(
                "UPDATE import_records SET role='user' WHERE content='Example text 2 from Robin'"
            )
        result = self.people.messages("Casey", "mixed-roles")
        counts = {
            (row["author"], row["is_self"]): row["messages"]
            for row in result["summary"]["participants"]
        }
        self.assertEqual(counts, {("Robin", False): 1, ("Robin", True): 2, ("Casey", False): 2})
        self.assertEqual(result["summary"]["messages"], 4)
        self.assertEqual(len(result["messages"]), 4)


class InstagramPeopleWebTests(InstagramFixture):
    def setUp(self):
        super().setUp()
        self.agent.settings = replace(self.settings, import_watch=False)
        self.app = WebApp(self.agent, "t" * 40)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, *, authorized=True):
        connection = http.client.HTTPConnection(*self.server.server_address)
        route = "/api/instagram-people/" + path
        headers = {"Authorization": "Bearer " + self.app.token} if authorized else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(
                "POST" if body is not None else "GET",
                route,
                None if body is None else json.dumps(body),
                headers,
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_comparison_read_only_authenticated_route(self):
        self.assertEqual(self.request("matches", authorized=False)[0], 403)
        self.assertEqual(self.request("matches?name=Nope")[0], 400)
        self.assertEqual(self.request("matches?after=1&after=2")[0], 400)
        self.assertEqual(self.request("matches", {})[0], 404)
        with self.app.instagram_exports.compare_lock:
            self.assertEqual(self.request("matches")[0], 409)
        self.assertEqual(self.request("matches")[1]["matches"], [])

    def test_coverage_requires_auth_and_never_returns_message_text(self):
        self.add_thread("one", ["Casey", "Robin"])
        self.assertEqual(self.request("coverage", authorized=False)[0], 403)
        self.assertEqual(self.request("coverage?author=Robin")[0], 400)
        self.assertEqual(self.request("coverage", {})[0], 404)
        with self.app.instagram_exports.coverage_lock:
            self.assertEqual(self.request("coverage")[0], 409)
        status, result = self.request("coverage")
        self.assertEqual(status, 200)
        self.assertEqual(result["direct"], 1)
        self.assertNotIn("Example text", json.dumps(result))
        self.assertNotIn("Synthetic thread", json.dumps(result))
        self.assertNotIn("Robin", json.dumps(result))

    def test_local_auth_and_background_export_progress(self):
        self.add_thread("one", ["Casey", "Robin"])
        self.assertEqual(self.request("authors", authorized=False)[0], 403)
        self.assertEqual(self.request("export", {"all": True}, authorized=False)[0], 403)
        self.assertEqual(self.request("authors?query=case&query=c")[0], 400)
        self.assertEqual(self.request("export", {"all": 1})[0], 400)
        self.assertEqual(self.request("export", {"all": True, "directory": "/tmp"})[0], 400)
        self.assertEqual(self.request("authors?query=case")[1]["authors"], ["Casey"])
        self.assertEqual(self.request("export", {"all": True})[0], 202)
        deadline = time.monotonic() + 3
        result = self.request("export")[1]
        while result["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
            result = self.request("export")[1]
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["files"], 1)
        self.assertEqual(result["messages"], 2)
        self.app.instagram_exports = InstagramExports(self.app.imports)
        self.assertEqual(self.request("export")[1], result)
