"""Exercise both transports using local socket pairs and a disposable JARVIS server."""

import http.client
import json
import socket
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_release

from jarvis import phone

CONFIG = {
    "tls_pin": "sha256//" + "A" * 43 + "=",
    "transport": "usb",
    "port": 11434,
    "address": "",
    "key": "local-test-secret",
}
CHAT = {**CONFIG, "task": "summary", "model": "test-phone", "text": "A single typed sentence."}
MODELS = {"data": [{"id": "test-phone", "owned_by": "on-device"}]}
REPLY = {
    "choices": [{"message": {"content": "A short answer."}, "finish_reason": "length"}],
    "usage": {"completion_tokens": 5},
}


class Phone(unittest.TestCase):
    def setUp(self):
        # These tests exercise HTTP framing on synthetic post-handshake
        # sockets. The real TLS handshake and pin checks are in test_phone_tls.
        self.enterContext(
            patch.object(phone.phone_tls, "verified_socket", side_effect=lambda sock, pin: sock)
        )
        self.app = SimpleNamespace(
            token="desktop-synthetic",
            companion_token="companion-synthetic",
            phone_lock=threading.Lock(),
        )

    def test_limits_and_boundaries_before_connection(self):
        bad_hosts = [
            "localhost",
            "::1",
            "127.0.0.1",
            "8.8.8.8",
            "169.254.0.2",
            "10.0.0.1/abc",
            "172.32.0.1",
            "192.168.1.1\r\n",
            "192.168.0.1:1234",
            "10.0.0.01",
            12,
        ]
        bad = [{"address": host, "transport": "wifi"} for host in bad_hosts] + [
            {"key": self.app.token},
            {"key": self.app.companion_token},
            {"key": "inject\r\n"},
            {"port": 80},
            {"port": True},
            {"port": 65536},
            {"address": "192.168.1.2"},
            {"url": "http://somewhere"},
            {"transport": "network"},
            {"task": "delete"},
            {"tools": []},
            {"text": " "},
            {"text": "a" * 12001},
            {"task": []},
            {"text": []},
        ]
        with patch.object(phone, "_call") as send:
            for delta in bad:
                with self.subTest(delta=list(delta)), self.assertRaises(ValueError):
                    phone.run({**CHAT, **delta}, True, self.app)
            send.assert_not_called()

    def test_require_unambiguous_local_model_before_sending_text(self):
        for result in (
            {"data": [{"id": CHAT["model"], "owned_by": "cloud"}]},
            {"data": [{"id": "other", "owned_by": "on-device"}]},
            {},
            {"data": [[], "unexpected"]},
        ):
            with patch.object(phone, "_call", return_value=result) as send:
                with self.assertRaises(ValueError):
                    phone.run(CHAT, True, self.app)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(len(send.call_args.args), 1)

    def test_blocks_tool_calls_and_malformed_replies(self):
        for data in (
            {},
            {"choices": []},
            {"choices": [{"message": {"content": CONFIG["key"]}}]},
            {"choices": [{"message": {"content": "never", "tool_calls": [{"id": 1}]}}]},
        ):
            with patch.object(phone, "_call", side_effect=[MODELS, data]):
                with self.assertRaises(ValueError) as context:
                    phone.run(CHAT, True, self.app)
                self.assertNotIn(CONFIG["key"], str(context.exception))

    def test_busy_and_failed_connection_release(self):
        with patch.object(phone, "_call", side_effect=[ValueError("offline"), MODELS]) as send:
            with self.app.phone_lock, self.assertRaisesRegex(ValueError, "running"):
                phone.run(CONFIG, False, self.app)
            send.assert_not_called()
            with self.assertRaisesRegex(ValueError, "offline"):
                phone.run(CONFIG, False, self.app)
            self.assertEqual(phone.run(CONFIG, False, self.app), {"models": ["test-phone"]})

    def responder(self, payload, code=200):
        client, peer = socket.socketpair()
        self.addCleanup(peer.close)
        self.addCleanup(client.close)
        peer.settimeout(2)
        raw = json.dumps(payload).encode()
        packet = f"HTTP/1.1 {code} Reply\r\nContent-Length: {len(raw)}\r\n\r\n".encode() + raw
        writer = threading.Thread(target=peer.sendall, args=(packet,))
        writer.start()
        self.addCleanup(writer.join, 2)
        return client, peer

    def test_usb_request_body_is_minimal_and_authenticated(self):
        first, get = self.responder(MODELS)
        second, post = self.responder(REPLY)
        with (
            patch.object(phone, "open_usb", side_effect=[first, second]),
            patch.object(http.client.HTTPConnection, "connect", side_effect=AssertionError),
        ):
            answer = phone.run(CHAT, True, self.app)
        self.assertTrue(answer["truncated"])
        self.assertEqual(answer["tokens"], 5)
        self.assertEqual(answer["answer"], "A short answer.")
        self.assertTrue(get.recv(16384).startswith(b"GET /v1/models "))
        raw = post.makefile("rb")
        with raw:
            headers, body = raw.read().split(b"\r\n\r\n")
        self.assertTrue(headers.startswith(b"POST /v1/chat/completions "))
        self.assertIn(("Authorization: Bearer " + CONFIG["key"]).encode(), headers)
        self.assertNotIn(self.app.token.encode(), headers)
        data = json.loads(body)
        self.assertEqual(
            set(data), {"messages", "max_tokens", "model", "stream", "reasoning_effort"}
        )
        self.assertEqual(
            data["messages"],
            [
                {"role": "system", "content": phone._TASKS["summary"]},
                {"role": "user", "content": CHAT["text"]},
            ],
        )

    def test_wifi_literal_host(self):
        client, peer = self.responder(MODELS)

        def connect(conn):
            self.assertEqual((conn.host, conn.port), ("192.168.50.25", 11434))
            conn.sock = client

        with (
            patch.object(phone.phone_tls, "verified_socket", side_effect=lambda sock, pin: sock),
            patch.object(http.client.HTTPConnection, "connect", connect),
            patch.object(phone, "open_usb", side_effect=AssertionError),
        ):
            body = {
                **CONFIG,
                "transport": "wifi",
                "address": "192.168.50.25",
                "tls_pin": "sha256//" + "A" * 43 + "=",
            }
            self.assertEqual(phone.run(body, False, self.app)["models"], ["test-phone"])
        self.assertIn(b"Host: 192.168.50.25:11434", peer.recv(16384))

    def test_rejects_oversize_redirect_auth_and_malformed(self):
        for data, status in (("x" * phone._MAX_BODY, 200), ({}, 302), ({}, 401), ([], 200)):
            sock, _ = self.responder(data, status)
            with patch.object(phone, "open_usb", return_value=sock) as connect:
                with self.assertRaises(ValueError):
                    phone._call(CONFIG)
                connect.assert_called_once()


