"""Pool permission provisioning on disposable files with a simulated SSH boundary."""

import base64
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_nodes, compute_pool

PROJECT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("compute_pool_setup", "scripts/compute_pool_setup.py")
installer = load("compute_pool_install", "deploy/compute/pool_install.py")


class PoolSetupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = base / "worker"
        self.remote = self.home / ".local/share/jarvis-compute"
        (self.remote / "run").mkdir(parents=True)
        self.auth = self.home / ".ssh/authorized_keys"
        self.auth.parent.mkdir()
        self.auth.write_bytes(b"existing access\n")
        self.worker = self.remote / "worker.py"
        self.original = b"# synthetic original\n"
        self.worker.write_bytes(self.original)
        self.enterContext(
            patch.object(installer, "ORIGINAL", hashlib.sha256(self.original).hexdigest())
        )
        self.backup = self.remote / "worker.py.before-pool"
        self.helper = self.remote / "pool_session.py"
        self.base_permit = self.remote / "permit.json"
        self.extra = self.remote / "pool-permit.json"
        self.registry = compute_nodes.Registry(SimpleNamespace(home=base / "local"))
        self.folder = self.registry.root / "devices/cedar"
        self.folder.mkdir(parents=True)
        self.key = self.folder / "key"
        self.key.write_text("existing identity")
        self.doc = self.folder / "device.json"
        self.active = self.registry.root / "pool/cedar.json"
        self.pending = self.active.with_name(".cedar.pending")
        self.base = dict(
            token="ab" * 32, expires=int(time.time()) + 86400, profiles=["compression", "randomx"]
        )
        self.target = "fixture@192.168.0.5"
        self.base_permit.write_text(json.dumps(self.base))
        self.item = dict(self.base, id="cedar", label="Synthetic worker", target=self.target)
        self.doc.write_text(json.dumps(self.item))
        self.log = []
        self.enterContext(patch.dict(os.environ, JARVIS_HOME=str(base / "local")))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError))
        self.ssh = self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.stream = self.enterContext(
            patch.object(compute_pool, "stream", return_value={"state": "checked"})
        )
        self.check = self.enterContext(
            patch.object(compute_pool, "check", wraps=compute_pool.check)
        )

    def transport(self, args, **kwargs):
        self.assertEqual(args[:-2], compute_nodes.SSH)
        self.assertEqual(args[-2], self.target)
        self.assertTrue(args[-1].startswith("/usr/bin/python3 -I -c "))
        self.assertFalse(kwargs.get("shell"))
        self.assertLessEqual(len(kwargs["input"]), installer.MAX_INPUT)
        config = json.loads(kwargs["input"])
        self.assertNotIn(config["permit"]["token"], repr(args))
        self.assertNotIn(config["pool"]["token"], repr(args))
        self.assertNotIn("address", config)
        self.assertFalse(self.active.exists())
        self.log.append(config)
        installer.apply(self.home, config)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")

    def change(self, action):
        setup.run(self.registry, action, "cedar")

    def test_cli_enables_and_verifies_separate_expiring_grant_without_changing_keys(self):
        setup.main(["enable", "cedar"])
        self.check.assert_called_once()
        self.assertEqual(self.check.call_args.args[1], "cedar")
        local, remote = (json.loads(path.read_bytes()) for path in (self.active, self.extra))
        item, stamp, token = compute_nodes._load(self.registry.root, "cedar")
        self.assertEqual(local, dict(remote, binding=compute_pool.binding(item, stamp, token)))
        self.assertEqual(set(remote), {"token", "expires"})
        self.assertRegex(remote["token"], "^[a-f0-9]{64}$")
        self.assertNotEqual(remote["token"], token)
        self.assertEqual(remote["expires"], self.base["expires"])
        self.assertEqual(self.active.parent.stat().st_mode & 0o777, 0o700)
        for path in (self.worker, self.backup, self.helper, self.extra, self.active):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual(self.backup.read_bytes(), self.original)
        for path in (self.worker, self.helper):
            self.assertEqual(path.read_bytes(), (setup.SOURCE / path.name).read_bytes())
        self.assertEqual(self.auth.read_bytes(), b"existing access\n")
        self.assertEqual(self.key.read_text(), "existing identity")
        self.assertEqual(json.loads(self.doc.read_bytes()), self.item)
        self.assertEqual(json.loads(self.base_permit.read_bytes()), self.base)
        self.assertFalse(self.pending.exists())
        self.assertNotIn(remote["token"], self.output.getvalue())
        self.assertNotIn(token, self.output.getvalue())
        self.assertIn("No mining started", self.output.getvalue())

    def test_check_and_repeated_enable_never_redeploy_or_change_credentials(self):
        self.change("enable")
        before = self.active.read_bytes()
        self.change("check")
        self.change("enable")
        self.assertEqual(self.check.call_count, 3)
        self.ssh.assert_called_once()
        self.assertEqual(self.active.read_bytes(), before)
        self.assertEqual(self.backup.read_bytes(), self.original)

    def test_check_uses_only_the_restricted_no_address_probe(self):
        with self.assertRaises(ValueError):
            self.change("check")
        self.stream.assert_not_called()
        self.ssh.assert_not_called()
        self.change("enable")
        self.change("check")
        self.ssh.assert_called_once()
        self.assertEqual(self.stream.call_count, 2)
        for call in self.stream.call_args_list:
            root, item, packet, allowed, report = call.args
            self.assertEqual(root, self.registry.root)
            self.assertEqual(item["id"], "cedar")
            self.assertEqual(packet["action"], "check")
            self.assertEqual(packet["address"], "")
            self.assertEqual(packet["token"], self.log[0]["pool"]["token"])
            self.assertTrue(allowed())
            self.assertIsNone(report)
        self.change("disable")
        with self.assertRaises(ValueError):
            allowed()
        with self.assertRaises(ValueError):
            self.change("check")
        self.assertEqual(self.stream.call_count, 2)

    def test_enable_works_with_current_worker_and_retains_backup_across_reenable(self):
        self.worker.write_bytes((setup.SOURCE / self.worker.name).read_bytes())
        self.change("enable")
        before = self.active.read_bytes()
        self.change("disable")
        self.change("enable")
        self.assertEqual(self.backup.read_bytes(), self.worker.read_bytes())
        self.assertNotEqual(self.active.read_bytes(), before)

    def test_paused_worker_can_revoke_even_while_resource_is_held(self):
        self.change("enable")
        self.registry.enable("cedar", False)
        with (self.remote / "run/trial.resource").open("a") as resource:
            fcntl.flock(resource, fcntl.LOCK_EX)
            self.change("disable")
        self.assertFalse(self.active.exists())
        self.assertFalse(self.extra.exists())
        self.assertFalse(self.pending.exists())
        self.assertTrue((self.folder / "paused").exists())
        self.assertEqual(self.auth.read_bytes(), b"existing access\n")
        self.assertEqual(json.loads(self.base_permit.read_bytes()), self.base)
        self.assertEqual(set(self.log[-1]), {"action", "permit", "pool"})

    def test_invalid_unenrolled_paused_and_expired_never_attempt_operator_login(self):
        for name in ("local", "host", "../cedar", "UPPER", "cedar/key"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setup.run(self.registry, "enable", name)
        for changes in (
            dict(expires=1),
            dict(profiles=["compression"]),
            dict(target="fixture@8.8.8.8"),
            dict(token="bad"),
        ):
            self.doc.write_text(json.dumps(dict(self.item, **changes)))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.change("enable")
        self.doc.write_text(json.dumps(self.item))
        self.registry.enable("cedar", False)
        with self.assertRaises(ValueError):
            self.change("enable")
        self.ssh.assert_not_called()
        self.check.assert_not_called()

    def test_worker_denies_unknown_changes_to_existing_files(self):
        for path in (self.worker, self.backup, self.helper):
            with self.subTest(name=path.name):
                path.write_bytes(b"# operator edits\n")
                with self.assertRaises(ValueError):
                    self.change("enable")
                self.assertEqual(path.read_bytes(), b"# operator edits\n")
                self.assertFalse(self.active.exists())
                self.assertFalse(self.extra.exists())
                path.unlink()
                if path == self.worker:
                    self.worker.write_bytes(self.original)
        self.check.assert_not_called()

    def test_original_permission_mismatch_or_busy_worker_blocks_install(self):
        self.base_permit.write_text(json.dumps(dict(self.base, token="ac" * 32)))
        with self.assertRaises(ValueError):
            self.change("enable")
        self.base_permit.write_text(json.dumps(self.base))
        with (self.remote / "run/trial.resource").open("a") as resource:
            fcntl.flock(resource, fcntl.LOCK_EX)
            with self.assertRaises(ValueError):
                self.change("enable")
        self.assertFalse(self.active.exists())
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.extra.exists())
        self.assertEqual(self.worker.read_bytes(), self.original)

    def test_distinct_grant_and_exact_file_manifest_required_before_writes(self):
        self.change("enable")
        config = self.log[0]
        self.change("disable")
        before = dict(config["files"])
        for files in (
            {**before, "../worker.py": "eA=="},
            {"worker.py": before["worker.py"]},
            {**before, "worker.py": "??"},
            {**before, "pool_session.py": base64.b64encode(b"bad!").decode()},
        ):
            with self.assertRaises((ValueError, SyntaxError)):
                installer.apply(self.home, dict(config, files=files))
        for change in (dict(token=self.base["token"]), dict(expires=self.base["expires"] + 1)):
            with self.assertRaises(ValueError):
                installer.apply(self.home, dict(config, pool=dict(config["pool"], **change)))
        with self.assertRaises(ValueError):
            installer.apply(self.home, dict(config, address="unexpected"))
        self.assertFalse(self.extra.exists())

    def test_disable_never_removes_another_pool_permission(self):
        self.change("enable")
        wrong = dict(self.log[0]["pool"], token="ce" * 32)
        self.extra.write_text(json.dumps(wrong))
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.change("disable")
        self.assertFalse(self.active.exists())
        self.assertTrue(self.pending.exists())
        self.assertEqual(json.loads(self.extra.read_text()), wrong)

    def test_replaced_device_never_receives_an_old_secret(self):
        self.change("enable")
        self.ssh.reset_mock()
        self.key.unlink()
        self.key.write_text("other identity")
        with self.assertRaises(ValueError):
            self.change("disable")
        self.ssh.assert_not_called()

    def test_local_symlinks_or_exposed_records_block_access(self):
        pool = self.active.parent
        outside = self.home / "outside"
        outside.mkdir()
        pool.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.change("enable")
        pool.unlink()
        pool.mkdir()
        self.active.symlink_to(self.doc)
        with self.assertRaises(ValueError):
            self.change("enable")
        self.active.unlink()
        pool.chmod(0o755)
        with self.assertRaises(ValueError):
            self.change("enable")
        self.ssh.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(json.loads(self.doc.read_text()), self.item)

    def test_remote_symlinks_or_hardlinks_never_replace_unrelated_files(self):
        target = self.home / "outside"
        target.write_bytes(self.original)
        for path in (
            self.worker,
            self.backup,
            self.helper,
            self.extra,
            self.remote / "run/trial.resource",
        ):
            with self.subTest(name=path.name):
                path.unlink(missing_ok=True)
                path.symlink_to(target)
                with self.assertRaises(ValueError):
                    self.change("enable")
                self.assertTrue(path.is_symlink())
                path.unlink()
                if path == self.worker:
                    self.worker.write_bytes(self.original)
        self.worker.unlink()
        self.worker.hardlink_to(target)
        with self.assertRaises(ValueError):
            self.change("enable")
        self.assertEqual(target.read_bytes(), self.original)
        self.assertFalse(self.active.exists())

    def test_failed_check_revokes_new_permission_but_retains_offline_capability(self):
        self.check.side_effect = ValueError("simulated check refusal")
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.change("enable")
        self.assertEqual([c["action"] for c in self.log], ["enable", "disable"])
        self.assertFalse(self.active.exists())
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.extra.exists())
        self.assertEqual(json.loads(self.base_permit.read_bytes()), self.base)

    def test_lost_acknowledgment_keeps_only_recovery_record_and_retry_is_idempotent(self):
        def lose(args, **kwargs):
            self.transport(args, **kwargs)
            raise subprocess.TimeoutExpired("fixture", 1)

        self.ssh.side_effect = lose
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.change("enable")
        self.assertFalse(self.active.exists())
        before = self.pending.read_bytes()
        self.check.assert_not_called()
        self.ssh.side_effect = self.transport
        self.change("enable")
        self.assertEqual(self.active.read_bytes(), before)
        self.assertFalse(self.pending.exists())
        self.ssh.side_effect = lose
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.change("disable")
        self.assertFalse(self.active.exists())
        self.assertFalse(self.extra.exists())
        self.assertEqual(self.pending.read_bytes(), before)
        self.ssh.side_effect = self.transport
        self.change("disable")
        self.assertFalse(self.pending.exists())

    def test_mutation_during_deployment_does_not_publish_local_permission(self):
        def pause(args, **kwargs):
            result = self.transport(args, **kwargs)
            self.registry.enable("cedar", False)
            return result

        self.ssh.side_effect = pause
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.change("enable")
        self.assertFalse(self.active.exists())
        self.assertTrue(self.pending.exists())
        self.ssh.side_effect = self.transport
        self.change("disable")
        self.assertFalse(self.extra.exists())
