"""Fictional records only. The system journal is never invoked."""

import hmac
import json
import unittest
from unittest.mock import patch

from jarvis import defense_evidence as evidence

_KEY = b"fictional" * 4
_NOW = 1_800_000_000_000_000
_EVENT = "Accepted publickey for Sample from 192.0.2.1 port 52342 ssh2: ED25519 sample"


def record(message=_EVENT, stamp=_NOW, **fields):
    row = {
        "MESSAGE": message,
        "__REALTIME_TIMESTAMP": str(stamp),
        "_UID": "0",
        "_COMM": "sshd",
    }
    return (json.dumps({**row, **fields}) + "\n").encode()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(evidence.defense_signals, "_read"))
        self.enterContext(patch.object(evidence.time, "time_ns", return_value=_NOW * 1000))

    def collect(self, raw, key=_KEY):
        self.read.return_value = raw
        return evidence.collect(key)

    def test_exact_journal_filters_and_only_approved_output(self):
        tag = hmac.digest(_KEY, b"192.0.2.1", "sha256").hex()[:12]
        raw = (
            record()
            + record("Session opened; sign-in already recorded")
            + record(
                "Failed password for invalid user Sample from 192.0.2.1 port 123 ssh2",
                _NOW - 900 * 1_000_000,
                _COMM="sshd-auth",
            )
        )
        result = self.collect(raw)
        self.assertEqual(
            result,
            [
                {
                    "time": _NOW // 1_000_000 - 900,
                    "source": tag,
                    "outcome": "failed",
                    "method": "password",
                    "scope": "other",
                },
                {
                    "time": _NOW // 1_000_000,
                    "source": tag,
                    "outcome": "accepted",
                    "method": "publickey",
                    "scope": "other",
                },
            ],
        )
        self.read.assert_called_once_with(
            (
                "/usr/bin/journalctl",
                "--system",
                "--no-pager",
                "--since=-15min",
                "--until=now",
                "--output=json",
                "--output-fields=MESSAGE,_UID,_COMM",
                "--lines=1001",
                "_UID=0",
                "_COMM=sshd",
                "_COMM=sshd-session",
                "_COMM=sshd-auth",
            )
        )
        for raw_fragment in ("192.0.2.1", "Sample", "52342", "ssh", "ED25519", _KEY.decode()):
            self.assertNotIn(raw_fragment, json.dumps(result))

    def test_canonical_ip_grouping_and_key_rotation(self):
        def tag(origin, key=_KEY):
            message = (
                f"Failed keyboard-interactive/pam for Test from {origin} port 1 ssh2 [preauth]"
            )
            result = self.collect(record(message, _COMM="sshd-session"), key)
            return result[0]["source"]

        self.assertRegex(tag("2001:db8::a"), "^[0-9a-f]{12}$")
        self.assertEqual(tag("2001:db8::a"), tag("2001:0DB8:0:0:0:0:0:000a"))
        self.assertEqual(tag("::ffff:192.0.2.1"), tag("192.0.2.1"))
        self.assertNotEqual(tag("192.0.2.1"), tag("192.0.2.2"))
        self.assertNotEqual(tag("192.0.2.1"), tag("192.0.2.1", b"B" * 32))

    def test_address_scope_and_auth_method_are_categories_only(self):
        for source, scope in (
            ("127.0.0.1", "loopback"),
            ("fe80::1", "link"),
            ("::ffff:10.0.0.1", "private"),
            ("fd00::1", "private"),
            ("192.168.1.99", "private"),
            ("2001:db8::1", "other"),
            ("2001:4860::8", "global"),
        ):
            with self.subTest(scope=scope):
                row = self.collect(
                    record(f"Failed keyboard-interactive/pam for name from {source} port 7 ssh2")
                )[0]
                self.assertEqual(row["scope"], scope)
                self.assertEqual(row["method"], "keyboard-interactive")
                self.assertNotIn(source, json.dumps(row))
        self.assertEqual(
            self.collect(record(_EVENT.replace("publickey", "untrusted.label")))[0]["method"],
            "other",
        )

    def test_invalid_or_ambiguous_source_is_not_attributed(self):
        cases = [
            "Test from 192.0.2.1",
            "Test from 999.0.2.1 port 518 ssh2",
            "Test from example.invalid port 518 ssh2",
            "Test from :: port 1 ssh2",
            "Test from 192.0.2.1 port 65536 ssh2",
            "Test from 255.255.255.255 port 3 ssh2",
            "Test from ff01::1 port 3 ssh2",
            "Test from 192.0.2.1 port 0 ssh2",
            "Test from 192.0.2.1 port 1 ssh2: extra from 192.0.2.2 port 5 ssh2",
            "Test from 192.0.2.1 port 1 ssh2\n" + _EVENT,
            "Test from fe80::1%zone port 1 ssh2",
            "Test from 192.0.2.111 port 12 ssh2BAD",
        ]
        result = self.collect(b"".join(record("Failed password for " + case) for case in cases))
        self.assertEqual(
            result,
            [
                {
                    "time": _NOW // 1_000_000,
                    "outcome": "failed",
                    "source": None,
                    "method": "password",
                    "scope": None,
                }
            ]
            * len(cases),
        )

    def test_excludes_non_signins_and_sorts_by_microseconds(self):
        raw = (
            record("banner\n" + _EVENT)
            + record(_EVENT, _NOW - 50000)
            + record("Failed password for test", _NOW - 300000)
            + record("Accepted login session opened")
        )
        rows = self.collect(raw)
        self.assertEqual([row["outcome"] for row in rows], ["failed", "accepted"])
        self.assertEqual(rows[0]["time"], rows[1]["time"])

    def test_trusted_origin_and_timestamp_required_for_every_row(self):
        updates = [
            {"_COMM": "unrelated"},
            {"_UID": "1000"},
            {"_UID": 0},
            {"_COMM": ["sshd"]},
            {"__REALTIME_TIMESTAMP": None},
            {"__REALTIME_TIMESTAMP": _NOW},
            {"__REALTIME_TIMESTAMP": str(_NOW - 900_000_001)},
            {"__REALTIME_TIMESTAMP": str(_NOW + 1)},
            {"__REALTIME_TIMESTAMP": "-1"},
            {"__REALTIME_TIMESTAMP": "1" * 1024},
            {"MESSAGE": None},
            {"MESSAGE": ["not", "text"]},
        ]
        for update in updates:
            with self.subTest(key=next(iter(update))):
                self.assertIsNone(self.collect(record() + record(**update)))
        for raw in (
            b'{"_UID":"1","_UID":"0"}\n',
            b"{}\n",
            b"null\n",
            b"[]\n",
            b"\n",
            b"not-json\n",
            b"\xff\n",
            b"[" * 2000 + b"]" * 2000 + b"\n",
        ):
            self.assertIsNone(self.collect(record() + raw))

    def test_limits_distinguish_no_visible_events_from_unavailable(self):
        self.assertEqual(self.collect(b""), [])
        self.assertEqual(self.collect(record("not a matching event")), [])
        self.assertEqual(len(self.collect(record() * 1000)), 1000)
        for raw in (None, record()[:-1], record() * 1001, record("x" * 262144)):
            self.assertIsNone(self.collect(raw))

    def test_ambiguous_framing_and_clock_reversal_are_unavailable(self):
        self.assertIsNone(self.collect(record()[:-1] + b"\r" + record()))
        with patch.object(evidence.time, "time_ns", side_effect=[_NOW * 1000, (_NOW - 1) * 1000]):
            self.assertIsNone(self.collect(b""))

    def test_unusable_key_fails_before_local_read(self):
        for key in (None, b"", b"x" * 15, b"x" * 129, "x" * 32, bytearray(32)):
            self.assertIsNone(evidence.collect(key))
        self.read.assert_not_called()
