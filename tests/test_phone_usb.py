"""Simulate usbmuxd locally without a phone, listener or device credentials."""

import http.client
import plistlib
import socket
import struct
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import phone_usb

HEADER = struct.Struct("<IIII")


def packet(tag, payload, *, version=1, kind=8):
    xml = plistlib.dumps(payload)
    return HEADER.pack(HEADER.size + len(xml), version, kind, tag) + xml


def device(ident=43, transport="USB"):
    return {
        "MessageType": "Attached",
        "DeviceID": ident,
        "Properties": {
            "DeviceID": ident,
            "ConnectionType": transport,
            "SerialNumber": "synthetic-private-value",
        },
    }


def listing(*items):
    return packet(1, {"DeviceList": list(items)})


class PhoneUSBTests(unittest.TestCase):
    def setUp(self):
        self.check = self.enterContext(
            patch("jarvis.phone_usb.iphone_usb_snapshot", return_value={"links_mbps": [10000]})
        )

    def simulate(self, response):
        local, peer = socket.socketpair()
        self.addCleanup(peer.close)
        self.addCleanup(local.close)
        peer.settimeout(1)
        peer.sendall(response)
        peer.shutdown(socket.SHUT_WR)
        stream = Mock(wraps=local)
        stream.connect.return_value = None
        stream.recv.side_effect = lambda n: local.recv(min(n, 9))
        self.factory = Mock(return_value=stream)
        self.enterContext(
            patch(
                "jarvis.phone_usb.socket",
                SimpleNamespace(
                    AF_UNIX=socket.AF_UNIX,
                    SOCK_STREAM=socket.SOCK_STREAM,
                    socket=self.factory,
                    htons=socket.htons,
                ),
            )
        )
        self.stream = stream
        self.peer = peer
        return local

    def request(self, expected_tag):
        size, version, kind, tag = HEADER.unpack(self.peer.recv(16))
        self.assertEqual((version, kind, tag), (1, 8, expected_tag))
        return plistlib.loads(self.peer.recv(size - 16))

    def test_wired_only_and_exact_boundary_followed_by_http(self):
        local = self.simulate(
            listing(device(1, "Network"), device())
            + packet(2, {"MessageType": "Result", "Number": 0})
            + b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"
        )
        stream = phone_usb.open_usb(11434, 20)
        self.factory.assert_called_once_with(socket.AF_UNIX, socket.SOCK_STREAM)
        self.stream.connect.assert_called_once_with("/run/usbmuxd")
        self.assertEqual(local.gettimeout(), 20)
        self.assertEqual(self.request(1), {"MessageType": "ListDevices"})
        self.assertEqual(
            self.request(2),
            {"MessageType": "Connect", "DeviceID": 43, "PortNumber": socket.htons(11434)},
        )
        with closing(http.client.HTTPConnection("localhost", 11434)) as conn:
            conn.sock = stream
            conn.request("GET", "/v1/models")
            self.assertEqual(conn.getresponse().read(), b"OK")
        self.assertTrue(self.peer.recv(1024).startswith(b"GET /v1/models HTTP/1.1\r\n"))
        self.assertEqual(local.fileno(), -1)

    def test_absent_multiple_and_unsupported_inputs_do_not_open_socket(self):
        with patch("jarvis.phone_usb.socket.socket") as make_socket:
            for port in (0, -1, 1023, 65536, "11434", True, None):
                with self.subTest(port=port), self.assertRaises(ValueError):
                    phone_usb.open_usb(port, 2)
            for timeout in (-1, 0, float("nan"), float("inf"), True, None, "2", 301):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    phone_usb.open_usb(11434, timeout)
            for links in ([], [10000, 480]):
                self.check.return_value = {"links_mbps": links}
                with self.assertRaisesRegex(ValueError, "iPhone"):
                    phone_usb.open_usb(11434, 2)
            make_socket.assert_not_called()

    def test_missing_ambiguous_and_malformed_lists_never_attempt_connect(self):
        for response in (
            listing(),
            listing(device(1, "Network")),
            listing(device(), device(2)),
            listing(device(True)),
            listing(device(0)),
            listing(device(2**32)),
            listing(device(1, "Other")),
            listing({**device(), "DeviceID": 9}),
            listing("synthetic-private-value"),
            packet(1, {"DeviceList": {}}),
            packet(1, []),
        ):
            with self.subTest(length=len(response)):
                local = self.simulate(response)
                with self.assertRaises(ValueError) as err:
                    phone_usb.open_usb(65535, 1)
                self.assertNotIn("synthetic-private-value", str(err.exception))
                self.assertEqual(local.fileno(), -1)
                self.assertEqual(self.request(1), {"MessageType": "ListDevices"})
                self.assertEqual(self.peer.recv(10), b"")

    def test_invalid_connect_reply_and_refused_port_close_socket(self):
        for result in (
            {"MessageType": "Result", "Number": 3},
            {"MessageType": "Result", "Number": False},
            {"MessageType": "Result", "Number": "0"},
            {"MessageType": "Other", "Number": 0},
            {},
        ):
            with self.subTest(result=result):
                local = self.simulate(listing(device()) + packet(2, result))
                with self.assertRaises(ValueError):
                    phone_usb.open_usb(1024, 1)
                self.assertEqual(local.fileno(), -1)

    def test_invalid_headers_truncated_frames_and_malformed_plists(self):
        for response in (
            b"",
            b"partial",
            HEADER.pack(16, 1, 8, 1),
            HEADER.pack(65537, 1, 8, 1),
            HEADER.pack(17, 1, 8, 1) + b"<",
            packet(1, {}, kind=1),
            packet(1, {}, version=0),
            packet(3, {}),
            listing(device())[:-1],
        ):
            with self.subTest(length=len(response)):
                local = self.simulate(response)
                with self.assertRaises(ValueError):
                    phone_usb.open_usb(11434, 1)
                self.assertEqual(local.fileno(), -1)

    def test_handshake_timeout_is_shared_across_fragments_and_errors_are_sanitized(self):
        local = self.simulate(listing(device()))
        with patch("jarvis.phone_usb.time.monotonic", side_effect=[10, 10, 10, 11, 16]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                phone_usb.open_usb(11434, 120)
        self.assertEqual(local.fileno(), -1)
        local = self.simulate(b"")
        self.stream.connect.side_effect = PermissionError("synthetic-private-value")
        with self.assertRaisesRegex(ValueError, "usbmuxd") as err:
            phone_usb.open_usb(11434, 3)
        self.assertNotIn("synthetic-private-value", str(err.exception))
        self.assertEqual(local.fileno(), -1)
