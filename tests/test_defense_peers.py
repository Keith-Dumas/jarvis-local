"""Enrolled PC defense checks using synthetic registrations and an isolated worker."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_agent_kit as kit

from jarvis import agent_nodes, agents, defense_peers, defense_posture

VALUES = dict(
    apparmor_enabled=True,
    ufw_active=None,
    reboot_required=False,
    apt_lists_age_days=12,
    failed_units=2,
    root_used_pct=83,
)


class PeerChecks(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.team = agents.Team(
            SimpleNamespace(agent=SimpleNamespace(settings=SimpleNamespace(home=home)))
        )
        self.root = self.team.registry.root
        self.root.mkdir(mode=0o700)
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("No SSH")))
        self.exchange = self.enterContext(patch.object(agent_nodes, "exchange"))
        self.expires = int(time.time()) + 1000
        self.add_pc("worker")
        self.rev = defense_peers.snapshot(self.team)[0]["revision"]
        self.reply = dict(version=1, profile="nine", expires=self.expires, posture=VALUES)
        self.exchange.return_value = self.reply, 1, 1

    def add_pc(self, name, **opts):
        item = dict(
            id=name,
            target=kit.TARGET,
            label="Test PC",
            expires=self.expires,
            enabled=True,
            profile="nine",
        )
        item.update(opts)
        key = self.root / f"{name}.key"
        key.write_text("synthetic-key-material")
        key.chmod(0o600)
        agent_nodes.save(self.root, item)

    def check(self):
        return defense_peers.check(self.team, "worker", self.rev)

    def test_listing_is_local_bounded_and_excludes_destinations_keys_and_models(self):
        self.add_pc("paused", enabled=False)
        self.add_pc("expired", expires=1)
        for n in range(10):
            self.add_pc(f"zz{n}")
        rows = defense_peers.snapshot(self.team)
        self.assertEqual(len(rows), agent_nodes.MAX_WORKERS)
        self.assertEqual([pc["state"] for pc in rows[:3]], ["expired", "paused", "enabled"])
        for pc in rows:
            self.assertEqual(set(pc), {"id", "label", "revision", "state", "expires_at"})
        for token in (kit.TARGET, "synthetic-key-material", str(self.root), "nine"):
            self.assertNotIn(token, json.dumps(rows))
        for pc in rows[:2]:
            with self.assertRaises(ValueError):
                defense_peers.check(self.team, pc["id"], pc["revision"])
        self.exchange.assert_not_called()

    def test_only_exact_registered_pc_can_be_queried(self):
        for name, rev in (
            ("iphone", self.rev),
            (kit.TARGET, self.rev),
            (None, self.rev),
            ("other", self.rev),
            ("worker", []),
            ("worker", "a" * 64),
        ):
            with self.assertRaises(ValueError):
                defense_peers.check(self.team, name, rev)
        self.exchange.assert_not_called()
        self.assertEqual(self.check(), VALUES)
        self.exchange.assert_called_once()
        root, item, request, lease, timeout = self.exchange.call_args.args
        self.assertEqual(root, self.root)
        self.assertEqual(item["id"], "worker")
        self.assertEqual(request, {"type": "protection"})
        self.assertIs(lease, self.team.remote_access())
        self.assertLessEqual(timeout, 10)

    def test_pause_compute_busy_and_changed_key_deny_before_dispatch(self):
        self.team.pause_remote(True)
        self.assertEqual(defense_peers.snapshot(self.team)[0]["state"], "remote_paused")
        with self.assertRaises(PermissionError):
            self.check()
        self.team.pause_remote(False)
        with patch.object(agent_nodes.compute_dedicated, "reserved", return_value=True):
            self.assertEqual(defense_peers.snapshot(self.team)[0]["state"], "dedicated")
            with self.assertRaises(agent_nodes.MiningOnly):
                self.check()
        self.team.running = {"id": "synthetic"}
        self.assertEqual(defense_peers.snapshot(self.team)[0]["state"], "busy")
        with self.assertRaises(ValueError):
            self.check()
        self.team.running = None
        with self.team.inventory.checking, self.assertRaises(ValueError):
            self.check()
        (self.root / "worker.key").write_text("rotated")
        with self.assertRaises(ValueError):
            self.check()
        self.exchange.assert_not_called()

    def test_late_results_discarded_after_revoke_or_change(self):
        def revoked(*args):
            self.team.pause_remote(True)
            self.team.pause_remote(False)
            self.assertTrue(args[3].is_set())
            return self.reply, 1, 1

        self.exchange.side_effect = revoked
        with self.assertRaises(PermissionError):
            self.check()

        def rotated(*args):
            (self.root / "worker.key").write_text("new key")
            return self.reply, 1, 1

        self.exchange.side_effect = rotated
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(self.team.inventory.checking.locked())

    def test_legacy_worker_errors_and_malformed_payloads_never_echo_private_data(self):
        for err in (ValueError(kit.TARGET), OSError(kit.TARGET), RecursionError(kit.TARGET)):
            self.exchange.side_effect = err
            with self.assertRaises(ValueError) as ex:
                self.check()
            self.assertNotIn(kit.TARGET, str(ex.exception))
        self.exchange.side_effect = None
        for reply in (
            None,
            [kit.TARGET],
            {"error": kit.TARGET},
            dict(self.reply, version=True),
            dict(self.reply, host=kit.TARGET),
            dict(self.reply, profile="cpu"),
            dict(self.reply, expires=self.expires + 1),
            dict(self.reply, posture=dict(VALUES, host=kit.TARGET)),
            dict(self.reply, posture=dict(VALUES, failed_units=kit.TARGET)),
            dict(self.reply, posture=dict(VALUES, ufw_active=1)),
        ):
            self.exchange.return_value = reply, 1, 1
            with self.assertRaises(ValueError) as ex:
                self.check()
            self.assertNotIn(kit.TARGET, str(ex.exception))
        self.exchange.return_value = {"version": 1, "protection": "disabled"}, 1, 1
        with self.assertRaisesRegex(ValueError, "not installed"):
            self.check()


class PeerKit(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.expires = int(time.time()) + 3600
        self.args = ("worker", kit.TARGET, self.expires, kit.PUBLIC)
        self.root = self.home / ".local/share/jarvis-agent"
        self.root.mkdir(parents=True, mode=0o700)
        (self.root / "profile").write_text(f"cpu {self.expires}")
        self.helper = self.root / "defense_posture.py"

    def test_optional_helper_is_listed_and_checksummed_only_by_opt_in(self):
        path = "worker/defense_posture.py"
        self.assertNotIn(path, kit.prepare.contents(*self.args))
        with self.assertRaises(ValueError):
            kit.prepare.contents(*self.args, protection="yes")
        files = kit.prepare.contents(*self.args, protection=True)
        self.assertEqual(files[path], Path(defense_posture.__file__).read_bytes())
        manifest = json.loads(files["deployment.manifest.json"])
        self.assertIn(self.helper.name, manifest["worker_files_under_jarvis_agent"])
        folder = self.home / "kit"
        kit.prepare.stage(folder, files)
        self.assertEqual((folder / path).stat().st_mode & 0o777, 0o600)
        digest = hashlib.sha256(files[path]).hexdigest()
        self.assertIn(f"{digest}  {self.helper.name}", (folder / "worker/SHA256SUMS").read_text())

    def test_isolated_python_opens_only_installed_helper_without_model_or_write(self):
        def query(**extra):
            result = subprocess.run(
                [sys.executable, "-I", str(self.root / "worker.py"), "request"],
                env={"HOME": str(self.home), "PATH": os.defpath},
                input=json.dumps(dict(type="protection", **extra)),
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            self.assertFalse(result.stderr)
            return json.loads(result.stdout)

        files = kit.prepare.contents(*self.args, protection=True)
        (self.root / "worker.py").write_bytes(files["worker/worker.py"])
        self.assertEqual(query(), dict(version=1, protection="disabled"))
        # Keep the real validator and loader. Replace the collector with fixture data.
        self.helper.write_bytes(
            files["worker/defense_posture.py"] + f"\ndef collect(): return {VALUES!r}\n".encode()
        )
        self.helper.chmod(0o600)
        before = set(self.root.iterdir())
        self.assertEqual(
            query(), dict(version=1, profile="cpu", expires=self.expires, posture=VALUES)
        )
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertIn("error", query(path="untrusted"))
        self.assertIn("error", query(prompt="untrusted"))
        (self.root / "profile").write_text("cpu 1")
        self.assertIn("error", query())

    def test_fixed_transport_to_restricted_worker_over_disposable_pipes(self):
        team = agents.Team(
            SimpleNamespace(agent=SimpleNamespace(settings=SimpleNamespace(home=self.home)))
        )
        team.registry.root.mkdir(mode=0o700)
        files = kit.prepare.contents(*self.args, protection=True)
        item = json.loads(files["worker.json"])
        agent_nodes.save(team.registry.root, dict(item, enabled=True))
        (team.registry.root / "worker.key").write_text("fixture")
        (team.registry.root / "worker.key").chmod(0o600)
        (self.root / "worker.py").write_bytes(files["worker/worker.py"])
        self.helper.write_bytes(
            files["worker/defense_posture.py"] + f"\ndef collect(): return {VALUES!r}\n".encode()
        )
        self.helper.chmod(0o600)
        rev = defense_peers.snapshot(team)[0]["revision"]
        popen = subprocess.Popen

        def local_bridge(argv, **kwargs):
            self.assertEqual(argv[0], "/usr/bin/ssh")
            self.assertEqual(argv[-1], kit.TARGET)
            self.assertIn("-oStrictHostKeyChecking=yes", argv)
            self.assertIn("-oClearAllForwardings=yes", argv)
            kwargs["env"] = {"HOME": str(self.home), "PATH": os.defpath}
            return popen([sys.executable, "-I", str(self.root / "worker.py"), "request"], **kwargs)

        with patch.object(subprocess, "Popen", side_effect=local_bridge) as dispatch:
            self.assertEqual(defense_peers.check(team, "worker", rev), VALUES)
            dispatch.assert_called_once()

    def test_unsafe_permissions_and_links_rejected(self):
        with (
            patch.object(kit.worker, "ROOT", self.root),
            patch.object(kit.worker, "call", side_effect=AssertionError),
        ):
            self.helper.write_text(f"def collect(): return {VALUES!r}\ndef validate(d): return d\n")

            def rejected():
                with self.assertRaises(ValueError):
                    kit.worker.answer({"type": "protection"})

            self.helper.chmod(0o644)
            rejected()
            self.helper.chmod(0o600)
            self.root.chmod(0o755)
            rejected()
            self.root.chmod(0o700)
            backup = self.home / "copy"
            backup.hardlink_to(self.helper)
            rejected()
            self.helper.unlink()
            self.helper.symlink_to(backup)
            rejected()