class PhoneAccess(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.app = test_release.WebApp(self.agent, "x" * 40)
        self.server = test_release.LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    request = test_release.WebTests.request

    def test_only_authorized_desktop_check(self):
        target = {"transport": "wifi", "port": 11434, "address": "192.168.10.9"}
        url = "/api/phone/identity"
        with patch.object(
            phone.phone_tls, "preview", return_value={"tls_pin": "fake", "protocol": "TLSv1.3"}
        ) as check:
            for token in ("", self.app.companion_token, self.app.agent_token):
                self.assertEqual(
                    self.request(url, target, {"Authorization": "Bearer " + token})[0], 403
                )
            self.assertEqual(self.request(url, dict(target, key="wrong"))[0], 400)
            self.assertEqual(self.request(url + "?invalid", target)[0], 400)
            check.assert_not_called()
            self.assertEqual(self.request(url, target)[0], 200)
            check.assert_called_once_with(target)

    def test_auth_methods_and_response(self):
        path = "/api/phone/models"
        with patch.object(phone, "_call", return_value=MODELS) as send:
            for headers in (
                {"Authorization": ""},
                {"Authorization": "Bearer " + self.app.companion_token},
                {"Origin": "https://example.org"},
            ):
                self.assertEqual(self.request(path, CONFIG, headers)[0], 403)
            self.assertEqual(self.request(path)[0], 400)
            self.assertEqual(self.request(path + "?key=bad", CONFIG)[0], 400)
            send.assert_not_called()
            code, raw, _ = self.request(path, CONFIG)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw), {"models": ["test-phone"]})
