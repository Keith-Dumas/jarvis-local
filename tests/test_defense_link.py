"""Synthetic local link samples. No access to real networking or system commands."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import defense_link as link

_FIELDS = {
    "default_route",
    "link_type",
    "wifi_security",
    "link_changed",
    "rx_bps",
    "tx_bps",
    "errors",
    "drops",
    "interval_s",
}
_COUNTERS = ("rx_bps", "tx_bps", "errors", "drops", "interval_s")
_ROUTE = dict(dst="default", dev="wlanTest", metric=600, gateway="192.0.2.1", flags=[])
_PROFILE = b"/org/freedesktop/NetworkManager/ActiveConnection/"
_ACTIVE = b"802-11-wireless:wlanTest:" + _PROFILE + b"77\n"
_KEY = (
    "/usr/bin/nmcli",
    "-t",
    "--wait",
    "1",
    "-g",
    "802-11-wireless-security.key-mgmt",
    "connection",
    "show",
    "--active",
    "apath",
    "77",
)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(link, "_SYS_NET", self.root))
        self.read = self.enterContext(patch.object(link, "_read"))
        self.now = self.enterContext(patch.object(link.time, "monotonic", return_value=0))
        self.monitor = link.Link()
        self.device = self.root / "wlanTest"
        self.stats = self.device / "statistics"
        self.stats.mkdir(parents=True)
        (self.device / "ifindex").write_text("6\n")
        self.counters(100, 200, 1, 2, 3, 4)

    def counters(self, *values):
        self.assertEqual(len(values), len(link._STATS))
        for field, value in zip(link._STATS, values):
            (self.stats / field).write_text(f"{value}\n")

    def sample(self, at=0, profile=_ACTIVE, key=b"sae\n", route=_ROUTE):
        self.now.return_value = at
        self.read.reset_mock()
        self.read.side_effect = [json.dumps([route]).encode(), profile, key]
        out = self.monitor.sample()
        self.assertEqual(set(out), _FIELDS)
        return out

    def no_deltas(self, sample):
        for key in _COUNTERS:
            self.assertIsNone(sample[key])

    def test_bounded_local_selection_and_no_identifier_in_result(self):
        result = self.sample()
        self.assertTrue(result["default_route"])
        self.assertIsNone(result["link_changed"])
        self.assertEqual(result["link_type"], "wifi")
        self.assertEqual(result["wifi_security"], "sae")
        self.no_deltas(result)
        for secret in ("wlanTest", "192.0.2.1", "ActiveConnection", "77"):
            self.assertNotIn(secret, json.dumps(result))
        for secret in (b"wlanTest", b"192.0.2.1", b"ActiveConnection"):
            self.assertNotIn(secret, repr(self.monitor._previous).encode())
        self.assertEqual(
            [c.args[0] for c in self.read.call_args_list],
            [
                (link._IP, "-j", "-4", "route", "show", "table", "main", "exact", "default"),
                (
                    "/usr/bin/nmcli",
                    "-t",
                    "--wait",
                    "1",
                    "-f",
                    "TYPE,DEVICE,ACTIVE-PATH",
                    "connection",
                    "show",
                    "--active",
                ),
                _KEY,
            ],
        )
        self.assertNotEqual(self.monitor._tag(b"local"), link.Link()._tag(b"local"))

    def test_rates_and_both_direction_deltas(self):
        self.sample()
        self.counters(1600, 500, 2, 4, 5, 7)
        data = self.sample(15)
        self.assertFalse(data["link_changed"])
        self.assertEqual([data[k] for k in _COUNTERS], [100, 20, 3, 5, 15])
        data = self.sample(30)
        self.assertEqual([data[k] for k in _COUNTERS], [0, 0, 0, 0, 15])

    def test_reset_staleness_and_missing_sample(self):
        self.sample()
        self.counters(99, 999, 1, 2, 3, 4)
        self.no_deltas(self.sample(5))
        self.no_deltas(self.sample(5.01))
        self.no_deltas(self.sample(155))
        self.assertEqual(self.sample(170)["rx_bps"], 0)
        self.read.side_effect = [None, None]
        empty = self.monitor.sample()
        self.assertTrue(all(v is None for v in empty.values()))
        self.no_deltas(self.sample(185))

    def test_replaced_link_never_bridges_counters_or_reports_ssid(self):
        self.sample()
        changed = self.sample(15, profile=_ACTIVE.replace(b"77", b"101"))
        self.assertTrue(changed["link_changed"])
        self.no_deltas(changed)
        (self.device / "ifindex").write_text("9")
        changed = self.sample(30, profile=_ACTIVE.replace(b"77", b"101"))
        self.assertTrue(changed["link_changed"])
        self.no_deltas(changed)
        no_metadata = self.sample(45, profile=None)
        self.assertIsNone(no_metadata["link_changed"])
        self.assertIsNone(no_metadata["link_type"])
        self.no_deltas(no_metadata)
        self.assertEqual(self.sample(60, profile=None)["interval_s"], 15)

    def test_partial_counter_failure_stays_unknown(self):
        self.sample()
        (self.stats / "rx_bytes").unlink()
        (self.stats / "rx_errors").write_text("1" * 100)
        (self.stats / "tx_dropped").write_text("-2\n")
        (self.stats / "tx_bytes").write_text("1040\n")
        data = self.sample(20)
        self.assertIsNone(data["errors"])
        self.assertIsNone(data["drops"])
        self.assertIsNone(data["rx_bps"])
        self.assertEqual(data["tx_bps"], 42)
        (self.device / "ifindex").unlink()
        self.no_deltas(self.sample(35))

    def test_main_table_default_preference_and_fallback(self):
        rows = [
            dict(_ROUTE, metric=601, dev="ethTest"),
            _ROUTE,
            dict(_ROUTE, metric=1, dev="deadTest", flags=["linkdown"]),
        ]
        self.read.side_effect = [json.dumps(rows).encode(), _ACTIVE, b"owe"]
        self.assertEqual(self.monitor.sample()["wifi_security"], "owe")
        self.read.side_effect = [b"[]", json.dumps([_ROUTE]).encode(), _ACTIVE, b"sae"]
        self.assertEqual(self.monitor.sample()["wifi_security"], "sae")
        self.assertEqual(self.read.call_args_list[4].args[0][2], "-6")
        self.read.side_effect = [b"[]", b"[]"]
        self.assertFalse(self.monitor.sample()["default_route"])
        self.read.side_effect = [b"[]", None]
        self.assertIsNone(self.monitor.sample()["default_route"])

    def test_no_guess_on_ambiguous_default_or_unavailable_table(self):
        rows = [_ROUTE, dict(_ROUTE, dev="ethTest")]
        for bad in (
            b"?",
            b"null",
            b"false",
            b"[]",
            b"x" * 32769,
            b"[3]",
            b'[{"dst":"invalid"}]',
            b'[{"dst":"default","metric":"2"}]',
        ):
            with self.subTest(bad=bad[:25]):
                self.read.side_effect = [bad, None]
                self.assertIsNone(self.monitor.sample()["default_route"])
        self.read.side_effect = [json.dumps(rows).encode()]
        ambiguous = self.monitor.sample()
        self.assertTrue(ambiguous["default_route"])
        self.assertIsNone(ambiguous["link_type"])
        self.no_deltas(ambiguous)
        for dev in ("../../etc", "/", "-o", "a/b", "", ".", "..", "x" * 16, None, {}):
            with self.subTest(dev=dev):
                self.assertIsNone(self.sample(route=dict(_ROUTE, dev=dev))["link_type"])
                self.assertEqual(self.read.call_count, 1)

    def test_missing_or_ambiguous_profile_blocks_profile_lookup(self):
        for bad in (
            None,
            b"",
            _ACTIVE * 2,
            _ACTIVE.replace(b"77", b"bad"),
            _ACTIVE.replace(b"77", b"-5"),
            _ACTIVE.replace(b"wlanTest", b"other"),
            _ACTIVE.replace(b"77", b"1" * 11),
            b"x" * 17000,
        ):
            out = self.sample(profile=bad)
            self.assertIsNone(out["link_type"])
            self.assertIsNone(out["wifi_security"])
            self.assertEqual(self.read.call_count, 2)

    def test_known_profiles_and_privacy(self):
        for raw, expected in (
            (b"none", "open-or-wep"),
            (b"ieee8021x", "wep"),
            (b"owe", "owe"),
            (b"wpa-psk", "wpa-personal"),
            (b"wpa-eap", "wpa-enterprise"),
            (b"wpa-eap-suite-b-192", "wpa-enterprise"),
            (b"sae", "sae"),
            (b"", None),
            (b"***", None),
            (None, None),
            (b"unsafe\nsae", None),
        ):
            self.assertEqual(self.sample(key=raw)["wifi_security"], expected)
        for raw, expected in (
            (b"802-3-ethernet", "ethernet"),
            (b"wireguard", "vpn"),
            (b"bridge", "other"),
        ):
            out = self.sample(profile=_ACTIVE.replace(b"802-11-wireless", raw))
            self.assertEqual(out["link_type"], expected)
            self.assertIsNone(out["wifi_security"])
            self.assertEqual(self.read.call_count, 2)
