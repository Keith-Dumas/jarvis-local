"""Exercise the defensive inventory against synthetic CSVs and temporary homes only."""

import copy
import fcntl
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import protection_store as store

_MAC = "02:12:34:56:78:9A"
_SAMPLE = f'\ufeffDevice name,MAC Address,IP\r\n"Printer, office",{_MAC},192.0.2.15\r\n'
_OTHER = "MAC;Alias\n02-a0-00-00-00-01;Bedroom"
_OTHER_KEY = "02A000000001"


def accept(state, csv):
    result = store.preview(state, csv)
    store.revise(state, result["revision"])
    state["devices"] = result["devices"]
    return result


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.state = store._initial()

    def test_preview_is_read_only_and_discards_raw_identifiers(self):
        original = copy.deepcopy(self.state)
        with patch.object(store.time, "time", return_value=100):
            result = store.preview(self.state, _SAMPLE)
        self.assertEqual(self.state, original)
        self.assertEqual(result["revision"], 0)
        self.assertEqual(result["added"], 1)
        (row,) = result["devices"]
        self.assertRegex(row["key"], "^[0-9a-f]{64}$")
        self.assertEqual(
            row,
            dict(
                key=row["key"],
                name="Printer, office",
                suffix="78:9A",
                known=False,
                listed=True,
                last_seen=100,
            ),
        )
        for private in (_MAC, "192.0.2.15", self.state["secret"]):
            self.assertNotIn(private, json.dumps(result))
        other = store.preview(store._initial(), _SAMPLE)
        self.assertNotEqual(row["key"], other["devices"][0]["key"])

    def test_duplicates_are_canonicalized_and_never_identified_by_alias_or_suffix(self):
        result = accept(
            self.state,
            f"MAC\tName\n{_MAC}\tPrinter\n02123456789a\tPrinter\n"
            "0212.3456.789a\tPrinter\n02-12-34-56-78-9A\tPrinter",
        )
        self.assertEqual(result["added"], 1)
        (item,) = result["devices"]
        store.recognize(self.state, 1, item["key"], True)
        result = accept(
            self.state,
            "Hardware Address,Name\n02-12-34-56-78-9a,Renamed\n06-12-34-56-78-9a,Renamed",
        )
        self.assertEqual(result["added"], 1)
        self.assertEqual([d["known"] for d in result["devices"]], [True, False])

    def test_aliases_do_not_leak_identifiers(self):
        for alias in (
            _MAC,
            "02123456789A",
            "02-12-34-56-78-9A",
            "0212.3456.789A",
            "０２１２．３４５６．７８９Ａ",
            "02 12 34 56 78 9A",
            "192.0.2.1",
            "2001:db8::4",
            "2001:0db8:0000:0000:0000:0000:0000:0004",
            "u@example.invalid",
            "https://example.invalid/test",
        ):
            with self.subTest(alias=alias):
                result = store.preview(self.state, f"Client MAC,Alias\n{_MAC},Client {alias}")
                self.assertEqual(result["devices"][0]["name"], "Unnamed device")

    def test_control_characters_and_excessively_long_names(self):
        name = "Study\u202e\t desk " + "z" * 300
        result = store.preview(self.state, f"MAC,Host name\n{_MAC},{name}")
        self.assertEqual(result["devices"][0]["name"], "Study desk " + "z" * 49)
        name = "z" * 59 + " lab"
        accept(self.state, f"MAC,Host name\n{_MAC},{name}")
        self.assertEqual(self.state["devices"][0]["name"], "z" * 59)
        store._validate(self.state)
        result = store.preview(self.state, f"MAC,Alias\n{_MAC}," + "z" * 1025)
        self.assertEqual(result["devices"][0]["name"], "Unnamed device")

    def test_absence_and_return_preserve_recognition_until_explicitly_unmarked(self):
        with patch.object(store.time, "time", return_value=100):
            (row,) = accept(self.state, _SAMPLE)["devices"]
        store.recognize(self.state, 1, row["key"], True)
        for missing in (1, 0):
            result = accept(self.state, _OTHER)
            self.assertEqual(result["missing"], missing)
            previous = result["devices"][1]
            self.assertFalse(previous["listed"])
            self.assertEqual(previous["last_seen"], 100)
        result = accept(self.state, _SAMPLE)
        self.assertEqual((result["returned"], result["missing"], result["added"]), (1, 1, 0))
        self.assertTrue(result["devices"][0]["known"])
        store.recognize(self.state, self.state["revision"], row["key"], False)
        self.assertFalse(self.state["devices"][0]["known"])
        # Only one snapshot of unrecognized departures is retained.
        self.assertEqual(len(accept(self.state, _SAMPLE)["devices"]), 1)

    def test_invalid_recognition_and_stale_revision_are_atomic(self):
        (row,) = accept(self.state, _SAMPLE)["devices"]
        before = copy.deepcopy(self.state)
        for revision, key, known in (
            (0, row["key"], True),
            (2, row["key"], True),
            (True, row["key"], True),
            ("1", row["key"], True),
            (1, row["key"], 1),
            (1, {}, False),
            (1, "0" * 64, True),
        ):
            with self.subTest(revision=revision, known=known), self.assertRaises(ValueError):
                store.recognize(self.state, revision, key, known)
            self.assertEqual(self.state, before)

    def test_invalid_csv_returns_uniform_error_without_echoing_input_or_partial_results(self):
        initial = copy.deepcopy(self.state)
        invalid = [
            None,
            [],
            b"MAC",
            "",
            "MAC\n",
            "IP\n192.0.2.1",
            "MAC,MAC Address\n",
            "MAC\n" + _MAC + ",surplus",
            _SAMPLE + "bad,notamactoken,secret",
            "MAC,Alias\n" + _MAC + ',"unfinished',
            "MAC\n" + _MAC + "\x00",
            "MAC\n000000000000",
            "MAC\nFFFFFFFFFFFF",
            "MAC\n01123456789A",
            "MAC\n02:11:22:33:44",
            _SAMPLE + "\ud800",
            "MAC," + "a," * 80 + "b\n" + _MAC + "," * 81,
            _SAMPLE + "\n" * 512,
            "MAC\n" + "x" * 262145,
            "MAC,Alias\n" + _MAC + "," + "€" * 90_000,
            "MAC\n" + "\n".join(f"02{n:010X}" for n in range(257)),
        ]
        for i, raw in enumerate(invalid):
            with self.subTest(case=i), self.assertRaises(ValueError) as caught:
                store.preview(self.state, raw)
            self.assertEqual(str(caught.exception), store._INVALID)
            self.assertEqual(self.state, initial)

    def test_inventory_limit_preserves_previous_snapshot(self):
        for base in (0, 256):
            csv = "MAC\n" + "\n".join(f"02{n:010X}" for n in range(base, base + 256))
            accept(self.state, csv)
            for row in self.state["devices"]:
                row["known"] = True
        self.assertEqual(len(self.state["devices"]), 512)
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            store.preview(self.state, _OTHER)
        self.assertEqual(self.state, before)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = store.Store(self.home)
        self.path = self.store.root / store.FILE

    def test_private_persistence_bounded_events_and_safe_preview(self):
        self.assertFalse(self.store.root.exists())
        data = copy.deepcopy(self.store.data)
        accept(data, _OTHER)
        for _ in range(70):
            store.add_event(data, "new_devices")
        with self.assertRaises(ValueError):
            store.add_event(data, "unknown")
        self.assertEqual([e["id"] for e in data["events"]], list(range(70, 6, -1)))
        self.store.commit(data)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        recovered = store.Store(self.home)
        self.assertFalse(recovered.error)
        self.assertEqual(recovered.data, data)
        self.assertNotIn(_OTHER_KEY, self.path.read_text().replace("-", "").upper())
        self.assertEqual(store.preview(recovered.data, _OTHER)["added"], 0)

    def test_reject_invalid_updates_without_overwriting_saved_state(self):
        self.store.commit(self.store.data)
        before = self.path.read_bytes()
        event = dict(id=1, time=100, code="new_devices")
        devices = store.preview(self.store.data, _SAMPLE)["devices"]
        for changes in (
            {"version": True},
            {"version": 1.0},
            {"watch": 1},
            {"unknown": 1},
            {"seen": 1},
            {"raised": ["bad"]},
            {"raised": ["disk", "disk"]},
            {"checklist": {"arbitrary": 3}},
            {"devices": [{}]},
            {"devices": devices * 2},
            {"secret": "invalid"},
            {"revision": -1},
            {"events": [{"id": 1}]},
            {"seq": 1, "events": [event, event]},
            {"seq": 0, "events": [event]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                store.Store(self.home).commit({**self.store.data, **changes})
            self.assertEqual(self.path.read_bytes(), before)

    def test_failed_replace_or_write_leaves_only_the_original(self):
        self.store.commit(self.store.data)
        before = self.path.read_bytes()
        for method in ("replace", "fsync"):
            writer = store.Store(self.home)
            with (
                patch.object(os, method, side_effect=OSError("sensitive")),
                self.assertRaises(ValueError) as caught,
            ):
                writer.commit(dict(writer.data, watch=True))
            self.assertTrue(writer.error)
            self.assertNotIn("sensitive", str(caught.exception))
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_stale_writer_cannot_replace_another_snapshot(self):
        stale = store.Store(self.home)
        self.store.commit(self.store.data)
        with self.assertRaises(ValueError):
            stale.commit(stale.data)
        concurrent = store.Store(self.home)
        self.store.commit(dict(self.store.data, watch=True))
        with self.assertRaises(ValueError):
            concurrent.commit(concurrent.data)
        self.assertEqual(store.Store(self.home).data, self.store.data)

    def test_transient_action_audit_lock_does_not_suspend_monitoring(self):
        self.store.commit(self.store.data)
        with store._directory(self.store.root) as locked:
            fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(
                store.time, "sleep", side_effect=lambda _: fcntl.flock(locked, fcntl.LOCK_UN)
            ) as wait:
                self.store.commit(dict(self.store.data, watch=True))
        wait.assert_called_once()
        self.assertFalse(self.store.error)
        self.assertTrue(store.Store(self.home).data["watch"])

    def test_persistent_lock_is_bounded_and_never_overwrites(self):
        self.store.commit(self.store.data)
        before = self.path.read_bytes()
        with store._directory(self.store.root) as locked:
            fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(store.time, "sleep") as wait, self.assertRaises(ValueError):
                self.store.commit(dict(self.store.data, watch=True))
        self.assertLess(sum(c.args[0] for c in wait.call_args_list), 0.2)
        self.assertTrue(self.store.error)
        self.assertEqual(self.path.read_bytes(), before)

    def test_duplicate_fields_fail_closed_and_preserve_original(self):
        self.store.commit(self.store.data)
        duplicate = self.path.read_bytes()[:-1] + b',"watch":true}'
        self.path.write_bytes(duplicate)
        self.assert_unsafe()
        self.assertEqual(self.path.read_bytes(), duplicate)

    def test_temp_file_collision_does_not_remove_an_existing_file(self):
        self.store.commit(self.store.data)
        before = self.path.read_bytes()
        sibling = self.path.parent / (".protection-" + "a" * 32)
        sibling.write_bytes(b"already here")
        with patch.object(store.secrets, "token_hex", side_effect=lambda n: "a" * (2 * n)):
            with self.assertRaises(ValueError):
                self.store.commit(dict(self.store.data, watch=True))
        self.assertEqual(sibling.read_bytes(), b"already here")
        self.assertEqual(self.path.read_bytes(), before)

    def assert_unsafe(self):
        writer = store.Store(self.home)
        self.assertTrue(writer.error)
        with self.assertRaises(ValueError):
            writer.commit(self.store.data)

    def test_existing_unrelated_or_corrupt_files_are_never_replaced(self):
        self.store.root.mkdir(mode=0o700)
        other = self.store.root / "keep"
        other.write_text("existing")
        for content in (b"", b"unrelated", b"{}", b"\xff", b"x" * (512 * 1024 + 1)):
            self.path.write_bytes(content)
            self.path.chmod(0o600)
            self.assert_unsafe()
            self.assertEqual(self.path.read_bytes(), content)
        self.assertEqual(other.read_text(), "existing")

    def test_suspicious_permissions_hardlinks_and_symlinks(self):
        self.store.commit(self.store.data)
        before = self.path.read_bytes()
        self.store.root.chmod(0o755)
        self.assert_unsafe()
        self.store.root.chmod(0o700)
        self.path.chmod(0o644)
        self.assert_unsafe()
        self.path.chmod(0o600)
        other = self.home / "keep"
        other.hardlink_to(self.path)
        self.assert_unsafe()
        self.path.unlink()
        self.path.symlink_to(other)
        self.assert_unsafe()
        self.assertEqual(other.read_bytes(), before)
        self.assertTrue(self.path.is_symlink())

    def test_changed_directory_or_intermediate_symlink_cannot_redirect_writes(self):
        target = self.home / "elsewhere"
        target.mkdir(mode=0o700)
        self.store.root.symlink_to(target, target_is_directory=True)
        self.assert_unsafe()
        with self.assertRaises(ValueError):
            self.store.commit(self.store.data)
        nested = store.Store(self.store.root)
        with self.assertRaises(ValueError):
            nested.commit(nested.data)
        self.assertEqual(list(target.iterdir()), [])
