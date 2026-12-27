"""A dictated request has its own conversation, never an owner's credential."""

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis import voice
from jarvis.web import LocalServer, WebApp


class VoiceTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        super().setUp()
        self.app = WebApp(self.agent)
        self.server = LocalServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        link = patch.object(voice, "phone_url", return_value="http://100.68.0.1:8787" + voice.ASK)
        link.start()
        self.addCleanup(link.stop)
        self.key = self.owner("voice/key", {"action": "enable"})["key"]

    def owner(self, name="voice", body=None):
        code, raw, headers = self.request("/api/" + name, body)
        self.assertEqual(code, 200, raw)
        self.assertEqual(headers["Cache-Control"], "no-store")
        return json.loads(raw)

    def say(self, text, *, status=200, extra=None, raw=None, path=voice.ASK):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            connection.request(
                "POST",
                path,
                raw or json.dumps({"text": text}),
                {"X-Jarvis-Voice": self.key, "Content-Type": "application/json", **(extra or {})},
            )
            r = connection.getresponse()
            body = r.read()
            self.assertEqual(r.status, status, body)
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            if path == voice.ASK:
                self.assertEqual(r.getheader("Content-Type"), "text/plain; charset=utf-8")
                self.assertEqual(int(r.getheader("Content-Length")), len(body))
            return body.decode()
        finally:
            connection.close()

    def test_scope_authentication_and_invalid_input(self):
        for extra in (
            {"Origin": self.server.origin},
            {"Cookie": "auth=1"},
            {"Sec-Fetch-Mode": "cors"},
            {"X-Jarvis-Voice": self.app.token},
            {"Authorization": "Bearer " + self.app.token},
        ):
            self.say("test", status=403, extra=extra)
        for path in (voice.ASK + "?", "/api/voice/key", "/api/approve", "/api/chat", "/api/voice"):
            self.say("test", status=403, path=path)
        for bad in ("   ", "x" * 2001, True, None, "ab\x00", {"id": 1}):
            self.say(bad, status=400)
        for bad in (
            '{"text":"a","text":"b"}',
            '{"text":"hello","allow":true}',
            '{"text":"abc","conversation_id":1}',
        ):
            self.say("", raw=bad, status=400)
        self.assertIsNone(self.app.active)
        self.assertFalse(self.provider.received)
        self.assertEqual(self.request("/api/voice/key", {"action": "enable"})[0], 400)
        self.assertEqual(self.request("/api/chat", {"prompt": self.key})[0], 400)
        self.assertEqual(
            self.request("/api/chat", {"prompt": "question", "web_query": self.key})[0], 400
        )

    def test_fast_diagnostics_do_not_load_a_model_or_replace_the_conversation(self):
        self.assertIn("Connected.", self.say("Connection test."))
        self.assertIn("protected actions", self.say("Voice help?"))
        self.assertIn("No laptop chat", self.say("Model status!"))
        self.assertIsNone(self.owner()["conversation_id"])
        self.assertFalse(self.provider.received)
        self.say("hello")
        prior = self.owner()
        self.say("Connection test")
        self.assertEqual(self.owner(), prior)
        self.assertEqual(len(self.provider.received), 1)

    def test_history_followups_repeat_and_new_chat(self):
        desktop = self.agent.new_conversation()
        self.assertEqual(self.say("Status?"), "No recent voice request.")
        a = self.say("Hello!")
        self.assertIn("Hello, Robin.", a)
        self.assertNotIn("<img", a)
        info = self.owner()
        cid = info["conversation_id"]
        self.assertNotEqual(cid, desktop)
        self.assertNotIn(self.key, json.dumps(info))
        self.assertEqual(self.request("/api/events/" + info["id"])[0], 400)
        self.assertEqual(self.say("Hello!"), a)
        self.assertEqual(self.say("Check progress."), a)
        self.assertEqual(len(self.provider.received), 1)
        self.say("Second question")
        self.assertEqual(self.owner()["conversation_id"], cid)
        self.assertEqual(len(self.db.history(cid)), 4)
        self.assertNotIn(self.key, str(self.provider.received))
        self.assertIn("dictated question", str(self.provider.received))
        self.say("New chat.")
        self.assertEqual(self.owner()["state"], "idle")
        self.say("Third question")
        self.assertNotEqual(self.owner()["conversation_id"], cid)
        self.assertEqual(self.db.history(desktop), [])

    def test_ask_in_morning_type_in_evening_then_start_fresh(self):
        self.say("My first question")
        old = self.owner()
        self.app.voice.turn.updated -= 12 * 60 * 60
        self.assertEqual(self.owner("voice/message", {"text": "Follow up"})["reply"], "")
        self.assertTrue(self.app.voice.turn.job.done.wait(2))
        follow = self.owner()
        self.assertEqual(old["conversation_id"], follow["conversation_id"])
        self.assertEqual(
            follow["history"],
            [
                {"role": "user", "content": old["question"]},
                {"role": "assistant", "content": old["answer"]},
            ],
        )
        self.assertFalse(self.app.voice.turn.spoken)
        self.say("What else?")
        self.assertTrue(self.app.voice.turn.spoken)
        self.assertEqual(self.owner()["conversation_id"], old["conversation_id"])
        self.assertEqual(len(self.owner()["history"]), 4)
        self.assertTrue(self.app.voice.turn.job.done.wait(2))
        self.app.voice.turn.updated -= 24 * 60 * 60 + 1
        self.assertIsNone(self.owner()["conversation_id"])
        self.assertFalse(self.owner()["history"])
        self.say("Begin again")
        self.assertNotEqual(self.owner()["conversation_id"], old["conversation_id"])

    def test_owner_only_text_without_shortcut_or_gateway(self):
        self.say("Shortcut can't use the owner route", status=403, path="/api/voice/message")
        self.owner("voice/key", {"action": "disable"})
        with patch.object(voice, "phone_url", return_value=""):
            for number in range(11):
                message = f"Typed question {number}"
                self.owner("voice/message", {"text": message})
                self.assertTrue(self.app.voice.turn.job.done.wait(2))
            info = self.owner()
            self.assertFalse(info["enabled"] or info["available"])
            self.assertEqual(len(info["history"]), 16)
            self.assertEqual(info["history"][0]["content"], "Typed question 2")
            self.assertEqual(info["question"], message)
            self.assertNotIn("dictated question", str(self.provider.received))
            self.say("Status", status=403)
            self.owner("voice/message", {"text": "New chat"})
            self.assertFalse(self.owner()["history"])
            self.assertEqual(len(self.db.history(info["conversation_id"], limit=30)), 22)

    def test_only_the_same_call_question_can_be_polled_or_interrupted(self):
        first, second = "a" * 43, "b" * 43
        self.say("Invalid", raw=json.dumps(dict(text="Hi", request_id="short")), status=400)
        self.say("Invalid", raw=json.dumps(dict(text="Hi", request_id=None)), status=400)

        def scoped(question, request_id):
            return self.say("", raw=json.dumps(dict(text=question, request_id=request_id)))

        self.assertEqual(scoped("write the file", first), voice.REVIEW)
        self.assertEqual(scoped("Status", first), voice.REVIEW)
        self.assertIn("changed", scoped("Status", second))
        self.assertIn("busy", scoped("unrelated question", second))
        self.assertIn("changed", scoped("Cancel request", second))
        self.assertEqual(self.owner()["state"], "approval")
        self.assertNotIn(first, json.dumps(self.owner()))
        self.assertIn("Cancelling", scoped("Cancel request", first))
        self.assertTrue(self.app.voice.turn.job.done.wait(2))
        self.owner("voice/message", dict(text="hello"))
        self.assertTrue(self.app.voice.turn.job.done.wait(2))
        self.assertIn("changed", scoped("Status", first))
        self.assertEqual(self.owner()["state"], "done")

    def test_quick_spoken_questions_exclude_sensitive_and_action_requests(self):
        from jarvis.agent import conversational_voice

        for prompt in (
            "Hello, are you there?",
            "What's seven plus eight?",
            "How do rainbows work?",
            "I ate one more. How many are left?",
            "Head 2 to that, give just the answer.",
            "Hmm, what is a nebula?",
            "Explain gravity in one sentence.",
        ):
            self.assertTrue(conversational_voice(prompt, prompt), prompt)
        for prompt in (
            "Search my Inbox",
            "How are my files?",
            "Remember that I like pizza",
            "What is the weather?",
            "Show the downloads folder",
            "Please write_file",
            "Can you open the browser?",
            "Run tests",
            "What did I say yesterday?",
            "Where do I live?",
            "How old am I?",
            "What do I do for work?",
            "Tell me about me.",
            "What is the forecast?",
            "Search the inbox and give only the number.",
            "Tell me about my notes in one sentence.",
            "Where do I live? Just the city.",
            "Can you take a screenshot?",
        ):
            self.assertFalse(conversational_voice(prompt, prompt), prompt)
        self.assertFalse(conversational_voice("What else?", "Search my inbox"))

    def test_mutation_waits_for_authenticated_approval(self):
        self.assertEqual(self.say("write the file"), voice.REVIEW)
        info = self.owner()
        action = info["approval"]
        self.assertEqual(action["name"], "write_file")
        self.assertIn("write_review", action)
        self.assertEqual(self.say("Yes I approve"), voice.REVIEW)
        decision = {"id": action["id"], "digest": action["digest"], "allow": True}
        self.assertEqual(self.request("/api/approve", {**decision, "digest": "wrong"})[0], 400)
        self.assertFalse((self.workspace / "approved.txt").exists())
        self.owner("approve", decision)
        self.assertTrue(self.app.jobs[info["id"]].done.wait(2))
        self.assertEqual(self.request("/api/approve", decision)[0], 400)
        self.assertEqual((self.workspace / "approved.txt").read_text(), "exact content")
        self.assertEqual(self.owner()["state"], "done")
        self.assertIn("Tool result", self.say("status"))

    def test_rotation_denies_pending_and_removes_voice_access_to_old_status(self):
        self.assertEqual(self.say("write something"), voice.REVIEW)
        info = self.owner()
        job = self.app.jobs[info["id"]]
        rotated = self.owner("voice/key", {"action": "rotate"})["key"]
        self.say("status", status=403)
        self.assertTrue(job.done.wait(2))
        self.assertFalse((self.workspace / "approved.txt").exists())
        self.key = rotated
        self.assertEqual(self.say("status"), "No recent voice request.")
        self.assertEqual(self.owner("voice/key", {"action": "disable"}), {"key": ""})
        self.assertFalse((self.root / "voice-key").exists())
        self.say("hello", status=403)
        self.assertFalse(self.owner()["enabled"])

    def test_voice_controls_never_cancel_desktop_or_overwrite_other_job(self):
        desktop = self.app.start("slow", None)
        job = self.app.jobs[desktop["id"]]
        try:
            self.assertIn("busy", self.say("hello"))
            self.say("cancel request")
            self.assertEqual(self.request("/api/voice/cancel", {"id": job.id})[0], 400)
            self.assertFalse(job.cancel.is_set())
            self.assertIsNone(self.owner()["conversation_id"])
        finally:
            job.request_cancel()
            self.assertTrue(job.done.wait(2))

    def test_gives_back_control_during_long_turn_and_cancels(self):
        with patch.object(voice, "WAIT", 0.12):
            self.assertEqual(self.say("slow"), voice.BUSY)
        info = self.owner()
        job = self.app.jobs[info["id"]]
        self.assertEqual(self.say("Status"), voice.BUSY)
        self.assertFalse(job.cancel.is_set())
        self.assertEqual(self.request("/api/voice/cancel", {"id": "old"})[0], 400)
        self.say("Cancel request!")
        self.assertTrue(job.done.wait(2))
        self.assertEqual(self.owner()["state"], "cancelled")
        self.assertIsNone(self.app.active)

    def test_retry_immediately_after_error_or_cancellation(self):
        with patch.object(self.agent, "ask", side_effect=RuntimeError("temporary")):
            self.assertIn("couldn't finish", self.say("same question"))
        self.assertIn("Hello, Robin", self.say("same question"))
        with patch.object(voice, "WAIT", 0.08):
            self.assertEqual(self.say("slow"), voice.BUSY)
            previous = self.app.jobs[self.owner()["id"]]
            self.say("cancel request")
            self.assertTrue(previous.done.wait(2))
            self.assertEqual(self.say("slow"), voice.BUSY)
            current = self.app.jobs[self.owner()["id"]]
            self.assertNotEqual(current.id, previous.id)
            self.owner("voice/cancel", {"id": current.id})
            self.assertTrue(current.done.wait(2))

    def test_delete_erases_status_and_shortcut_replay(self):
        self.say("orchard")
        cid = self.owner()["conversation_id"]
        prior = self.owner("conversations/" + str(cid))
        self.owner(
            "delete-conversation",
            dict(
                id=cid,
                updated_at=prior["updated_at"],
                last_message_id=prior["messages"][-1]["id"],
                confirm=True,
            ),
        )
        self.assertEqual(self.owner()["question"], "")
        self.assertEqual(self.say("status"), "No recent voice request.")

    def test_spoken_pages_errors_and_timeout(self):
        with patch.object(self.agent, "ask", return_value="First. " + "word " * 200 + "Last."):
            first = self.say("long")
        self.assertIn("read more", first)
        self.assertEqual(self.say("status"), first)
        self.assertIn("Last.", self.say("read more"))
        self.assertIn("end", self.say("Read more."))
        with patch.object(self.agent, "ask", side_effect=RuntimeError("private debug detail")):
            self.assertNotIn("private debug", self.say("error case"))
        self.assertEqual(self.owner()["state"], "error")
        with patch.object(voice, "SESSION", 0):
            self.assertEqual(self.owner()["state"], "idle")

    def test_web_search_only_for_explicit_request(self):
        with patch.object(self.agent, "ask", return_value="Result") as ask:
            self.say("How is the weather?")
            self.assertNotIn("web_query", ask.call_args.kwargs)
            self.say("Search the web for Paris weather")
            self.assertEqual(ask.call_args.kwargs["web_query"], "Paris weather")
            self.say("Search the web for /home/fixture/private")
            self.assertEqual(ask.call_count, 2)

    def test_wrong_permissions_symlink_and_key_replacement(self):
        dest = self.root / "voice-key"
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        dest.chmod(0o644)
        self.say("status", status=403)
        dest.chmod(0o600)
        backup = self.root / "other"
        dest.rename(backup)
        dest.symlink_to(backup)
        self.say("question", status=403)
        self.assertEqual(self.request("/api/voice/key", {"action": "rotate"})[0], 400)
        self.owner("voice/key", {"action": "disable"})
        self.assertEqual(backup.read_text().strip(), self.key)


class GatewayAddressTests(unittest.TestCase):
    def test_config_requires_private_paired_address(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(Path, "home", return_value=Path(temp)),
        ):
            folder = Path(temp) / ".config/jarvis-phone"
            folder.mkdir(mode=0o700, parents=True)
            file = folder / "config.json"
            valid = {
                "address": "100.77.0.1",
                "peer": "100.77.0.2",
                "port": 8787,
                "stable_id": "paired",
            }
            for invalid in (
                {"address": "198.51.100.1"},
                {"address": "100.77.0.2"},
                {"port": 9876},
                {"peer": 42},
                {"stable_id": ""},
                {},
            ):
                file.write_text(json.dumps({**valid, **invalid}))
                os.chmod(file, 0o600)
                self.assertEqual(
                    voice.phone_url(), "" if invalid else "http://100.77.0.1:8787" + voice.ASK
                )
