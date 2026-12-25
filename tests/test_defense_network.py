"""Simulate every network query and action. No command runs on the test host."""

import subprocess
import unittest
from unittest.mock import patch

from jarvis import defense_network as network

QUERY = ("/usr/bin/nmcli", "-t", "--wait", "1")
STATUS = (*QUERY, "networking")
PERMISSIONS = (*QUERY, "-f", "PERMISSION,VALUE", "general", "permissions")
SWITCH = ("/usr/bin/nmcli", "-t", "--wait", "3", "networking")
KEY = b"org.freedesktop.NetworkManager.enable-disable-network:"
GRANTED = KEY + b"yes\n"
ON = b"enabled\n"
OFF = b"disabled\n"


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch.object(network.subprocess, "run"))

    def responses(self, *values):
        self.run.reset_mock()
        self.run.side_effect = [
            subprocess.CompletedProcess((), 0, item, b"") if isinstance(item, bytes) else item
            for item in values
        ]

    def commands(self):
        return [call.args[0] for call in self.run.call_args_list]

    def test_state_read_only_and_grant_must_be_exact(self):
        self.responses(ON, b"other:no\n" + GRANTED + b"another:auth\n")
        self.assertEqual(network.status(), {"enabled": True, "permitted": True})
        self.assertEqual(self.commands(), [STATUS, PERMISSIONS])
        for grant in (
            KEY + b"auth",
            KEY + b"no",
            KEY + b"yes:extra",
            GRANTED + KEY + b"no",
            GRANTED * 2,
            b"extra." + GRANTED,
            b"other:yes",
            b"x" * 8192 + b"\n" + GRANTED,
            PermissionError("sensitive diagnostic"),
        ):
            with self.subTest(grant=type(grant).__name__):
                self.responses(OFF, grant, OFF, grant)
                self.assertEqual(network.status(), {"enabled": False, "permitted": False})
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    network.set_enabled(True)
                self.assertEqual(self.commands(), [STATUS, PERMISSIONS] * 2)

    def test_missing_or_ambiguous_state_cannot_trigger_a_change(self):
        for error in (
            FileNotFoundError(),
            subprocess.TimeoutExpired(STATUS, 1),
            subprocess.CompletedProcess((), 0, ON, b"warning"),
            subprocess.CompletedProcess((), 1, ON, b""),
            b"",
            b"unknown",
            b"enabled\ndisabled",
            b"enabled\nextra",
            b"\xff",
        ):
            with self.subTest(error=type(error).__name__):
                self.responses(error, error)
                self.assertEqual(network.status(), {"enabled": None, "permitted": False})
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    network.set_enabled(False)
                self.assertEqual(self.commands(), [STATUS, STATUS])

    def test_boolean_only_and_concurrent_request_rejected(self):
        for value in (0, 1, None, "on", "off", "status", {}, []):
            with self.assertRaises(ValueError):
                network.set_enabled(value)
        with network._LOCK, self.assertRaisesRegex(ValueError, "already"):
            network.set_enabled(False)
        self.run.assert_not_called()

    def test_exact_isolation_and_restore_with_verified_result(self):
        for desired, before, after, action in ((False, ON, OFF, "off"), (True, OFF, ON, "on")):
            self.responses(before, GRANTED, b"", after, GRANTED)
            self.assertEqual(network.set_enabled(desired), {"enabled": desired, "permitted": True})
            self.assertEqual(
                self.commands(), [STATUS, PERMISSIONS, (*SWITCH, action), STATUS, PERMISSIONS]
            )
            for call in self.run.call_args_list:
                self.assertIs(call.kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(call.kwargs["env"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                self.assertFalse(call.kwargs.get("shell"))
                self.assertGreater(call.kwargs["timeout"], 0)
                self.assertLessEqual(call.kwargs["timeout"], 4)

    def test_no_op_when_already_at_desired_state(self):
        self.responses(OFF, GRANTED)
        self.assertEqual(network.set_enabled(False), {"enabled": False, "permitted": True})
        self.assertEqual(self.commands(), [STATUS, PERMISSIONS])

    def test_failed_switch_or_unverified_state_never_retries_or_leaks_output(self):
        for outcome, after in (
            (subprocess.TimeoutExpired(SWITCH, 4), OFF),
            (subprocess.CompletedProcess((), 1, b"", b"private details"), ON),
            (b"", ON),
            (b"", b"unknown"),
        ):
            self.responses(ON, GRANTED, outcome, after, GRANTED)
            with self.assertRaisesRegex(ValueError, "unconfirmed") as exc:
                network.set_enabled(False)
            self.assertNotIn("private", str(exc.exception))
            self.assertEqual(self.commands()[:4], [STATUS, PERMISSIONS, (*SWITCH, "off"), STATUS])
            self.assertTrue(all(args == PERMISSIONS for args in self.commands()[4:]))
