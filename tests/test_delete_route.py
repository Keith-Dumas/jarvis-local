"""Local personal chat erasure must never be available to agent credentials."""

import fcntl
import json
import threading
import time
from unittest.mock import Mock, patch

import test_release

from jarvis.web import Job, LocalServer, WebApp


class DeleteRouteTests(test_release.Fixture):
    request = test_release.WebTests.request
    route = "/api/delete-conversation"

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent, "test-delete-owner" * 3)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cid = self.agent.new_conversation()
        self.db.add_message(self.cid, "user", "synthetic lilac orchard")
        prior = json.loads(self.request(f"/api/conversations/{self.cid}?limit=10")[1])
        self.body = dict(
            id=self.cid,
            updated_at=prior["updated_at"],
            last_message_id=prior["messages"][-1]["id"],
            confirm=True,
        )

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        super().tearDown()

    def test_rejects_anonymous_agent_cross_origin_ambiguous_and_replayed(self):
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://example.org"},
        ):
            self.assertEqual(self.request(self.route, self.body, headers)[0], 403)
        for change in (
            {"id": True},
            {"confirm": 1},
            {"confirm": False},
            {"last_message_id": True},
            {"updated_at": None},
            {"extra": True},
        ):
            self.assertEqual(self.request(self.route, dict(self.body, **change))[0], 400)
        for key in self.body:
            body = self.body.copy()
            del body[key]
            self.assertEqual(self.request(self.route, body)[0], 400)
        self.assertEqual(self.request(self.route)[0], 404)
        self.assertEqual(self.request(self.route, self.body)[0], 200)
        self.assertEqual(self.request(self.route, self.body)[0], 400)

    def test_cannot_erase_newer_messages_or_while_running(self):
        self.app.active = "waiting-for-approval"
        self.assertEqual(self.request(self.route, self.body)[0], 400)
        self.app.active = None
        with open(str(self.db.path) + ".agent.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.request(self.route, self.body)[0], 400)
        self.db.add_message(self.cid, "assistant", "a more recent answer")
        self.assertEqual(self.request(self.route, self.body)[0], 400)
        self.assertEqual(len(self.db.transcript(self.cid)["messages"]), 2)

    def test_transient_inbox_probe_does_not_block_erasure(self):
        # Model the watcher's status probe. Release it on the first conflict
        # rather than racing the HTTP client against a wall-clock delay.
        with open(str(self.db.path) + ".agent.lock", "a") as probe:
            fcntl.flock(probe, fcntl.LOCK_EX)
            with patch("jarvis.web.time", wraps=time) as clock:
                clock.sleep.side_effect = lambda _: fcntl.flock(probe, fcntl.LOCK_UN)
                status, payload, _ = self.request(self.route, self.body)
                self.assertEqual(status, 200, payload)
                clock.sleep.assert_called()
        with self.assertRaisesRegex(ValueError, "not found"):
            self.db.transcript(self.cid)

    def test_removes_saved_text_and_finished_stream_only_for_matching_chat(self):
        other = self.agent.new_conversation()
        self.db.add_message(other, "user", "different conversation")
        job = Job("past", self.cid)
        job.events.put({"type": "done", "answer": "synthetic lilac orchard"})
        job.done.set()
        self.app.jobs.update(past=job, unrelated=Job("unrelated", other))
        code, payload, header = self.request(self.route, self.body)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(payload), {"ok": True})
        self.assertIn("no-store", header["Cache-Control"])
        self.assertTrue(job.events.empty())
        self.assertTrue(job.discarded.is_set())
        self.assertEqual(list(self.app.jobs), ["unrelated"])
        self.assertEqual(self.request("/api/events/past")[0], 400)
        self.assertEqual(self.request(f"/api/conversations/{self.cid}?limit=80")[0], 400)
        self.assertEqual(self.request(f"/api/conversations/{other}")[0], 200)
        for path in ("/api/conversations?q=orchard", "/api/conversations", "/api/dashboard"):
            status, raw, _ = self.request(path)
            self.assertEqual(status, 200)
            self.assertNotIn(b"lilac orchard", raw)

    def test_orphaned_turn_after_an_interruption_can_be_erased(self):
        self.db.start_turn(self.cid, {}, [])
        self.assertEqual(self.request(self.route, self.body)[0], 200)
        with self.assertRaisesRegex(ValueError, "not found"):
            self.db.transcript(self.cid)

    def test_clears_only_the_deleted_prompt_or_retires_on_failure(self):
        warm = self.app.warm
        warm.conversation = self.cid
        warm.stop = threading.Event()
        warm.lease = Mock()
        turn = warm.turn = Mock()
        turn.clear_prompt.return_value = True
        warm.forget_conversation(self.cid + 1)
        turn.clear_prompt.assert_not_called()
        status, payload, _ = self.request(self.route, self.body)
        self.assertEqual(status, 200, payload)
        turn.clear_prompt.assert_called_once_with()
        self.assertIsNone(warm.conversation)
        self.assertIs(warm.turn, turn)
        warm.conversation = 55
        turn.clear_prompt.return_value = False
        warm.forget_conversation(55)
        self.assertIsNone(warm.turn)
        turn.resources.close.assert_called_once()
