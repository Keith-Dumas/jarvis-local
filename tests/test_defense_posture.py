"""Synthetic OS counters and in-memory command output. Never query a real firewall."""

import json
import os
import runpy
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import defense_posture as health

_UNKNOWN = dict(
    apparmor_enabled=None,
    ufw_active=None,
    reboot_required=None,
    apt_lists_age_days=None,
    failed_units=None,
    root_used_pct=None,
)
_DAY = 86_400_000_000_000
_NOW = _DAY * 21000


class _Process:
    """Pipe fixture with no external helpers or shell."""

    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self.stack = ExitStack()
        self.stdout = self._pipe(stdout)
        self.stderr = self._pipe(stderr)
        self.returncode = returncode
        self.killed = False

    def _pipe(self, data):
        read, write = os.pipe()
        with os.fdopen(write, "wb") as stream:
            stream.write(data)
        return self.stack.enter_context(os.fdopen(read, "rb"))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stack.close()

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        return self.returncode

    def kill(self):
        self.killed = True


class HostTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.apparmor = root / "flag"
        self.marker = root / "refresh"
        self.debian = root / "debian"
        self.run_dir = root / "run"
        self.run_dir.mkdir()
        for key, value in (
            ("_APPARMOR", self.apparmor),
            ("_APT_STAMP", self.marker),
            ("_DEBIAN", self.debian),
            ("_RUN", self.run_dir),
        ):
            self.enterContext(patch.object(health, key, value))
        self.enterContext(patch.object(health.time, "time_ns", return_value=_NOW))
        self.commands = self.enterContext(patch.object(health.subprocess, "Popen"))
        self.commands.side_effect = FileNotFoundError("private command path")
        self.statvfs = self.enterContext(patch.object(health.os, "statvfs"))
        self.statvfs.side_effect = OSError("private mount path")

    def test_fixed_schema_readings_and_no_details(self):
        self.debian.touch()
        self.apparmor.write_bytes(b"Y\n")
        (self.run_dir / "reboot-required").write_text("secret package")
        self.marker.touch()
        os.utime(self.marker, ns=(_NOW, _NOW - 4 * _DAY - 17))
        self.statvfs.side_effect = None
        self.statvfs.return_value = SimpleNamespace(f_blocks=1000, f_bavail=230, f_bfree=260)
        self.commands.side_effect = [
            _Process(b"Status: active\n\nPrivate rule list, never return me\n"),
            _Process(b"3\n"),
        ]
        result = health.collect()
        self.assertEqual(
            result,
            dict(
                apparmor_enabled=True,
                ufw_active=True,
                reboot_required=True,
                apt_lists_age_days=4,
                failed_units=3,
                root_used_pct=77,
            ),
        )
        self.assertNotIn("Private", json.dumps(result))
        self.assertEqual(self.commands.call_count, 2)
        self.assertEqual(self.commands.call_args_list[0].args[0], ("/usr/sbin/ufw", "status"))
        self.assertEqual(
            self.commands.call_args_list[1].args[0],
            (
                "/usr/bin/systemctl",
                "--system",
                "--no-pager",
                "--no-ask-password",
                "show",
                "--property=NFailedUnits",
                "--value",
            ),
        )
        for call in self.commands.call_args_list:
            self.assertFalse(call.kwargs.get("shell"))
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertNotIn("HOME", call.kwargs["env"])

    def test_unknown_sources_remain_unknown(self):
        self.assertEqual(health.collect(), _UNKNOWN)
        self.assertEqual(self.commands.call_count, 2)

    def test_false_and_zero_are_valid(self):
        self.debian.touch()
        self.apparmor.write_bytes(b"N\n")
        self.marker.touch()
        os.utime(self.marker, ns=(_NOW, _NOW))
        self.statvfs.side_effect = None
        self.statvfs.return_value = SimpleNamespace(f_blocks=12000, f_bavail=12000)
        self.commands.side_effect = [_Process(b"Status: inactive\n"), _Process(b"0\n")]
        result = health.collect()
        for key in ("apparmor_enabled", "ufw_active", "reboot_required"):
            self.assertIs(result[key], False)
        for key in ("apt_lists_age_days", "failed_units", "root_used_pct"):
            self.assertIs(type(result[key]), int)
            self.assertEqual(result[key], 0)

    def test_stubbed_permissions_warning_and_bad_output_are_not_zero(self):
        for stderr, output, code in (
            (b"error", b"Status: inactive", 0),
            (b"", b"Status: active\n", 1),
            (b"", b"Status: active?\n", 0),
            (b"", b"Status: \xff", 0),
            (b"", b"active", 0),
            (b"", b"x" * 65, 0),
        ):
            with self.subTest(label=output[:8]):
                self.commands.side_effect = [_Process(output, stderr, code), PermissionError()]
                self.assertEqual(health.collect(), _UNKNOWN)
        for value in (b"-1", b"1.5", b"1\n2", b" 0", b"2\n\n", b"1000001", b"1" * 80):
            self.commands.side_effect = [PermissionError(), _Process(value)]
            self.assertEqual(health.collect(), _UNKNOWN)

    def test_bounded_reads_and_rejected_commands(self):
        never_finished = _Process(b"Status: active\n", returncode=None)
        self.commands.side_effect = [never_finished, _Process(b"2\n")]
        result = health.collect()
        self.assertTrue(never_finished.killed)
        self.assertIsNone(result["ufw_active"])
        self.assertEqual(result["failed_units"], 2)
        with patch.object(health, "_MAX_OUTPUT", 30):
            self.commands.side_effect = [
                _Process(b"Status: active\n" + b"r" * 34),
                PermissionError(),
            ]
            self.assertEqual(health.collect(), _UNKNOWN)
        self.commands.reset_mock()
        with self.assertRaises(ValueError):
            health._first_line(("/fake-command", "option"))
        self.commands.assert_not_called()

    def test_invalid_file_states_and_no_following_links(self):
        self.debian.touch()
        self.apparmor.write_bytes(b"YES\n")
        self.marker.touch()
        os.utime(self.marker, ns=(_NOW, _NOW + 1))
        (self.run_dir / "reboot-required").mkdir()
        self.statvfs.side_effect = None
        self.statvfs.return_value = SimpleNamespace(f_blocks=1, f_bavail=2)
        self.assertEqual(health.collect(), _UNKNOWN)
        self.marker.unlink()
        self.marker.symlink_to(self.debian)
        self.apparmor.unlink()
        self.debian.write_bytes(b"Y\n")
        self.apparmor.symlink_to(self.debian)
        self.statvfs.return_value = SimpleNamespace(f_blocks=0, f_bavail=0)
        self.assertEqual(health.collect(), _UNKNOWN)
        with patch.object(Path, "lstat", side_effect=PermissionError()):
            self.assertEqual(health.collect(), _UNKNOWN)

    def test_exact_validation_of_untrusted_worker_response(self):
        for value in (
            None,
            {},
            list(_UNKNOWN),
            dict(_UNKNOWN, path="secret"),
            {k: v for k, v in _UNKNOWN.items() if k != "ufw_active"},
        ):
            with self.assertRaisesRegex(ValueError, "^Invalid device health indicators"):
                health.validate(value)
        for key in _UNKNOWN:
            wrong = [0, 1] if key in health._FLAGS else [True, False, -1, health._LIMITS[key] + 1]
            for bad in [*wrong, {}, [], 0.0, "private", float("nan")]:
                with self.subTest(key=key, kind=type(bad)):
                    with self.assertRaisesRegex(ValueError, "^Invalid device health indicators"):
                        health.validate({**_UNKNOWN, key: bad})
        edge = {**_UNKNOWN, **health._LIMITS}
        clean = health.validate(edge)
        self.assertEqual(clean, edge)
        self.assertIsNot(clean, edge)

    def test_standalone_helper_can_load_without_package(self):
        standalone = runpy.run_path(health.__file__)
        self.assertEqual(standalone["validate"](_UNKNOWN), _UNKNOWN)
        self.commands.assert_not_called()
