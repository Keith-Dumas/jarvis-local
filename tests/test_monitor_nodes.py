"""Temporary fake host and real isolated worker. Never connects to an SSH server."""

import base64
import json
import os
import runpy
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_quick_pc import HOST_KEY, SAMPLE

from jarvis import compute_nodes as nodes
from jarvis import monitor_nodes as monitor
from jarvis import quick_pc

PROJECT = Path(__file__).resolve().parents[1]
setup = runpy.run_path(str(PROJECT / "scripts/monitor_setup.py"))["run"]
apply = runpy.run_path(str(PROJECT / "deploy/monitor/install.py"))["apply"]
original_run = subprocess.run
SOURCE, IP, ROUTE = "192.168.20.5", "192.168.20.7", "192.168.20.8"


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").is_file(), "Requires local ssh-keygen")
class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home, self.remote = root / "hub", root / "pc"
        self.registry = nodes.Registry(SimpleNamespace(home=self.home))
        self.compute = self.registry.root / "devices/cedar"
        self.compute.mkdir(parents=True)
        self.monitor = monitor.folder(self.home, "cedar")
        self.worker = self.remote / ".local/share/jarvis-monitor"
        self.permit = self.worker.parent / "jarvis-compute/permit.json"
        self.permit.parent.mkdir(parents=True)
        self.keys = self.remote / ".ssh/authorized_keys"
        self.keys.parent.mkdir()
        self.keys.write_bytes(b"# original owner key\n")
        self.expiry = int(time.time()) + 3600
        grant = dict(profiles=["compression"], expires=self.expiry, token="ad" * 32)
        self.permit.write_text(json.dumps(grant))
        for file in ("key", "key.pub"):
            (self.compute / file).write_text("test")
        (self.compute / "known_hosts").write_text(f"{IP} {HOST_KEY}\n")
        target = "helper@" + IP
        doc = dict(
            id="cedar",
            label="Workshop",
            target=target,
            quick_pin=quick_pc.fingerprint(HOST_KEY),
            quick_key=quick_pc._identity(self.compute),
            **grant,
        )
        (self.compute / "device.json").write_text(json.dumps(doc))
        (self.home / "ssh-routes.json").write_text(json.dumps({target: ROUTE}))
        self.item = self.registry._read("cedar")
        self.master = root / "session"
        sock = self.enterContext(socket.socket(socket.AF_UNIX))
        sock.bind(str(self.master))
        self.enterContext(
            patch.dict(
                os.environ, SSH_CONNECTION=f"{SOURCE} 9999 {ROUTE} 22", SSH_ORIGINAL_COMMAND=""
            )
        )
        self.enterContext(patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name="helper")))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.wire = self.enterContext(patch.object(nodes, "_wire", side_effect=self.probe))
        self.lose_reply = False
        self.host_key = HOST_KEY

    def transport(self, args, **kwargs):
        if args[0] == "/usr/bin/ssh-keygen":
            return original_run(args, **kwargs)
        self.assertEqual(args[0], "/usr/bin/ssh")
        self.assertIn("-oHostKeyAlias=" + IP, args)
        self.assertIn("-oHostName=" + ROUTE, args)
        self.assertIn("-oProxyCommand=/bin/false", args)
        self.assertIn(str(self.master), args)
        data = json.loads(kwargs["input"])
        self.assertNotIn(monitor.read(self.home, "cedar")["token"], str(data))
        self.assertNotIn("ad" * 32, str(data))
        if "sensor" in data:
            source = "def snapshot(): return " + repr(dict(SAMPLE, drives=[]))
            data["sensor"] = base64.b64encode(source.encode()).decode()
        with patch.object(Path, "read_text", return_value=self.host_key):
            apply(self.remote, data)
        if self.lose_reply:
            raise TimeoutError
        return SimpleNamespace(stdout=b"ok\n", returncode=0)

    def worker_run(self, raw):
        return original_run(
            ["/usr/bin/python3", "-I", "-B", str(self.worker / "worker.py")],
            input=raw,
            capture_output=True,
            timeout=5,
        )

    def probe(self, args, request, cancel, timeout, expires):
        self.assertNotIn("-S", args)
        self.assertIn("-oControlPath=none", args)
        self.assertIn(str(self.monitor / "key"), args)
        self.assertNotIn(str(self.compute / "key"), args)
        self.assertIn("-oHostKeyAlias=" + IP, args)
        self.assertGreater(expires, self.expiry)
        reply = self.worker_run(request)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        return reply.stdout

    def action(self, action="install"):
        setup(self.home, "cedar", action, self.master, SOURCE)

    def test_install_retry_and_remove_preserve_jobs(self):
        original = self.keys.read_bytes()
        paired = self.permit.read_bytes()
        self.action()
        new = self.keys.read_bytes()
        self.assertIn(b'restrict,from="192.168.20.5",expiry-time="', new)
        self.assertIn(
            b'command="/usr/bin/python3 -I -B .local/share/jarvis-monitor/worker.py"', new
        )
        self.assertNotIn("ad" * 32, new.decode())
        self.assertEqual(self.permit.read_bytes(), paired)
        self.action()
        self.assertEqual(new, self.keys.read_bytes())
        self.action("check")
        self.assertEqual(len(list(self.worker.parent.glob("*.before-install"))), 1)
        self.assertGreater(monitor.registration(self.home, self.item)[1], self.expiry)
        self.action("revoke")
        self.action("revoke")
        self.assertEqual(self.keys.read_bytes(), original)
        self.assertEqual(self.permit.read_bytes(), paired)
        self.assertFalse(self.monitor.exists())
        self.assertFalse(self.worker.exists())

    def test_monitor_expiry_independent_from_compute(self):
        self.action()
        reg = monitor.registration(self.home, self.item)
        with patch.object(time, "time", return_value=self.expiry + 60):
            self.assertEqual(monitor.registration(self.home, self.item), reg)
            self.action("check")
            with self.assertRaises(ValueError):
                nodes.grant(
                    self.registry.root, self.item, self.registry._read("cedar", with_stamp=True)[1]
                )
            with self.assertRaises(ValueError):
                self.action()
            self.registry.enable("cedar", False)
            paused = self.registry._read("cedar")
            rev, _ = monitor.registration(self.home, paused)
            self.wire.reset_mock()
            with self.assertRaises(ValueError):
                monitor.snapshot(self.home, paused, rev, threading.Event())
            self.wire.assert_not_called()
        with patch.object(time, "time", return_value=reg[1]):
            self.assertIsNone(monitor.registration(self.home, paused))

    def test_reject_commands_extensions_and_replaced_grants(self):
        self.action()
        raw = self.wire.call_args.args[1]
        doc = json.loads(raw)
        for packet in [
            dict(doc, type="offline_trial"),
            dict(doc, token="ad" * 32),
            dict(doc, path="/private"),
            [doc],
        ]:
            result = self.worker_run(json.dumps(packet).encode())
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
        with patch.dict(os.environ, SSH_ORIGINAL_COMMAND="pwd"):
            self.assertNotEqual(self.worker_run(raw).returncode, 0)
        self.permit.write_text("{}")
        self.assertNotEqual(self.worker_run(raw).returncode, 0)
        (self.compute / "device.json").unlink()
        self.assertIsNone(monitor.registration(self.home, self.item))
        self.action("revoke")
        self.assertFalse(self.worker.exists())

    def test_recovery_after_interrupted_install_and_revoke(self):
        self.lose_reply = True
        with self.assertRaises(TimeoutError):
            self.action()
        self.assertIsNone(monitor.registration(self.home, self.item))
        self.lose_reply = False
        self.action()
        self.assertEqual(self.keys.read_bytes().count(b"jarvis-monitor\n"), 1)
        self.lose_reply = True
        with self.assertRaises(TimeoutError):
            self.action("revoke")
        self.assertIsNone(monitor.registration(self.home, self.item))
        self.lose_reply = False
        self.action("revoke")
        self.assertFalse(self.monitor.exists())

    def test_wrong_socket_identity_or_pin_cannot_enroll(self):
        for field in (f"{SOURCE} 1 {IP} 22", f"{IP} 1 {ROUTE} 22"):
            with patch.dict(os.environ, SSH_CONNECTION=field), self.assertRaises(ValueError):
                self.action()
        self.host_key = "different"
        with self.assertRaises(ValueError):
            self.action()
        self.host_key = HOST_KEY
        with (
            patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name="other")),
            self.assertRaises(ValueError),
        ):
            self.action()
        self.assertFalse(self.worker.exists())
        self.master.chmod(0o770)
        with self.assertRaises(ValueError):
            self.action()
        self.assertEqual(self.keys.read_bytes(), b"# original owner key\n")

    def test_rotations_stale_results_and_invalid_sensor_data(self):
        self.action()
        reg = monitor.registration(self.home, self.item)
        with (
            patch.object(nodes, "_wire", return_value=b'{"telemetry": {"chat": "private"}}'),
            self.assertRaises(ValueError),
        ):
            self.action("check")

        def pause(*args):
            self.registry.enable("cedar", False)
            return json.dumps({"telemetry": SAMPLE}).encode()

        self.wire.side_effect = pause
        with self.assertRaises(ValueError):
            self.action("check")
        self.registry.enable("cedar", True)
        self.assertNotEqual(monitor.registration(self.home, self.item), reg)
        (self.compute / "key").write_text("replaced")
        self.assertIsNone(monitor.registration(self.home, self.item))
