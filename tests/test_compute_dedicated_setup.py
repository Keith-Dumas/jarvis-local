"""Private, disposable worker trees. Operator SSH and user systemd are simulated."""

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

from jarvis import compute_dedicated, compute_nodes, compute_pool

PROJECT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("dedicated_setup", "scripts/compute_dedicated_setup.py")
install = load("dedicated_install", "deploy/compute/dedicated_install.py")


class DedicatedSetupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "worker"
        self.root = self.home / ".local/share/jarvis-compute"
        self.run_dir = self.root / "run"
        self.run_dir.mkdir(parents=True)
        self.registry = compute_nodes.Registry(SimpleNamespace(home=base / "local"))
        self.enterContext(patch.dict(os.environ, JARVIS_HOME=str(base / "local")))
        self.device = self.registry.root / "devices/cedar"
        self.device.mkdir(parents=True)
        self.key = self.device / "key"
        self.key.write_bytes(b"synthetic")
        self.permit = dict(
            token="cd" * 32,
            expires=int(time.time()) + 7200,
            profiles=["compression", "randomx", "gpu-copy"],
        )
        self.item = dict(self.permit, id="cedar", label="Cedar", target="fixture@192.168.0.5")
        self.record = self.device / "device.json"
        self.record.write_text(json.dumps(self.item))
        self.auth = self.root / "permit.json"
        self.auth.write_text(json.dumps(self.permit))
        self.local = self.registry.root / "dedicated/cedar.json"
        self.remote = self.root / "dedicated.json"
        self.old = {n: b"# synthetic old " + n.encode() for n in install.ORIGINAL}
        self.enterContext(
            patch.dict(
                install.ORIGINAL,
                {n: hashlib.sha256(body).hexdigest() for n, body in self.old.items()},
            )
        )
        for n, data in self.old.items():
            (self.root / n).write_bytes(data)
        self.log = []
        self.status_code = 0
        self.status = b"LoadState=loaded\nUnitFileState=disabled\nActiveState=inactive\n"
        self.lose = False

    def transport(self, args, **kwargs):
        self.assertFalse(kwargs.get("shell"))
        if args[0] == "/usr/bin/systemctl":
            self.assertEqual(
                args[1:],
                [
                    "--user",
                    "show",
                    "--property=LoadState,UnitFileState,ActiveState",
                    "jarvis-agent.service",
                ],
            )
            return SimpleNamespace(returncode=self.status_code, stdout=self.status)
        self.assertEqual(args[:-2], compute_nodes.SSH)
        self.assertEqual(args[-2], self.item["target"])
        self.assertNotIn(self.permit["token"], repr(args))
        self.assertLessEqual(len(kwargs["input"]), install.MAX_INPUT)
        payload = json.loads(kwargs["input"])
        self.assertEqual(payload["permit"], self.permit)
        self.log.append(payload)
        install.apply(self.home, payload)
        if self.lose:
            raise subprocess.TimeoutExpired("fixture", 1)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")

    def change(self, action="enable"):
        setup.run(self.registry, action, "cedar")

    def test_role_and_private_backups_with_no_new_credentials(self):
        pool = self.root / "pool-permit.json"
        pool.write_bytes(b"unchanged pool settings")
        setup.main(["enable", "cedar"])
        item, stamp, token = compute_nodes._load(self.registry.root, "cedar")
        self.assertEqual(
            json.loads(self.local.read_bytes()),
            dict(
                binding=compute_pool.binding(item, stamp, token),
                expires=self.permit["expires"],
                max_threads=12,
            ),
        )
        self.assertEqual(
            json.loads(self.remote.read_bytes()),
            dict(
                identity=hashlib.sha256(
                    json.dumps(self.permit, sort_keys=True).encode()
                ).hexdigest(),
                expires=self.permit["expires"],
                max_threads=12,
            ),
        )
        for path in (self.local, self.remote):
            self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
            self.assertEqual(path.stat().st_nlink, 1)
        for n, old in self.old.items():
            path = self.root / n
            backup = self.root / (n + ".before-dedicated")
            self.assertEqual(backup.read_bytes(), old)
            self.assertEqual(path.read_bytes(), (setup.SOURCE / n).read_bytes())
            for file in (path, backup):
                self.assertEqual(file.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(set(self.log[0]), {"action", "permit", "files"})
        self.assertNotIn(token, self.output.getvalue())
        self.change()
        self.registry.enable("cedar", False)
        self.status = b"ActiveState=active\nUnitFileState=enabled\n"
        setup.main(["disable", "cedar"])
        self.assertFalse(self.local.exists())
        self.assertFalse(self.remote.exists())
        self.assertEqual(set(self.log[-1]), {"action", "permit"})
        self.assertEqual(json.loads(self.auth.read_bytes()), self.permit)
        self.assertEqual(self.key.read_bytes(), b"synthetic")
        self.assertEqual(pool.read_bytes(), b"unchanged pool settings")

    def test_refuses_root_locally_and_remotely(self):
        with patch.object(os, "geteuid", return_value=0):
            with self.assertRaises(ValueError):
                self.change()
            with self.assertRaises(ValueError):
                install.apply(self.home, dict(action="disable", permit=self.permit))
        self.assertFalse(self.log)

    def test_refuses_invalid_expired_paused_or_unregistered(self):
        for options in (
            dict(token="bad"),
            dict(target="user@8.8.8.8"),
            dict(expires=1),
            dict(profiles=["compression"]),
        ):
            self.record.write_text(json.dumps(dict(self.item, **options)))
            with self.assertRaises(ValueError):
                self.change()
        self.record.write_text(json.dumps(self.item))
        self.registry.enable("cedar", False)
        with self.assertRaises(ValueError):
            self.change()
        self.assertFalse(self.log)

    def test_mismatched_permit_or_service_not_disabled_cannot_provision(self):
        self.auth.write_text(json.dumps(dict(self.permit, token="ef" * 32)))
        with self.assertRaises(ValueError):
            self.change()
        self.auth.write_text(json.dumps(self.permit))
        for self.status in (
            b"LoadState=loaded\nActiveState=active\nUnitFileState=disabled\n",
            b"LoadState=loaded\nActiveState=inactive\nUnitFileState=enabled\n",
            b"LoadState=not-found\nActiveState=active\n",
            b"LoadState=not-found\nActiveState=inactive\nUnitFileState=enabled\n",
            b"LoadState=error\nActiveState=inactive\n",
            b"",
        ):
            with self.assertRaises(ValueError):
                self.change()
        self.assertFalse(self.local.exists())
        self.assertFalse(self.remote.exists())
        for name, old in self.old.items():
            self.assertEqual((self.root / name).read_bytes(), old)

    def test_busy_guards_and_queued_work_never_update_sources(self):
        for name in ("trial.guard", "trial.resource"):
            with (self.run_dir / name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    self.change()
        (self.run_dir / "trial.json").write_text(
            json.dumps(
                dict(
                    state="starting",
                    profile="randomx",
                    start=time.clock_gettime(time.CLOCK_BOOTTIME),
                )
            )
        )
        with self.assertRaises(ValueError):
            self.change()
        self.assertFalse(self.local.exists())
        self.assertFalse(self.remote.exists())

    def test_unknown_remote_files_and_backups_are_preserved(self):
        for name, old in self.old.items():
            for path in (self.root / name, self.root / (name + ".before-dedicated")):
                path.write_bytes(b"# operator edits")
                with self.assertRaises(ValueError):
                    self.change()
                self.assertEqual(path.read_bytes(), b"# operator edits")
                path.unlink()
                (self.root / name).write_bytes(old)
        self.assertFalse(self.local.exists())
        self.assertFalse(self.remote.exists())

    def test_lost_acknowledgments_are_retryable(self):
        self.lose = True
        with self.assertRaises(subprocess.TimeoutExpired):
            self.change()
        self.assertFalse(self.local.exists())
        self.assertTrue(self.remote.exists())
        self.lose = False
        self.change()
        self.assertTrue(self.local.exists())
        self.lose = True
        with self.assertRaisesRegex(ValueError, "Disabled locally"):
            self.change("disable")
        self.assertFalse(self.local.exists())
        self.lose = False
        self.change("disable")
        self.assertFalse(self.remote.exists())

    def test_marker_symlinks_and_stale_bindings_fail_closed(self):
        self.remote.symlink_to(self.auth)
        with self.assertRaises(OSError):
            self.change()
        self.remote.unlink()
        self.local.symlink_to(self.key)
        with self.assertRaises(ValueError):
            self.change()
        self.local.unlink()
        self.change()
        self.key.write_text("new key")
        count = len(self.log)
        with self.assertRaises(ValueError):
            self.change("disable")
        self.assertEqual(len(self.log), count)
        self.assertEqual(json.loads(self.auth.read_bytes()), self.permit)

    def test_interrupted_update_never_publishes_role_before_both_modules(self):
        replace = os.replace

        def partial(source, target):
            if target.name == "pool_session.py":
                raise OSError
            replace(source, target)

        with patch.object(os, "replace", side_effect=partial), self.assertRaises(OSError):
            self.change()
        self.assertFalse(self.remote.exists())
        self.assertFalse(self.local.exists())
        self.change()
        for n, old in self.old.items():
            self.assertEqual((self.root / (n + ".before-dedicated")).read_bytes(), old)
            self.assertEqual((self.root / n).read_bytes(), (setup.SOURCE / n).read_bytes())

    def test_disabling_busy_worker_can_be_retried_when_idle(self):
        self.change()
        with (self.run_dir / "trial.resource").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "Disabled locally"):
                self.change("disable")
            self.assertFalse(self.local.exists())
            self.assertTrue(self.remote.exists())
            self.assertTrue(
                compute_dedicated.reserved(self.registry.root.parent, self.item["target"])
            )
            self.assertFalse(compute_dedicated.allowed(self.registry.root, "cedar", 12))
            with self.assertRaisesRegex(ValueError, "Retry disable"):
                self.change("enable")
        self.change("disable")
        self.assertFalse(self.remote.exists())
        self.assertFalse(compute_dedicated.reserved(self.registry.root.parent, self.item["target"]))

    def test_expired_paused_registration_can_only_remove_matching_role(self):
        self.change()
        enable = self.log[-1]
        self.registry.enable("cedar", False)
        with patch.object(time, "time", return_value=self.permit["expires"]):
            with self.assertRaises(ValueError):
                self.change()
            with self.assertRaises(ValueError):
                install.apply(self.home, enable)
            self.assertTrue(self.remote.exists())
            self.change("disable")
            self.change("disable")
        self.assertFalse(self.remote.exists())
        self.assertFalse(self.local.exists())
        self.assertEqual(json.loads(self.auth.read_bytes()), self.permit)

    def test_expired_disable_never_removes_a_different_registration(self):
        self.change()
        changed = dict(json.loads(self.remote.read_bytes()), identity="fe" * 32)
        self.remote.write_text(json.dumps(changed))
        with patch.object(time, "time", return_value=self.permit["expires"] + 1):
            with self.assertRaisesRegex(ValueError, "Disabled locally"):
                self.change("disable")
        self.assertEqual(json.loads(self.remote.read_bytes()), changed)

    def test_fresh_randomx_only_and_absent_agent_do_not_add_pool_files(self):
        self.permit["profiles"] = ["compression", "randomx"]
        self.auth.write_text(json.dumps(self.permit))
        self.record.write_text(json.dumps(dict(self.item, **self.permit)))
        (self.root / "pool_session.py").unlink()
        (self.root / "worker.py").write_bytes((setup.SOURCE / "worker.py").read_bytes())
        self.status = b"LoadState=not-found\nActiveState=inactive\n"
        self.change()
        self.status_code = 4
        self.status += b"UnitFileState=\n"
        self.change()
        for name in ("pool-permit.json", "pool_session.py", "pool_session.py.before-dedicated"):
            self.assertFalse((self.root / name).exists())
        self.assertTrue(compute_dedicated.allowed(self.registry.root, "cedar", 12))
        with patch.object(Path, "home", return_value=self.home):
            worker = load("synthetic_dedicated_worker", "deploy/compute/worker.py")
        with (
            patch.object(worker, "model_active", return_value=False),
            patch.object(os, "cpu_count", return_value=12),
        ):
            self.assertTrue(worker.capacity(self.permit, 12))
            self.change("disable")
            self.assertFalse(worker.capacity(self.permit, 12))
            self.assertTrue(worker.capacity(self.permit, 6))
        self.assertFalse(compute_dedicated.allowed(self.registry.root, "cedar", 12))

    def test_old_offline_only_worker_matches_known_digest_and_preserves_backup(self):
        (self.root / "pool_session.py").unlink()
        worker = self.root / "worker.py"
        worker.write_bytes(b"# pre-pool worker")
        with self.assertRaises(ValueError):
            self.change()
        with patch.object(install, "PRE_POOL", hashlib.sha256(worker.read_bytes()).hexdigest()):
            self.change()
            self.change()
        self.assertEqual(
            (self.root / "worker.py.before-dedicated").read_bytes(), b"# pre-pool worker"
        )
        self.assertFalse((self.root / "pool_session.py").exists())

    def test_incomplete_pool_setup_and_failed_unit_query_refused(self):
        helper = self.root / "pool_session.py"
        helper.unlink()
        permit = self.root / "pool-permit.json"
        permit.write_bytes(b"irrelevant")
        with self.assertRaises(ValueError):
            self.change()
        permit.unlink()
        self.status_code = 1
        self.status = b"LoadState=not-found\nActiveState=inactive\n"
        with self.assertRaises(ValueError):
            self.change()
        self.assertFalse(self.remote.exists())
        self.assertFalse(self.local.exists())
