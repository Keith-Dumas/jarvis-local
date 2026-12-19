"""Synthetic worker files and inert bytes only. Both SSH and executables are mocked."""

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_dedicated, compute_nodes


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


setup = load("compute_dual_setup", "scripts/compute_dual_setup.py")
install = load("dual_install", "deploy/compute/dual_install.py")
dedicated = load("dedicated_setup", "scripts/compute_dedicated_setup.py")


def digest(data):
    return hashlib.sha256(data).hexdigest()


class DualSetupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError))
        self.ssh = self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "worker"
        self.root = self.home / ".local/share/jarvis-compute"
        (self.root / "run").mkdir(parents=True)
        self.reg = compute_nodes.Registry(SimpleNamespace(home=base / "hub"))
        self.enterContext(patch.dict(os.environ, JARVIS_HOME=str(base / "hub")))
        root = self.reg.root
        d = root / "devices/cedar"
        d.mkdir(parents=True)
        (d / "key").write_bytes(b"synthetic")
        self.base = dict(
            token="ab" * 32,
            expires=int(time.time()) + 7200,
            profiles=["compression", "randomx", "gpu-copy"],
        )
        self.pool = dict(token="cd" * 32, expires=self.base["expires"] - 100)
        self.item = dict(self.base, id="cedar", target="fixture@192.168.0.5", label="Cedar")
        (d / "device.json").write_text(json.dumps(self.item))
        item, stamp, token = compute_nodes._load(root, "cedar")
        self.binding = compute_dedicated.binding(item, stamp, token)
        self.identity = digest(json.dumps(self.base, sort_keys=True).encode())
        for name, doc in [
            ("pool", self.pool),
            ("dedicated", dict(max_threads=12, expires=self.base["expires"])),
        ]:
            (root / name).mkdir()
            (root / name / "cedar.json").write_text(json.dumps(dict(doc, binding=self.binding)))
        self.local = root / "dual/cedar.json"
        self.pending = self.local.with_name(".cedar.pending")
        self.marker = self.root / "dual-permit.json"
        self.binary = self.root / "dual/wildrig-ng"
        self.old = b"# older pool module"
        self.poolfile = self.root / "pool_session.py"
        self.backup = self.root / "pool_session.py.before-dual"
        self.poolfile.write_bytes(self.old)
        self.enterContext(patch.object(install, "ORIGINAL", digest(self.old)))
        self.sources = {
            n: b"# new " + n.encode()
            for n in ("pool_session.py", "gpu_session.py", "gpu_benchmark.py", "dual_install.py")
        }
        self.enterContext(patch.object(setup, "source", side_effect=self.sources.__getitem__))
        (self.root / "worker.py").write_bytes(b"untouched")
        (self.root / "permit.json").write_text(json.dumps(self.base))
        (self.root / "pool-permit.json").write_text(json.dumps(self.pool))
        (self.root / "dedicated.json").write_text(
            json.dumps(dict(identity=self.identity, expires=self.base["expires"], max_threads=12))
        )
        self.raw = b"inert synthetic test bytes"
        self.archive = base / "test.tar.gz"
        with tarfile.open(self.archive, "w:gz") as tar:
            for name in ("wildrig-ng/wildrig-ng", "wildrig-ng/config.json"):
                info = tarfile.TarInfo(name)
                info.size = len(self.raw)
                tar.addfile(info, io.BytesIO(self.raw))
        data = self.archive.read_bytes()
        self.enterContext(patch.object(setup.gpu, "WILDRIG_ARCHIVE", (len(data), digest(data))))
        for m in (install, setup.gpu):
            self.enterContext(patch.object(m, "WILDRIG", (len(self.raw), digest(self.raw))))
        self.lose = False
        self.body = None

    def transport(self, args, **kwargs):
        self.assertEqual(args[:-2], compute_nodes.SSH)
        self.assertEqual(args[-2], self.item["target"])
        stream = kwargs["stdin"]
        body = json.loads(stream.readline(install.MAX_INPUT))
        self.body = body
        for token in (self.base["token"], self.pool["token"], body["token"]):
            self.assertNotIn(token, repr(args))
        self.assertNotIn("address", body)
        self.assertEqual(body["permit"], self.base)
        self.assertEqual(body["pool"], self.pool)
        install.apply(self.home, body, stream)
        if self.lose:
            raise subprocess.TimeoutExpired("synthetic", 1)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")

    def change(self, action="enable"):
        setup.run(self.reg, action, "cedar", wildrig=self.archive if action == "enable" else None)

    def test_separate_permission_and_revoke_preserve_cpu_access(self):
        setup.main(["enable", "cedar", "--wildrig", str(self.archive)])
        token = self.body["token"]
        self.assertNotIn(token, (self.base["token"], self.pool["token"]))
        self.assertNotIn(token, self.output.getvalue())
        grant = dict(
            expires=self.pool["expires"], pool=digest(self.pool["token"].encode()), token=token
        )
        self.assertEqual(json.loads(self.local.read_text()), dict(grant, binding=self.binding))
        self.assertEqual(json.loads(self.marker.read_text()), dict(grant, identity=self.identity))
        self.assertEqual(self.backup.read_bytes(), self.old)
        self.assertEqual(self.binary.read_bytes(), self.raw)
        self.assertEqual(list(self.binary.parent.iterdir()), [self.binary])
        self.assertEqual(self.binary.stat().st_mode & 0o7777, 0o500)
        self.assertEqual(self.binary.parent.stat().st_mode & 0o7777, 0o700)
        for name in self.body["files"]:
            path = self.root / name
            self.assertEqual(path.read_bytes(), self.sources[name])
            self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
        for path in (self.local, self.marker, self.backup):
            self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
        self.change()
        self.assertEqual(self.body["token"], token)
        self.reg.enable("cedar", False)
        with patch.object(time, "time", return_value=self.base["expires"] + 1):
            setup.main(["disable", "cedar"])
        for path in (self.local, self.pending, self.marker, self.binary.parent):
            self.assertFalse(path.exists())
        self.assertEqual((self.root / "worker.py").read_bytes(), b"untouched")
        self.assertEqual(json.loads((self.root / "pool-permit.json").read_text()), self.pool)

    def test_bad_archive_paused_root_and_missing_role_prevent_upload(self):
        with patch.object(os, "geteuid", return_value=0), self.assertRaises(ValueError):
            self.change()
        self.reg.enable("cedar", False)
        with self.assertRaises(ValueError):
            self.change()
        self.reg.enable("cedar", True)
        self.archive.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.change()
        (self.reg.root / "dedicated/cedar.json").unlink()
        with self.assertRaises(ValueError):
            self.change()
        self.ssh.assert_not_called()
        self.assertFalse(self.pending.exists())

    def test_mismatched_grants_and_active_jobs_block_update(self):
        for name in ("pool-permit.json", "permit.json", "dedicated.json"):
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                self.change()
            path.write_bytes(original)
        for name in ("trial.guard", "trial.resource"):
            with (self.root / "run" / name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(ValueError):
                    self.change()
        self.assertFalse(self.local.exists())
        self.assertFalse(self.binary.exists())

    def test_unknown_files_block_install_and_compatible_benchmark_is_preserved(self):
        for name in (
            "pool_session.py",
            "pool_session.py.before-dual",
            "gpu_session.py",
            "gpu_benchmark.py",
        ):
            path = self.root / name
            path.write_bytes(b"unexpected")
            with self.assertRaises(ValueError):
                self.change()
            self.assertEqual(path.read_bytes(), b"unexpected")
            path.unlink()
            self.poolfile.write_bytes(self.old)
        path = self.root / "gpu_benchmark.py"
        path.write_bytes(self.sources[path.name])
        before = path.stat().st_ino
        self.change()
        self.assertEqual(path.stat().st_ino, before)

    def test_lost_acknowledgment_is_retryable(self):
        self.lose = True
        with self.assertRaises(ValueError):
            self.change()
        before = self.marker.read_bytes()
        self.assertFalse(self.local.exists())
        self.assertTrue(self.pending.exists())
        self.lose = False
        self.change()
        self.assertEqual(self.marker.read_bytes(), before)
        self.lose = True
        with self.assertRaises(ValueError):
            self.change("disable")
        self.assertTrue(self.pending.exists())
        self.lose = False
        self.change("disable")
        self.assertFalse(self.pending.exists())

    def test_disable_clears_failed_enable_even_when_remote_parent_grant_missing(self):
        for name in ("dedicated.json", "pool-permit.json"):
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(ValueError, "GPU setup unconfirmed"):
                    self.change()
                self.assertTrue(self.pending.exists())
                self.assertFalse(self.local.exists())
                self.assertFalse(self.marker.exists())
                self.assertFalse(self.binary.parent.exists())
                self.change("disable")
                self.assertFalse(self.pending.exists())
                self.assertFalse(path.exists())
                self.assertEqual(self.poolfile.read_bytes(), self.old)
                path.write_bytes(original)

    def test_disable_can_revoke_matching_gpu_after_parent_revocation_without_recreating_it(self):
        self.change()
        role = self.root / "dedicated.json"
        pool = self.root / "pool-permit.json"
        role.unlink()
        replacement = json.dumps(dict(self.pool, token="ef" * 32))
        pool.write_text(replacement)
        self.change("disable")
        for path in (role, self.local, self.marker, self.pending, self.binary.parent):
            self.assertFalse(path.exists())
        self.assertEqual(pool.read_text(), replacement)
        self.assertEqual(json.loads((self.root / "permit.json").read_bytes()), self.base)

    def test_missing_parents_never_relax_enrollment_or_gpu_identity_on_disable(self):
        self.change()
        base = self.root / "permit.json"
        saved = self.marker.read_bytes()
        (self.root / "dedicated.json").unlink()
        (self.root / "pool-permit.json").unlink()
        base.write_text(json.dumps(dict(self.base, token="ef" * 32)))
        with self.assertRaisesRegex(ValueError, "Disabled locally"):
            self.change("disable")
        self.assertEqual(self.marker.read_bytes(), saved)
        base.write_text(json.dumps(self.base))
        changed = dict(json.loads(saved), pool="ef" * 32)
        self.marker.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, "Disabled locally"):
            self.change("disable")
        self.assertEqual(json.loads(self.marker.read_bytes()), changed)
        self.assertEqual(self.binary.read_bytes(), self.raw)
        self.assertTrue(self.pending.exists())
        self.marker.write_bytes(saved)
        self.change("disable")
        self.assertFalse(self.pending.exists())

    def test_role_disable_checks_both_gpu_records_after_taking_shared_directory_lock(self):
        role = self.reg.root / "dedicated/cedar.json"
        original = role.read_bytes()
        self.local.parent.mkdir()
        lock = fcntl.flock
        for path in (self.local, self.pending):
            with self.subTest(record=path.name):
                # Simulate another process publishing the record immediately
                # before the dedicated CLI acquires its exclusive lock.
                def publish(fd, mode):
                    path.write_bytes(b"pending or active")
                    return lock(fd, mode)

                with (
                    patch.object(fcntl, "flock", side_effect=publish),
                    self.assertRaisesRegex(ValueError, "Revoke the GPU trial first"),
                ):
                    dedicated.run(self.reg, "disable", "cedar")
                self.assertEqual(role.read_bytes(), original)
                self.assertEqual(path.read_bytes(), b"pending or active")
                self.ssh.assert_not_called()
                path.unlink()

    def test_disable_never_deletes_an_unrecognized_binary(self):
        self.change()
        self.binary.unlink()
        self.binary.write_bytes(b"foreign")
        self.binary.chmod(0o500)
        with self.assertRaises(ValueError):
            self.change("disable")
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.binary.read_bytes(), b"foreign")

    def test_unexpected_directory_and_symlink_rejected(self):
        self.binary.parent.mkdir()
        other = self.binary.parent / "personal"
        other.write_bytes(b"preserve")
        with self.assertRaises(ValueError):
            self.change()
        self.assertEqual(other.read_bytes(), b"preserve")
        other.unlink()
        self.binary.symlink_to(self.poolfile)
        with self.assertRaises(ValueError):
            self.change()
        self.assertTrue(self.binary.is_symlink())

    def test_transport_refuses_short_long_or_wrong_release_bytes(self):
        self.change()
        for bad in (self.raw[:-1], self.raw + b"x", b"x" * len(self.raw)):
            with self.assertRaises(ValueError):
                install.apply(self.home, self.body, io.BytesIO(bad))
        self.assertEqual(self.binary.read_bytes(), self.raw)

    def test_busy_disable_clears_local_access_then_retries_when_worker_idle(self):
        self.change()
        with (self.root / "run/trial.resource").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "Disabled locally"):
                self.change("disable")
        self.assertFalse(self.local.exists())
        self.assertTrue(self.pending.exists())
        self.assertTrue(self.marker.exists())
        self.change("disable")
        self.assertFalse(self.binary.exists())

    def test_exact_earlier_desktop_relay_survives_host_only_upgrade(self):
        helper = self.root / "gpu_session.py"
        helper.write_bytes(b"# earlier desktop-only version")
        before = helper.read_bytes()
        with patch.object(install, "DESKTOP_RELAY", digest(before)):
            self.change()
            self.change()
            self.assertEqual(helper.read_bytes(), before)
            self.change("disable")
            self.change()
            self.assertEqual(helper.read_bytes(), before)

    def test_helper_swap_during_transfer_fails_closed(self):
        path = self.root / "gpu_benchmark.py"
        path.write_bytes(self.sources[path.name])
        receive = install.receive

        def mutate(folder, stream):
            receive(folder, stream)
            path.write_bytes(b"modified")

        with patch.object(install, "receive", side_effect=mutate), self.assertRaises(ValueError):
            self.change()
        self.assertEqual(path.read_bytes(), b"modified")
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.binary.exists())
        self.assertEqual(self.poolfile.read_bytes(), self.old)

    def test_reject_existing_mismatched_token_without_executing_or_deleting(self):
        self.change()
        changed = dict(json.loads(self.marker.read_bytes()), token="fe" * 32)
        self.marker.write_text(json.dumps(changed))
        with self.assertRaises(ValueError):
            self.change("disable")
        self.assertEqual(self.binary.read_bytes(), self.raw)
        self.assertEqual(json.loads(self.marker.read_bytes()), changed)

    def test_identical_pool_and_gpu_tokens_refused(self):
        with (
            patch.object(setup.secrets, "token_hex", return_value=self.pool["token"]),
            self.assertRaises(ValueError),
        ):
            self.change()
        self.ssh.assert_not_called()
        self.assertFalse(self.pending.exists())
