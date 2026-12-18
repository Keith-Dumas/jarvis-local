"""The phone agent is exercised solely with socket pairs and synthetic USB metadata."""

import json
import socket
import threading
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import test_phone
import test_phone_usb

from jarvis import phone, phone_agent, phone_usb

CONFIG = dict(test_phone.CONFIG, model="test-phone")
MODELS = test_phone.MODELS
ANSWER = {
    "choices": [{"message": {"content": "Choose cedar."}, "finish_reason": "stop"}],
    "usage": {"completion_tokens": 4},
}
POCKET = {"data": [{"id": "test-phone", "owned_by": "pocketpal"}]}


class AgentTests(unittest.TestCase):
    responder = test_phone.Phone.responder

    def setUp(self):
        self.app = SimpleNamespace(
            phone_lock=threading.Lock(),
            token="dummy-web-token",
            agent_token="dummy-codex",
        )
        self.addCleanup(phone_agent.forget, self.app)
        self.cancel = threading.Event()
        self.connections = []
        # The fixture already contains decoded HTTP messages.
        self.enterContext(
            patch.object(phone.phone_tls, "verified_socket", side_effect=lambda sock, pin: sock)
        )
        self.usb = self.enterContext(patch.object(phone, "open_usb", side_effect=self.connect))

    def connect(self, port, timeout, *, pin):
        self.assertIn(port, (8080, 11434))
        sock, ident, serial = self.connections.pop(0)
        pin(ident, serial)
        return sock

    def queue(self, body, status=200, ident=34, serial="synthetic-serial"):
        sock, peer = self.responder(body, status)
        self.connections.append((sock, ident, serial))
        return peer

    def join(self):
        self.queue(MODELS)
        info = phone_agent.authorize(self.app, CONFIG)
        self.assertTrue(info["online"])
        self.assertNotIn(CONFIG["key"], json.dumps(info))
        self.assertNotIn("synthetic-serial", json.dumps(info))
        return phone_agent._state(self.app).current()

    def ask(self):
        return phone_agent.ask(self.app, "Review cedar.", self.cancel)

    def test_starts_disconnected_and_rejects_unpinned_wifi(self):
        self.assertFalse(phone_agent.describe(self.app)["enabled"])
        with self.assertRaises(ValueError):
            self.ask()
        for kwargs in (
            {"transport": "wifi", "address": "192.168.0.44", "tls_pin": None},
            {"provider": "cloud"},
            {"address": "localhost"},
            {"extra": None},
            {"key": self.app.token},
            {"key": self.app.agent_token},
            {"model": ""},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                phone_agent.authorize(self.app, dict(CONFIG, **kwargs))
        with self.assertRaises(ValueError):
            phone_agent.configure(self.app, True)
        self.usb.assert_not_called()

    def test_bounded_text_only_agent(self):
        self.join()
        self.queue(MODELS)
        task = self.queue(ANSWER)
        answer = self.ask()
        self.assertEqual(answer, dict(answer="Choose cedar.", tokens_per_second=None))
        raw = task.recv(16384)
        self.assertTrue(raw.startswith(b"POST /v1/chat/completions "))
        body = json.loads(raw.split(b"\r\n\r\n")[1])
        self.assertNotIn("tools", body)
        self.assertIn("JARVIS Local", body["messages"][0]["content"])
        self.assertIn("Never invent", body["messages"][0]["content"])
        self.assertIn("Review cedar.", json.dumps(body))
        self.assertNotIn(CONFIG["key"], json.dumps(body))
        self.assertNotIn(self.app.token.encode(), raw)

    def test_pocketpal_requires_configured_authentication(self):
        config = dict(CONFIG, provider="pocketpal", port=8080)
        config.pop("tls_pin")
        no_key = self.queue(POCKET)
        with self.assertRaisesRegex(ValueError, "Set an API key"):
            phone_agent.authorize(self.app, config)
        self.assertNotIn(b"Authorization:", no_key.recv(8192))
        self.queue({}, 401)
        yes_key = self.queue(POCKET)
        phone_agent.authorize(self.app, config)
        self.assertIn(b"Authorization: Bearer " + CONFIG["key"].encode(), yes_key.recv(8192))
        self.queue({}, 401)
        self.queue(POCKET)
        sent = self.queue(ANSWER)
        self.ask()
        payload = json.loads(sent.recv(8192).split(b"\r\n\r\n")[1])
        self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", payload)
        self.queue(POCKET)
        with self.assertRaisesRegex(ValueError, "Set an API key"):
            self.ask()

    def test_recheck_model_and_device_before_each_request(self):
        self.join()
        for response in (
            POCKET,
            {"data": [{"owned_by": "cloud", "id": CONFIG["model"]}]},
            {"data": [{"owned_by": "on-device", "id": "new-model"}]},
        ):
            self.queue(response)
            with self.assertRaises(ValueError):
                self.ask()
        self.queue(MODELS)
        self.queue(ANSWER, serial="other-device")
        with self.assertRaisesRegex(ValueError, "USB connection changed"):
            self.ask()
        self.queue(MODELS, ident=37)
        with self.assertRaisesRegex(ValueError, "USB connection changed"):
            self.ask()

    def test_pin_checked_before_connect(self):
        session = self.join()
        guard = phone_agent._Guard(session)
        with self.assertRaisesRegex(ValueError, "USB connection changed"):
            phone_usb._wired_device({"DeviceList": [test_phone_usb.device(34)]}, guard.pin)
        device = test_phone_usb.device(34)
        del device["Properties"]["SerialNumber"]
        with self.assertRaisesRegex(ValueError, "verify"):
            phone_usb._wired_device({"DeviceList": [device]}, guard.pin)

    def test_deny_tools_truncated_reply_or_secret_echo(self):
        self.join()
        for bad in (
            test_phone.REPLY,
            dict(ANSWER, model="changed"),
            {"choices": [{"message": {"content": "x", "tool_calls": [{"type": "function"}]}}]},
            {"choices": [{"message": {"content": "x", "function_call": {"name": "read_file"}}}]},
            {"choices": [{"message": {"content": CONFIG["key"]}}]},
        ):
            self.queue(MODELS)
            self.queue(bad)
            with self.assertRaises(ValueError) as err:
                self.ask()
            self.assertNotIn(CONFIG["key"], str(err.exception))
        count = self.usb.call_count
        for text in (
            "",
            " " * 10,
            "a" * 12001,
            self.app.token,
            self.app.agent_token,
            CONFIG["key"],
        ):
            with self.assertRaises(ValueError):
                phone_agent.ask(self.app, text, self.cancel)
        self.assertEqual(self.usb.call_count, count)

    def test_pause_resume_and_forget(self):
        session = self.join()
        old = phone_agent._Guard(session)
        self.assertFalse(phone_agent.configure(self.app, False)["enabled"])
        with self.assertRaises(ValueError):
            self.ask()
        self.queue(MODELS)
        self.assertTrue(phone_agent.configure(self.app, True)["enabled"])
        self.assertTrue(session.probe_done.wait(2))
        self.assertTrue(phone_agent.describe(self.app)["online"])
        with self.assertRaises(ValueError):
            old.check()
        self.assertIsNone(phone_agent.forget(self.app)["expires_at"])
        self.assertFalse(session.connection["key"])
        with self.assertRaises(ValueError):
            phone_agent.configure(self.app, True)

    def test_pending_health_probe_does_not_make_a_ready_phone_busy(self):
        session = self.join()
        with self.app.phone_lock:
            self.assertTrue(phone_agent.describe(self.app)["busy"])
            session.probe_done.clear()
            try:
                status = phone_agent.describe(self.app)
                self.assertFalse(status["busy"])
                self.assertTrue(status["online"])
            finally:
                session.probe_done.set()
            self.assertTrue(phone_agent.describe(self.app)["busy"])

    def test_expiry_and_health(self):
        session = self.join()
        session.checked -= 60
        self.queue({}, 503)
        phone_agent.describe(self.app)
        self.assertTrue(session.probe_done.wait(2))
        self.assertFalse(phone_agent.describe(self.app)["online"])
        self.queue(MODELS)
        session.checked -= 60
        phone_agent.describe(self.app)
        self.assertTrue(session.probe_done.wait(2))
        self.assertTrue(phone_agent.describe(self.app)["online"])
        session.deadline = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertFalse(phone_agent.describe(self.app)["enabled"])
        self.assertFalse(session.connection["key"])
        with self.assertRaises(ValueError):
            self.ask()

    def test_cancellation_closes_pending_socket(self):
        self.join()
        self.queue(MODELS)
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        b.settimeout(2)
        self.connections.append((a, 34, "synthetic-serial"))
        failed = []

        def task():
            try:
                self.ask()
            except ValueError as error:
                failed.append(str(error))

        thread = threading.Thread(target=task, daemon=True)
        thread.start()
        self.assertTrue(b.recv(8192).startswith(b"POST "))
        self.cancel.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIn("cancelled", failed[0])
        self.assertFalse(self.app.phone_lock.locked())


class AgentWebTests(test_phone.test_release.Fixture):
    request = test_phone.PhoneAccess.request

    def setUp(self):
        super().setUp()
        self.app = test_phone.test_release.WebApp(self.agent, "dummy-web-token-" * 3)
        self.server = test_phone.test_release.LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(phone_agent.forget, self.app)
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_no_query_exposure_and_only_main_app_can_enroll(self):
        url = "/api/phone/agent"
        join = dict(CONFIG, action="authorize")
        with patch.object(phone, "_call") as call:
            for auth in ("", "Bearer " + self.app.agent_token):
                for body in (join, None):
                    self.assertEqual(self.request(url, body, {"Authorization": auth})[0], 403)
            self.assertEqual(self.request(url + "?model=test", join)[0], 400)
            self.assertEqual(self.request(url, dict(join, extra=3))[0], 400)
            self.assertEqual(self.request(url, {"action": "forget", "extra": False})[0], 400)
            call.assert_not_called()

            def models(body, *, guard):
                guard.pin(2, "test")
                return MODELS

            call.side_effect = models
            code, data, _ = self.request(url, join)
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(data)["enabled"])
            self.assertNotIn(CONFIG["key"].encode(), data)
            self.assertTrue(json.loads(self.request(url)[1])["enabled"])
            self.assertFalse(json.loads(self.request(url, {"action": "forget"})[1])["enabled"])

    def test_agent_team_can_delegate_a_task_without_local_inference(self):
        from time import monotonic, sleep

        from jarvis import agents

        team = agents.Team(self.app)
        self.addCleanup(team.stop)
        self.app.agent_token = "synthetic-codex-agent"
        requests = []

        def respond(config, request=None, *, guard):
            guard.pin(2, "synthetic-test")
            requests.append(request)
            return MODELS if request is None else ANSWER

        with (
            patch.object(phone, "_call", side_effect=respond),
            patch.object(team.registry, "describe", return_value=[]),
            patch.object(agents.qwen4, "assets", return_value=None),
            patch.object(agents.coder, "assets", return_value=None),
            patch.object(agents.coder, "download_status", return_value=None),
            patch.object(agents, "coordinator", side_effect=AssertionError),
        ):
            phone_agent.authorize(self.app, CONFIG)
            key = team.start("Review the cedar change.", "delegate", ["iphone"], client=True)["id"]
            until = monotonic() + 3
            while team.get(key, client=True)["status"] == "running" and monotonic() < until:
                sleep(0.01)
            result = team.get(key, client=True)
            self.assertEqual(result["status"], "done")
            self.assertEqual(result["answer"], "Choose cedar.")
            self.assertEqual(result["results"][0]["agent"], "iphone")
            self.assertEqual(result["requests"], [])
            self.assertEqual(requests[-1]["messages"][-1]["content"], "Review the cedar change.")
            self.assertNotIn(self.app.agent_token, json.dumps(requests))
