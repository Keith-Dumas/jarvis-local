"""Enrollment against a disposable home and fake SSH peer. No real keys or network used."""

import base64
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_nodes

PROJECT = Path(__file__).resolve().parents[1]


def helper(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


enroll = helper("enroll_compute", "deploy/compute/enroll.py")
cli = helper("setup_compute", "scripts/compute_hub.py")


class SetupTests(unittest.TestCase):
    def setUp(self):
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = base / "remote"
        self.auth = self.home / ".ssh/authorized_keys"
        self.auth.parent.mkdir(parents=True)
        self.previous = b"existing ssh identity\n"
        self.auth.write_bytes(self.previous)
        self.worker = self.home / ".local/share/jarvis-compute"
        self.reg = compute_nodes.Registry(SimpleNamespace(home=base / "host"))
        self.args = SimpleNamespace(
            name="node1",
            target="me@192.168.0.5",
            days=3,
            label="PC 1",
            gpu_copy=True,
            randomx_binary=None,
        )
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

        def remote(home, target, config):
            self.assertEqual((home, target), (self.reg.root.parent, self.args.target))
            enroll.apply(self.home, config)

        self.enterContext(patch.object(cli, "remote", side_effect=remote))

        def key(args, **kwargs):
            self.assertEqual(args[0], "/usr/bin/ssh-keygen")
            path = Path(args[-1])
            path.write_text("test only")
            path.with_suffix(".pub").write_text("ssh-ed25519 " + "A" * 68)

        self.enterContext(patch.object(cli.subprocess, "run", side_effect=key))
        self.enterContext(
            patch.object(cli.nodes, "exchange", return_value=({"telemetry": {}}, 1, 2))
        )
        self.enterContext(patch.object(cli.compute_metrics, "normalize", return_value={}))

    def test_reject_reserved_address_before_creating_keys_or_contacting_worker(self):
        home = self.reg.root.parent
        home.mkdir(mode=0o700)
        (home / "ssh-routes.json").write_text(json.dumps({self.args.target: "192.168.0.9"}))
        for target in (self.args.target, "me@192.168.0.9", "other@192.168.0.9"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                cli.add(self.reg, SimpleNamespace(**(vars(self.args) | dict(target=target))))
        cli.subprocess.run.assert_not_called()
        cli.remote.assert_not_called()
        self.assertFalse(self.reg.root.exists())

    def test_enroll_pause_and_revoke_preserve_other_keys(self):
        cli.add(self.reg, self.args)
        local = self.reg.root / "devices" / "node1"
        item = self.reg._read("node1")
        self.assertTrue(item["enabled"])
        self.assertEqual(item["profiles"], ["compression", "gpu-copy"])
        self.assertNotIn("token", item)
        self.assertTrue(
            self.auth.read_bytes().startswith(self.previous + b'restrict,expiry-time="')
        )
        self.assertIn(
            b'command="/usr/bin/python3 -I .local/share/jarvis-compute/worker.py"',
            self.auth.read_bytes(),
        )
        (backup,) = self.auth.parent.glob("authorized_keys.before-compute-*")
        self.assertEqual(backup.read_bytes(), self.previous)
        self.assertFalse((self.worker / "xmrig").exists())
        self.assertEqual((self.worker / "gpu_copy.py").stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads((self.worker / "permit.json").read_text()),
            cli.payload(local, "add")["permit"],
        )
        with self.assertRaises(ValueError):
            cli.add(self.reg, self.args)
        with self.auth.open("ab") as out:
            out.write(b"later identity\n")
        self.reg.enable("node1", False)
        cli.remove(self.reg, "node1")
        self.assertFalse(self.worker.exists())
        self.assertFalse(local.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous + b"later identity\n")

    def test_removing_device_preserves_separate_pool_record_for_revocation(self):
        pool = self.reg.root / "pool"
        pool.mkdir(mode=0o700, parents=True)
        for name in ("node1.json", ".node1.pending"):
            path = pool / name
            path.touch(mode=0o600)
            with self.assertRaisesRegex(ValueError, "disable node1"):
                cli.remove(self.reg, "node1")
            path.unlink()

    def test_wrong_permit_cannot_revoke_another_worker(self):
        cli.add(self.reg, self.args)
        original = self.auth.read_bytes()
        request = cli.payload(self.reg.root / "devices/node1", "remove")
        request["permit"]["token"] = "b" * 64
        with self.assertRaises(ValueError):
            enroll.apply(self.home, request)
        self.assertEqual(self.auth.read_bytes(), original)
        self.assertTrue((self.worker / "permit.json").exists())

    def test_no_install_for_unrecognized_or_unsafe_filenames(self):
        request = dict(
            action="add",
            permit=dict(token="a" * 64, profiles=["compression"], expires=int(time.time()) + 500),
            key="ssh-ed25519 " + "A" * 68,
            files={"worker.py": base64.b64encode(b"pass").decode(), "../target": "eA=="},
        )
        with self.assertRaises(ValueError):
            enroll.apply(self.home, request)
        self.assertFalse(self.worker.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous)

    def test_host_enrollment_denies_wrong_binary_and_injected_target(self):
        for update in [
            dict(randomx_binary=self.auth),
            dict(target="malformed"),
            dict(name="../../node1"),
            dict(days=90),
        ]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                cli.add(self.reg, SimpleNamespace(**(vars(self.args) | update)))
        self.assertFalse(self.worker.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous)

    def test_symlink_is_rejected(self):
        original = self.auth.rename(self.auth.with_suffix(".before"))
        self.auth.symlink_to(original)
        with self.assertRaises(ValueError):
            cli.add(self.reg, self.args)
        self.assertFalse(self.worker.exists())
        self.assertEqual(original.read_bytes(), self.previous)
        self.assertFalse(self.reg._read("node1")["enabled"])
