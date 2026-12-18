"""Real local TLS with short-lived test certificates. Loopback only, no phone required."""

import base64
import hashlib
import json
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_phone

from jarvis import phone, phone_agent, phone_tls

TARGET = {"transport": "wifi", "port": 11434, "address": "192.168.10.9"}


class PinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.servers = []
        for idx in range(2):
            key, cert = root / f"{idx}.key", root / f"{idx}.pem"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:prime256v1",
                    "-x509",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=synthetic",
                    "-keyout",
                    key,
                    "-out",
                    cert,
                ],
                check=True,
                stderr=subprocess.DEVNULL,
            )
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.num_tickets = 0
            ctx.load_cert_chain(cert, key)
            cls.servers.append(ctx)
            if not idx:
                public = subprocess.check_output(
                    ["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"]
                )
                cls.pin = "sha256//" + base64.b64encode(hashlib.sha256(public).digest()).decode()
                cls.der = ssl.PEM_cert_to_DER_cert(cert.read_text())

    def setUp(self):
        self.app = SimpleNamespace(
            token="synthetic-laptop", companion_token="companion", phone_lock=threading.Lock()
        )
        self.addCleanup(phone_agent.forget, self.app)
        self.config = dict(TARGET, key="temporary-phone-key", tls_pin=self.pin, provider="ondevice")
        self.chat = dict(self.config, model="test-phone", task="ask", text="Synthetic data")
        self.queue = []
        self.traffic = []
        self.workers = []
        self.errors = []
        self.enterContext(patch("socket.create_connection", side_effect=self.connect))

    def connect(self, address, *args, **kwargs):
        self.assertEqual(address, (TARGET["address"], TARGET["port"]))
        server, code, body = self.queue.pop(0)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(4)
            client = socket.socket()
            client.settimeout(4)
            client.connect(listener.getsockname())
            peer, _ = listener.accept()
        peer.settimeout(4)
        self.addCleanup(client.close)

        def reply():
            try:
                with self.servers[server].wrap_socket(peer, server_side=True) as tls:
                    data = b""
                    while b"\r\n\r\n" not in data:
                        chunk = tls.recv(8192)
                        if not chunk:
                            break
                        data += chunk
                    if data:
                        header, rest = data.split(b"\r\n\r\n", 1)
                        for line in header.split(b"\r\n"):
                            if line.lower().startswith(b"content-length:"):
                                n = int(line.split(b":", 1)[1])
                                while len(rest) < n:
                                    more = tls.recv(8192)
                                    if not more:
                                        break
                                    rest += more
                                data = header + b"\r\n\r\n" + rest
                    self.traffic.append(data)
                    if not data:
                        return
                    if body is None:
                        return
                    payload = json.dumps(body).encode()
                    tls.sendall(
                        f"HTTP/1.1 {code} Test\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
                        + payload
                    )
            except Exception as error:
                self.errors.append(error)

        thread = threading.Thread(target=reply, daemon=True)
        self.workers.append(thread)
        thread.start()
        return client

    def serve(self, body=None, *, code=200, server=0):
        self.queue.append((server, code, body))

    def tearDown(self):
        for thread in self.workers:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.errors, [])
        self.assertEqual(self.queue, [])

    def test_preview_only_handshakes(self):
        self.serve()
        result = phone.identity(TARGET, self.app)
        self.assertEqual(result["tls_pin"], self.pin)
        self.assertTrue(result["protocol"].startswith("TLS"))
        self.workers[0].join(3)
        self.assertEqual(self.traffic, [b""])

    def test_bad_addresses_and_pins_before_network(self):
        for change in [
            dict(key="disallowed"),
            dict(address="localhost"),
            dict(address="8.8.8.8"),
            dict(port=443),
            dict(port=True),
        ]:
            with self.assertRaises(ValueError):
                phone.identity(dict(TARGET, **change), self.app)
        for value in [None, self.pin.rstrip("="), "invalid", 123, {}, self.pin + "x"]:
            with self.assertRaises(ValueError):
                phone.run(dict(self.config, tls_pin=value), False, self.app)
        with self.assertRaisesRegex(ValueError, "pin"):
            phone.run(dict(TARGET, key="unpaired"), False, self.app)

    def test_wrong_pin_before_sending_headers(self):
        self.serve(server=1)
        with self.assertRaisesRegex(phone_tls.PairingError, "pin changed"):
            phone.run(self.config, False, self.app)
        self.workers[0].join(3)
        self.assertEqual(self.traffic, [b""])

    def test_changed_pin_between_get_and_post_blocks_prompt_and_key(self):
        self.serve(test_phone.MODELS)
        self.serve(server=1)
        with self.assertRaises(phone_tls.PairingError):
            phone.run(self.chat, True, self.app)
        self.workers[-1].join(3)
        self.assertTrue(self.traffic[0].startswith(b"GET /v1/models "))
        self.assertNotIn(b"Synthetic data", self.traffic[0])
        self.assertEqual(self.traffic[1], b"")

    def test_private_network_enroll_run_and_revocation(self):
        for _ in range(2):
            self.serve(test_phone.MODELS)
        self.serve(
            {
                "model": "test-phone",
                "choices": [{"message": {"content": "Correct."}, "finish_reason": "stop"}],
            }
        )
        info = phone_agent.authorize(self.app, dict(self.config, model="test-phone"))
        self.assertTrue(info["online"])
        for v in [self.pin, self.config["key"], self.config["address"]]:
            self.assertNotIn(v, json.dumps(info))
        self.assertEqual(
            phone_agent.ask(self.app, "Check this", threading.Event())["answer"], "Correct."
        )
        self.assertTrue(self.traffic[-1].startswith(b"POST /v1/chat/completions "))
        self.assertIn(b"Authorization: Bearer temporary-phone-key", self.traffic[-1])
        self.serve({}, code=401)
        with self.assertRaises(phone_tls.PairingError):
            phone_agent.ask(self.app, "New task", threading.Event())
        self.assertFalse(phone_agent.describe(self.app)["enabled"])
        self.assertNotIn(b"New task", self.traffic[-1])

    def test_expired_and_malformed_certificates(self):
        with patch("jarvis.phone_tls.time.time", return_value=0):
            with self.assertRaisesRegex(phone_tls.PairingError, "valid dates"):
                phone_tls.public_key_pin(self.der)
        with self.assertRaises(phone_tls.PairingError):
            phone_tls.public_key_pin(b"invalid certificate")

    def test_redirect_and_auth_rejection_never_retry(self):
        for code in (302, 401, 403, 429):
            self.serve({}, code=code)
            with self.assertRaises(ValueError):
                phone.run(self.config, False, self.app)
        self.assertEqual(len(self.workers), 4)

    def test_usb_cannot_downgrade_by_omitting_the_pin(self):
        body = dict(self.config, transport="usb", address="")
        del body["tls_pin"]
        with patch.object(phone, "open_usb") as cable:
            with self.assertRaisesRegex(ValueError, "pin"):
                phone.run(body, False, self.app)
            with self.assertRaisesRegex(ValueError, "pin"):
                phone_agent.authorize(self.app, dict(body, model="test-phone"))
            with self.assertRaisesRegex(ValueError, "pin"):
                phone._call(body)
            cable.assert_not_called()

    def test_usb_tls_no_network_fallback(self):
        self.serve(test_phone.MODELS)

        def cable(port, timeout):
            return self.connect((TARGET["address"], port))

        with patch.object(phone, "open_usb", side_effect=cable) as usb:
            self.assertEqual(
                phone.run(dict(self.config, address="", transport="usb"), False, self.app)[
                    "models"
                ],
                ["test-phone"],
            )
            usb.assert_called_once()
