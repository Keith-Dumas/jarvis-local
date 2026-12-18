"""Bounded chat browsing uses disposable libraries, not the user's conversations."""

import gzip
import http.client
import json
import threading
from unittest.mock import patch
from urllib.parse import quote

import test_release

from jarvis.projects import ProjectService
from jarvis.web import LocalServer, WebApp, transcript_bytes


def populate_history(db, conversation, count=10000):
    """Populate realistic two-message turns in one transaction, including a cancelled turn."""
    turns, messages = [], []
    timestamp = "2020-01-01T00:00:00.000000+00:00"
    for ordinal in range((count + 1) // 2):
        turn = f"synthetic-{conversation}-{ordinal}"
        status = "cancelled" if ordinal == count // 2 - 1 else "complete"
        source = {
            "source_id": f"K{ordinal:016x}",
            "title": f"Evidence {ordinal}",
            "path": "synthetic.txt",
            "start_line": 1,
            "end_line": 1,
            "text": f"Saved quote {ordinal} <img src=x>",
        }
        turns.append((turn, conversation, status, "{}", json.dumps([source]), timestamp, timestamp))
        for role in ("user", "assistant"):
            if len(messages) >= count:
                break
            messages.append(
                (
                    conversation,
                    role,
                    f"{role} message {len(messages)}",
                    timestamp,
                    json.dumps({"partial": status != "complete"}),
                    turn,
                )
            )
    with db.connect() as connection:
        connection.executemany(
            "INSERT INTO turns(id,conversation_id,status,route,sources,created_at,finished_at) "
            "VALUES (?,?,?,?,?,?,?)",
            turns,
        )
        connection.executemany(
            "INSERT INTO messages(conversation_id,role,content,created_at,metadata,turn_id) "
            "VALUES (?,?,?,?,?,?)",
            messages,
        )


class ConversationPagingTests(test_release.Fixture):
    def test_creation_cursor_survives_renames_new_chats_and_more_than_500_chats(self):
        with self.db.connect() as connection:
            connection.executemany(
                "INSERT INTO conversations(title,created_at,updated_at) VALUES (?,?,?)",
                [(f"Chat {index}", "then", "then") for index in range(550)],
            )
        first = self.db.conversation_page(limit=37)
        self.assertTrue(first["has_more"])
        visited = [item["id"] for item in first["items"]]
        self.db.rename_conversation(1, "Recently renamed old chat")
        new = self.db.create_conversation("New chat after first page")
        page = first
        while page["has_more"]:
            page = self.db.conversation_page(limit=37, before=page["next_before"])
            visited.extend(item["id"] for item in page["items"])
        self.assertEqual(visited, list(range(550, 0, -1)))
        self.assertNotIn(new, visited)
        self.assertEqual(len(self.db.conversations()), 500)  # Legacy compatibility.

    def test_search_matches_titles_and_user_words_without_assistant_tool_or_system_leaks(self):
        title = self.db.create_conversation("Cedar title")
        user = self.db.create_conversation("Other title")
        self.db.add_message(user, "user", "Cedar requested by user")
        for role in ("assistant", "tool", "system"):
            chat = self.db.create_conversation("Unrelated")
            self.db.add_message(chat, role, "Cedar generated or tool text")
        before = self.db.transcript(user)
        result = self.db.conversation_page(query=" Cedar ")
        self.assertEqual([item["id"] for item in result["items"]], [user, title])
        self.assertEqual(self.db.transcript(user), before)
        self.assertEqual(result["search"], "Cedar")

    def test_search_metacharacters_are_literal_and_search_paging_keeps_scope(self):
        expected = []
        for index in range(20):
            chat = self.db.create_conversation(f"Chat {index}")
            if index % 2 == 0:
                self.db.add_message(chat, "user", r"Need 100% of file_name\path")
                expected.append(chat)
        for query in ("100%", "file_name", r"\path"):
            visited, before = [], None
            while True:
                page = self.db.conversation_page(limit=3, before=before, query=query)
                visited.extend(item["id"] for item in page["items"])
                if not page["has_more"]:
                    break
                before = page["next_before"]
            self.assertEqual(visited, list(reversed(expected)))
        self.assertEqual(self.db.conversation_page(query="not present")["items"], [])

    def test_invalid_page_inputs_are_rejected(self):
        for arguments in (
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"before": -1},
            {"before": True},
            {"before": 2**63},
            {"query": "x" * 201},
            {"query": None},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.db.conversation_page(**arguments)


class TranscriptPagingTests(test_release.Fixture):
    def test_concurrent_write_keeps_header_messages_and_project_in_one_snapshot(self):
        projects = ProjectService(self.db)
        read_header = self.db._conversation
        for read in (self.db.transcript, self.db.transcript_page):
            with self.subTest(reader=read.__name__):
                project_id = projects.create(read.__name__)
                chat = projects.new_conversation(project_id, "Original title")
                before = read(chat, include_project=True)

                def write_after_header(connection, conversation_id):
                    header = read_header(connection, conversation_id)
                    with self.db.connect() as writer:
                        writer.execute("UPDATE conversations SET title='New' WHERE id=?", (chat,))
                        writer.execute("UPDATE projects SET name='New' WHERE id=?", (project_id,))
                        writer.execute(
                            "INSERT INTO messages(conversation_id,role,content,created_at) "
                            "VALUES (?,'user','New message','now')",
                            (chat,),
                        )
                    return header

                with patch.object(self.db, "_conversation", side_effect=write_after_header):
                    self.assertEqual(read(chat, include_project=True), before)
                after = read(chat, include_project=True)
                self.assertEqual(after["title"], "New")
                self.assertEqual(after["project"]["name"], "New")
                self.assertEqual(after["messages"][0]["content"], "New message")

    def test_10000_messages_all_pages_exactly_match_complete_export(self):
        chat = self.db.create_conversation("Large synthetic chat")
        populate_history(self.db, chat)
        other = self.db.create_conversation("Another chat")
        self.db.add_message(other, "user", "Not in the large chat")
        full = self.db.transcript(chat)
        visited, sources, before, page_count = [], {}, None, 0
        while True:
            page = self.db.transcript_page(chat, limit=79, before=before)
            page_count += 1
            self.assertLessEqual(len(page["messages"]), 79)
            self.assertEqual(page["messages"], sorted(page["messages"], key=lambda m: m["id"]))
            turns = {turn["id"]: turn for turn in page["turns"]}
            for message in page["messages"]:
                self.assertEqual(message["conversation_id"], chat)
                self.assertIn(message["turn_id"], turns)
                sources[message["turn_id"]] = turns[message["turn_id"]]
            visited[:0] = page["messages"]
            if not page["page"]["has_older"]:
                self.assertIsNone(page["page"]["next_before"])
                break
            before = page["page"]["next_before"]
        self.assertEqual(page_count, 127)
        self.assertEqual(visited, full["messages"])
        self.assertEqual(sources, {turn["id"]: turn for turn in full["turns"]})
        self.assertEqual(self.db.transcript(chat), full)
        self.assertEqual(full["turns"][-1]["status"], "cancelled")

    def test_oversized_tool_turn_stays_bounded_and_repeats_same_evidence_snapshot(self):
        chat = self.db.create_conversation("One large turn")
        snapshot = [{"source_id": "K0000000000000001", "text": "Exact saved evidence"}]
        turn = self.db.start_turn(chat, {"model": "synthetic"}, snapshot)
        with self.db.connect() as connection:
            connection.executemany(
                "INSERT INTO messages(conversation_id,role,content,created_at,metadata,turn_id) "
                "VALUES (?,?,?,?,?,?)",
                [(chat, "tool", f"tool {i}", "then", "{}", turn) for i in range(250)],
            )
        self.db.finish_turn(turn, "cancelled")
        page = self.db.transcript_page(chat, limit=80)
        self.assertEqual(len(page["messages"]), 80)
        self.assertTrue(page["page"]["continues_turn"])
        older = self.db.transcript_page(chat, before=page["page"]["next_before"])
        self.assertEqual(page["turns"], older["turns"])
        self.assertEqual(page["turns"][0]["sources"], snapshot)
        self.assertEqual(page["turns"][0]["status"], "cancelled")

    def test_cursor_does_not_cross_conversations_or_include_new_messages(self):
        chat, other = (self.db.create_conversation(name) for name in ("A", "B"))
        for index in range(100):
            self.db.add_message(chat if index % 2 == 0 else other, "user", str(index))
        page = self.db.transcript_page(chat, limit=10)
        self.db.add_message(chat, "user", "New after the page")
        new = self.db.transcript_page(chat, limit=1)["messages"][0]["id"]
        older = self.db.transcript_page(chat, limit=200, before=page["page"]["next_before"])
        messages = older["messages"] + page["messages"]
        self.assertEqual(len(messages), 50)
        self.assertEqual(len({message["id"] for message in messages}), 50)
        self.assertNotIn(new, {message["id"] for message in messages})
        self.assertTrue(all(message["conversation_id"] == chat for message in messages))

    def test_after_excludes_cursor_and_other_conversations_with_their_evidence(self):
        chat, other = (self.db.create_conversation(name) for name in ("First", "Second"))
        populate_history(self.db, chat, 4)
        seen = self.db.transcript(chat)["messages"][-1]["id"]
        populate_history(self.db, other, 4)
        foreign = self.db.transcript(other)["messages"][-1]["id"]
        turn = self.db.start_turn(chat, {"model": "fixture"}, [{"text": "Fresh evidence"}])
        self.db.add_message(chat, "user", "New request", turn_id=turn)
        self.db.add_message(other, "assistant", "Unrelated reply")
        self.db.add_message(chat, "assistant", "New answer", turn_id=turn)
        self.db.finish_turn(turn, "complete")
        full = self.db.transcript(chat)
        for cursor in (seen, foreign):
            with self.subTest(cursor=cursor):
                delta = self.db.transcript_page(chat, after=cursor, limit=2)
                self.assertEqual(delta["messages"], full["messages"][-2:])
                self.assertEqual(delta["turns"], full["turns"][-1:])
                self.assertFalse(delta["page"]["has_older"])
                self.assertIsNone(delta["page"]["next_before"])
        empty = self.db.transcript_page(chat, after=full["messages"][-1]["id"])
        self.assertEqual((empty["messages"], empty["turns"]), ([], []))
        self.assertFalse(empty["page"]["has_older"])

    def test_after_reports_overflow_and_preserves_split_turn_evidence(self):
        chat = self.db.create_conversation("Long update")
        populate_history(self.db, chat, 100)
        full = self.db.transcript(chat)
        after = full["messages"][9]["id"]
        delta = self.db.transcript_page(chat, after=after, limit=79)
        self.assertEqual(delta["messages"], full["messages"][-79:])
        self.assertEqual(delta["turns"], full["turns"][-40:])
        self.assertEqual(delta["turns"][-1]["status"], "cancelled")
        self.assertTrue(delta["page"]["has_older"])
        self.assertTrue(delta["page"]["continues_turn"])
        before = delta["page"]["next_before"]
        self.assertEqual(before, delta["messages"][0]["id"])
        earlier = self.db.transcript_page(chat, before=before)
        self.assertEqual(earlier["messages"] + delta["messages"], full["messages"])
        self.assertEqual(earlier["turns"][-1], delta["turns"][0])

    def test_empty_and_invalid_pages(self):
        chat = self.db.create_conversation("Empty")
        self.assertEqual(self.db.transcript_page(chat)["messages"], [])
        self.assertFalse(self.db.transcript_page(chat)["page"]["has_older"])
        for arguments in (
            {"limit": 0},
            {"limit": 201},
            {"limit": True},
            {"before": 1, "after": 2},
            *(
                {key: value}
                for key in ("before", "after")
                for value in (0, -1, True, "2", 2.5, 2**63)
            ),
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.db.transcript_page(chat, **arguments)
        with self.assertRaisesRegex(ValueError, "not found"):
            self.db.transcript_page(chat + 1)
        for value in (0, -1, 2**63, True, "1", None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "conversation ID"):
                self.db.transcript_page(value)


class ChatPagingWebTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "synthetic-chat-paging-token-" * 2)
        # Count only the HTTP request's database calls. Background watchers
        # and training periodically use the same Database instance.
        with (
            patch.object(self.app.watcher, "start"),
            patch.object(self.app.background, "start"),
            patch.object(self.app.learning, "start"),
        ):
            self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        super().tearDown()

    def raw_get(self, path, authenticated=True, encoding=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Authorization": "Bearer " + self.app.token} if authenticated else {}
        if encoding is not None:
            headers["Accept-Encoding"] = encoding
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        status, body, headers = response.status, response.read(), dict(response.getheaders())
        connection.close()
        return status, body, headers

    def get(self, path, authenticated=True):
        status, body, _ = self.raw_get(path, authenticated)
        return status, json.loads(body)

    def test_project_export_page_and_incremental_read_use_one_connection(self):
        projects = ProjectService(self.db)
        chat = projects.new_conversation(projects.create("Project scope"), "Sample chat")
        populate_history(self.db, chat, 10)
        project = projects.for_conversation(chat)
        full = self.db.transcript(chat)
        cursor = full["messages"][5]["id"]
        for suffix, expected in (
            ("", full),
            ("?limit=4", self.db.transcript_page(chat, limit=4)),
            (f"?after={cursor}", self.db.transcript_page(chat, after=cursor)),
        ):
            with self.subTest(suffix=suffix):
                self.assertNotIn("project", expected)
                with patch.object(self.db, "connect", wraps=self.db.connect) as connect:
                    status, body = self.get(f"/api/conversations/{chat}{suffix}")
                self.assertEqual(status, 200)
                self.assertEqual(body, {**expected, "project": project})
                connect.assert_called_once_with()

    def test_explicit_paging_and_legacy_full_routes(self):
        chat = self.db.create_conversation("Synthetic title")
        populate_history(self.db, chat, 240)
        self.assertEqual(len(self.get("/api/conversations")[1]), 1)
        status, listing = self.get("/api/conversations?limit=1&q=Synthetic")
        self.assertEqual(status, 200)
        self.assertEqual(listing["items"][0]["id"], chat)
        full = self.get(f"/api/conversations/{chat}")[1]
        page = self.get(f"/api/conversations/{chat}?limit=80")[1]
        self.assertEqual(len(full["messages"]), 240)
        self.assertEqual(len(page["messages"]), 80)
        self.assertIsNone(page["project"])
        self.assertTrue(page["page"]["has_older"])
        older = self.get(
            f"/api/conversations/{chat}?before={page['page']['next_before']}&limit=80"
        )[1]
        self.assertEqual(older["messages"] + page["messages"], full["messages"][-160:])

    def test_incremental_json_remains_byte_identical_with_unicode_and_nested_values(self):
        for count, size in ((0, 0), (1, 40), (80, 2000), (81, 20), (512, 300)):
            doc = {
                "title": "“Café” 🦊",
                "messages": [{"content": 'a"\\\n' * size, "metadata": {"flag": True}}] * count,
                "turns": [{"sources": [{"name": "𐐀", "id": 1}], "status": None}],
                "project": None,
                "empty": [],
            }
            self.assertEqual(
                transcript_bytes(doc),
                json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode(),
            )

    def test_gzip_exact_full_page_and_after_transcripts(self):
        chat = self.db.create_conversation("Synthetic — café 🦊")
        populate_history(self.db, chat, 60)
        full = self.db.transcript(chat)
        after = full["messages"][19]["id"]
        base = f"/api/conversations/{chat}"
        for path, expected in (
            (base, full),
            (base + "?limit=36", self.db.transcript_page(chat, limit=36)),
            (base + f"?after={after}", self.db.transcript_page(chat, after=after)),
        ):
            with self.subTest(path=path):
                status, plain, headers = self.raw_get(path)
                self.assertEqual(status, 200)
                self.assertNotIn("Content-Encoding", headers)
                self.assertEqual(headers["Vary"], "Accept-Encoding")
                self.assertEqual(json.loads(plain), {**expected, "project": None})
                self.assertEqual(
                    plain,
                    json.dumps(
                        {**expected, "project": None}, ensure_ascii=False, separators=(",", ":")
                    ).encode(),
                )
                self.assertIn("café 🦊".encode(), plain)
                status, packed, headers = self.raw_get(path, encoding="br, GZip; q=0.75, deflate")
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Encoding"], "gzip")
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers["Vary"], "Accept-Encoding")
                self.assertEqual(int(headers["Content-Length"]), len(packed))
                self.assertLess(len(packed), len(plain))
                self.assertEqual(gzip.decompress(packed), plain)
                self.assertEqual(packed, gzip.compress(plain, compresslevel=3, mtime=0))
                self.assertNotIn(self.app.token.encode(), plain)

    def test_gzip_respects_quality_small_updates_auth_and_route_scope(self):
        chat = self.db.create_conversation("Synthetic")
        populate_history(self.db, chat, 60)
        path = f"/api/conversations/{chat}"
        status, original, _ = self.raw_get(path)
        self.assertEqual(status, 200)
        self.assertGreater(len(original), 4096)
        for offer in (
            "gzip;q=0",
            "br, gzip; q=0.000, *",
            "gzip, gzip;q=0",
            "gzip;q=bogus",
            "gzip;q=1.01",
            "x-gzip",
            "br, *",
        ):
            with self.subTest(offer=offer):
                status, raw, headers = self.raw_get(path, encoding=offer)
                self.assertEqual(status, 200)
                self.assertEqual(raw, original)
                self.assertNotIn("Content-Encoding", headers)
                self.assertEqual(int(headers["Content-Length"]), len(raw))
        after = json.loads(original)["messages"][-2]["id"]
        status, raw, headers = self.raw_get(f"{path}?after={after}", encoding="gzip")
        self.assertEqual(status, 200)
        self.assertLess(len(raw), 4096)
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(json.loads(raw)["messages"], json.loads(original)["messages"][-1:])
        status, raw, headers = self.raw_get(f"{path}?after=1", authenticated=False, encoding="gzip")
        self.assertEqual(status, 403)
        self.assertNotIn("Content-Encoding", headers)
        self.assertNotIn(b"Saved quote", raw)
        with self.db.connect() as db:
            db.executemany(
                "INSERT INTO conversations(title,created_at,updated_at) VALUES (?,'then','then')",
                [("Large listing " * 8,)] * 50,
            )
        status, raw, headers = self.raw_get("/api/conversations", encoding="gzip")
        self.assertEqual(status, 200)
        self.assertGreater(len(raw), 4096)
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(len(json.loads(raw)), 51)

    def test_route_limits_bad_cursors_search_and_authentication(self):
        chat = self.db.create_conversation("Empty")
        for path in (
            "/api/conversations?limit=101",
            "/api/conversations?before=-1",
            "/api/conversations?after=1",
            "/api/conversations?limit=1&limit=2",
            "/api/conversations?before=1&before=2",
            "/api/conversations?q=a&q=b",
            "/api/conversations?unexpected=value",
            f"/api/conversations?before={2**63}",
            "/api/conversations?q=" + quote("x" * 201),
            f"/api/conversations/{chat}?limit=201",
            f"/api/conversations/{chat}?limit=1&limit=2",
            f"/api/conversations/{chat}?unexpected=value",
            f"/api/conversations/{chat}?q=unsupported",
            f"/api/conversations/{chat}?before=not-a-number",
            f"/api/conversations/{chat}?before=0",
            f"/api/conversations/{chat}?before={2**63}",
            f"/api/conversations/{chat}?before=1&after=2",
            f"/api/conversations/{chat}?before=1&before=2",
            f"/api/conversations/{chat}?after=1&after=2",
            f"/api/conversations/{chat}?after=not-a-number",
            f"/api/conversations/{chat}?after=",
            f"/api/conversations/{chat}?after=0",
            f"/api/conversations/{chat}?after=-1",
            f"/api/conversations/{chat}?after={2**63}",
            "/api/conversations/0?limit=80",
            f"/api/conversations/{2**63}?limit=80",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 400)
        self.assertEqual(self.get("/api/conversations?limit=40", authenticated=False)[0], 403)
        self.assertEqual(self.get(f"/api/conversations/{chat}?limit=80", False)[0], 403)
