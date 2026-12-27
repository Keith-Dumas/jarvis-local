"""Telemetry maintenance on temporary worker trees. Both SSH boundaries are simulated."""

import base64
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import shlex
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_nodes, quick_pc

PROJECT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, PROJECT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("compute_metrics_setup", "scripts/compute_metrics_setup.py")
install = load("compute_metrics_install", "deploy/compute/metrics_install.py")


class MetricsSetupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "worker"
        self.root = self.home / ".local/share/jarvis-compute"
        self.run_dir = self.root / "run"
        self.run_dir.mkdir(parents=True)
        self.target = self.root / "compute_metrics.py"
        self.original = b"# synthetic original\n"
        self.target.write_bytes(self.original)
        self.backup = self.root / "compute_metrics.py.before-gpu"
        self.hardware_backup = self.root.parent / "jarvis-compute-metrics.py.before-hardware"
        self.gpu_source = b"# synthetic NVIDIA-only release\n"
        self.enterContext(
            patch.object(install, "GPU_METRICS", hashlib.sha256(self.gpu_source).hexdigest())
        )
        self.enterContext(
            patch.object(install, "ORIGINAL", hashlib.sha256(self.original).hexdigest())
        )
        self.script = base / "metrics_install.py"
        self.script.write_bytes(setup.INSTALLER.read_bytes())
        self.source = base / "compute_metrics.py"
        self.source.write_bytes(b"# synthetic replacement\n" + setup.METRICS.read_bytes())
        self.enterContext(patch.object(setup, "INSTALLER", self.script))
        self.enterContext(patch.object(setup, "METRICS", self.source))
        local = base / "local"
        self.registry = compute_nodes.Registry(SimpleNamespace(home=local))
        self.folder = self.registry.root / "devices/cedar"
        self.folder.mkdir(parents=True)
        self.key = self.folder / "key"
        self.key.write_bytes(b"synthetic key")
        self.permit = dict(
            token="cd" * 32, expires=int(time.time()) + 3600, profiles=["compression"]
        )
        self.remote_permit = self.root / "permit.json"
        self.remote_permit.write_text(json.dumps(self.permit))
        self.item = dict(self.permit, id="cedar", label="Synthetic", target="fixture@192.168.0.5")
        self.record = self.folder / "device.json"
        self.record.write_text(json.dumps(self.item))
        self.sample = dict(
            cpu="Synthetic",
            threads=4,
            cpu_pct=2,
            cpu_c=39,
            ram_total_mib=1024,
            ram_available_mib=500,
            gpus=[],
            drives=[],
            uptime_s=123,
        )
        self.pins = []
        self.enterContext(patch.dict(os.environ, JARVIS_HOME=str(local)))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError))
        self.ssh = self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.probe = self.enterContext(
            patch.object(
                compute_nodes, "exchange", return_value=({"telemetry": self.sample}, 12, 60)
            )
        )

    def transport(self, args, **kwargs):
        self.assertEqual(args[:-2], compute_nodes.SSH + self.pins)
        self.assertEqual(args[-2], self.item["target"])
        self.assertEqual(
            shlex.split(args[-1]), ["/usr/bin/python3", "-I", "-c", self.script.read_text()]
        )
        self.assertNotIn(self.permit["token"], repr(args))
        self.assertFalse(kwargs.get("shell"))
        self.assertLessEqual(len(kwargs["input"]), install.MAX_INPUT)
        config = json.loads(kwargs["input"], object_pairs_hook=install.unique)
        self.assertEqual(set(config), {"permit", "source"})
        self.assertEqual(config["permit"], self.permit)
        self.assertEqual(base64.b64decode(config["source"]), self.source.read_bytes())
        install.apply(self.home, config)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")

    def update(self):
        setup.run(self.registry, "cedar")

    def test_cli_updates_only_metrics_and_checks_restricted_key(self):
        self.root.joinpath("worker.py").write_bytes(b"worker")
        self.root.joinpath("pool-permit.json").write_bytes(b"other permission")
        auth = self.home / ".ssh/authorized_keys"
        auth.parent.mkdir()
        auth.write_bytes(b"existing access")
        untouched = [
            self.key,
            self.record,
            self.remote_permit,
            self.root / "worker.py",
            self.root / "pool-permit.json",
            auth,
        ]
        before = [(p.stat().st_ino, p.read_bytes()) for p in untouched]
        original_inode = self.target.stat().st_ino
        setup.main(["cedar"])
        self.ssh.assert_called_once()
        self.probe.assert_called_once()
        root, item, request, cancel, timeout = self.probe.call_args.args
        self.assertEqual(root, self.registry.root)
        self.assertEqual(item, self.registry._read("cedar"))
        self.assertEqual(request, {"type": "telemetry"})
        self.assertFalse(cancel.is_set())
        self.assertLessEqual(timeout, 8)
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        self.assertNotEqual(self.target.stat().st_ino, original_inode)
        self.assertEqual(self.backup.read_bytes(), self.original)
        for path in (self.backup, self.target):
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
        self.assertEqual([(p.stat().st_ino, p.read_bytes()) for p in untouched], before)
        self.assertIn("Telemetry verified", self.out.getvalue())
        self.assertNotIn(self.permit["token"], self.out.getvalue() + self.err.getvalue())

    def test_failed_ack_is_retryable_without_rewriting_backup_or_metrics(self):
        def lost_ack(*args, **kwargs):
            self.transport(*args, **kwargs)
            raise subprocess.TimeoutExpired("simulation", 1)

        self.ssh.side_effect = lost_ack
        with self.assertRaises(SystemExit):
            setup.main(["cedar"])
        self.probe.assert_not_called()
        before = [p.stat().st_ino for p in (self.target, self.backup)]
        self.ssh.side_effect = self.transport
        self.update()
        self.probe.assert_called_once()
        self.assertEqual([p.stat().st_ino for p in (self.target, self.backup)], before)
        self.assertEqual(self.backup.read_bytes(), self.original)

    def test_quick_enrollment_pins_the_update_and_the_verification(self):
        host = "ssh-ed25519 " + base64.b64encode(quick_pc._RFC_KEY + bytes(range(32))).decode()
        hosts = self.folder / "known_hosts"
        hosts.write_text(f"192.168.0.5 {host}\n")
        self.folder.joinpath("key.pub").write_text("synthetic public key")
        pin = quick_pc.fingerprint(host)
        self.record.write_text(
            json.dumps(dict(self.item, quick_key=quick_pc._identity(self.folder), quick_pin=pin))
        )
        self.pins = quick_pc.pin_options(hosts, self.item["target"], expected=pin)
        self.target.write_bytes(self.gpu_source)
        self.root.joinpath("worker.py").write_bytes(b"worker")
        self.update()
        self.assertEqual(self.probe.call_args.args[1]["quick_pin"], pin)
        self.assertNotIn(str(self.key), self.ssh.call_args.args[0])
        # Original kits check this exact manifest when revoking their key.
        self.assertEqual(
            {p.name for p in self.root.iterdir()},
            {"worker.py", "run", "compute_metrics.py", "permit.json"},
        )
        self.assertEqual(self.hardware_backup.read_bytes(), self.gpu_source)
        hosts.write_text("192.168.0.5 changed\n")
        with self.assertRaises(ValueError):
            self.update()
        self.ssh.assert_called_once()

    def test_upgrading_nvidia_only_worker_preserves_both_backup_generations(self):
        self.target.write_bytes(self.gpu_source)
        self.backup.write_bytes(self.original)
        first = self.backup.stat().st_ino
        self.update()
        self.assertEqual(self.backup.stat().st_ino, first)
        self.assertEqual(self.backup.read_bytes(), self.original)
        self.assertEqual(self.hardware_backup.read_bytes(), self.gpu_source)
        self.assertEqual(self.hardware_backup.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        files = [self.backup, self.hardware_backup, self.target]
        inodes = [p.stat().st_ino for p in files]
        self.update()
        self.assertEqual([p.stat().st_ino for p in files], inodes)

    def test_nvidia_only_worker_retry_refuses_tampered_backup(self):
        self.target.write_bytes(self.gpu_source)
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.update()
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.hardware_backup.read_bytes(), self.gpu_source)
        self.hardware_backup.write_bytes(b"# operator backup")
        with self.assertRaisesRegex(ValueError, "Unexpected telemetry backup"):
            self.update()
        self.assertEqual(self.hardware_backup.read_bytes(), b"# operator backup")
        self.assertEqual(self.target.read_bytes(), self.gpu_source)
        self.probe.assert_not_called()

    def test_multi_profile_retains_its_backup_inside_worker(self):
        self.permit["profiles"] = self.item["profiles"] = ["compression", "randomx", "gpu-copy"]
        self.record.write_text(json.dumps(self.item))
        self.remote_permit.write_text(json.dumps(self.permit))
        self.target.write_bytes(self.gpu_source)
        self.update()
        saved = self.root / "compute_metrics.py.before-hardware"
        self.assertEqual(saved.read_bytes(), self.gpu_source)
        self.assertFalse(self.hardware_backup.exists())

    def test_stale_worker_reply_does_not_confirm_update(self):
        self.sample.pop("drives")
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.update()
        self.assertFalse(self.out.getvalue())
        self.sample["drives"] = []
        self.update()

    def test_failed_replace_keeps_source_and_backup_safe_for_retry(self):
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.update()
        self.assertEqual(self.target.read_bytes(), self.original)
        self.assertEqual(self.backup.read_bytes(), self.original)
        self.probe.assert_not_called()
        self.update()
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_current_worker_with_no_previous_version_is_already_up_to_date(self):
        self.target.write_bytes(self.source.read_bytes())
        before = self.target.stat().st_ino
        self.update()
        self.assertEqual(self.target.stat().st_ino, before)
        self.assertFalse(self.backup.exists())
        self.probe.assert_called_once()

    def test_role_upgrade_checks_reservation_and_preserves_previous_worker(self):
        self.permit["profiles"] = ["compression", "randomx", "gpu-copy"]
        self.remote_permit.write_text(json.dumps(self.permit))
        self.target.write_bytes(self.gpu_source)
        worker = self.root / "worker.py"
        first, second = b"# previous worker", b"# updated worker"
        worker.write_bytes(first)
        (self.root / "role_switch.py").write_bytes(
            (PROJECT / "deploy/compute/role_switch.py").read_bytes()
        )
        self.enterContext(patch.object(install, "AI_WORKER", hashlib.sha256(first).hexdigest()))
        state = dict(
            binding=hashlib.sha256(json.dumps(self.permit, sort_keys=True).encode()).hexdigest(),
            agent_expires=self.permit["expires"],
            unit_sha256="a" * 64,
        )
        grant = dict(state, token="cf" * 32, expires=self.permit["expires"])
        (self.root / "role-permit.json").write_text(json.dumps(grant))
        marker = self.run_dir / "ai-role.json"
        marker.write_text(json.dumps(state))
        config = dict(
            permit=self.permit,
            source=base64.b64encode(self.source.read_bytes()).decode(),
            worker=base64.b64encode(second).decode(),
            role_token=grant["token"],
        )
        with self.assertRaises(ValueError):
            install.apply(self.home, dict(config, role_token="ad" * 32))
        worker.write_bytes(b"# operator changes")
        with self.assertRaises(ValueError):
            install.apply(self.home, config)
        self.assertEqual(self.target.read_bytes(), self.gpu_source)
        worker.write_bytes(first)
        install.apply(self.home, config)
        install.apply(self.home, config)
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        self.assertEqual(worker.read_bytes(), second)
        self.assertEqual((self.root / "worker.py.before-hardware").read_bytes(), first)
        self.assertEqual(json.loads(marker.read_bytes()), state)

    def test_invalid_registration_cannot_use_operator_login(self):
        for name in ("host", "local", "cedar/key", "../cedar", "absent"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setup.run(self.registry, name)
        for change in (dict(expires=1), dict(token="bad"), dict(target="fixture@8.8.8.8")):
            self.record.write_text(json.dumps(dict(self.item, **change)))
            with self.assertRaises(ValueError):
                self.update()
        self.record.write_text(json.dumps(self.item))
        self.registry.enable("cedar", False)
        with self.assertRaises(ValueError):
            self.update()
        self.ssh.assert_not_called()
        self.probe.assert_not_called()

    def test_untrusted_local_sources_block_login(self):
        for path in (self.source, self.script):
            path.chmod(0o666)
            with self.assertRaises(ValueError):
                self.update()
            path.chmod(0o600)
        self.source.unlink()
        self.source.symlink_to(self.script)
        with self.assertRaises(ValueError):
            self.update()
        self.ssh.assert_not_called()

    def test_remote_permit_must_be_original_current_and_unique(self):
        for change in (
            dict(expires=1),
            dict(token="ab" * 32),
            dict(profiles=["compression", "randomx"]),
            dict(expires=float(self.permit["expires"])),
            dict(extra="unexpected"),
        ):
            self.remote_permit.write_text(json.dumps(dict(self.permit, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.update()
        self.remote_permit.write_text('{"expires":1,' + json.dumps(self.permit)[1:])
        with self.assertRaises(ValueError):
            self.update()
        self.assertEqual(list(self.run_dir.iterdir()), [])
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.target.read_bytes(), self.original)
        self.probe.assert_not_called()

    def test_extended_gpu_fields_are_normalized_and_inconsistent_readings_rejected(self):
        self.sample["gpus"] = [
            dict(
                name="Synthetic GPU",
                gpu_pct=3,
                gpu_c=42,
                watts=10,
                vram_total_mib=1024,
                vram_used_mib=800,
                vram_free_mib=200,
                compute_cap="6.1",
            )
        ]
        self.update()
        self.sample["gpus"][0]["vram_free_mib"] = 300
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.update()
        self.assertEqual(self.backup.read_bytes(), self.original)

    def test_edited_original_during_staging_is_preserved(self):
        stage = install.stage

        def edit(path, data):
            stage(path, data)
            self.target.write_bytes(b"# newer operator edit")

        with patch.object(install, "stage", side_effect=edit), self.assertRaises(ValueError):
            self.update()
        self.assertEqual(self.target.read_bytes(), b"# newer operator edit")
        self.probe.assert_not_called()

    def test_locked_worker_and_queued_trials_are_refused_without_waiting(self):
        for name in ("trial.guard", "trial.resource"):
            with (self.run_dir / name).open("a") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    self.update()
        state = self.run_dir / "trial.json"
        for status in ("starting", "running", "stopping"):
            trial = dict(
                state=status, start=time.clock_gettime(time.CLOCK_BOOTTIME), profile="compression"
            )
            state.write_text(json.dumps(trial))
            with self.assertRaises(ValueError):
                self.update()
        self.assertFalse(self.backup.exists())
        self.probe.assert_not_called()
        state.write_text(json.dumps({"state": "completed"}))
        self.update()
        self.probe.assert_called_once()

    def test_refuses_unexpected_original_backup_and_permissions(self):
        self.target.write_bytes(b"# operator change")
        with self.assertRaises(ValueError):
            self.update()
        self.assertEqual(self.target.read_bytes(), b"# operator change")
        self.target.write_bytes(self.original)
        self.target.chmod(0o644)
        with self.assertRaises(ValueError):
            self.update()
        self.assertFalse(self.backup.exists())
        self.target.chmod(0o600)
        self.backup.write_bytes(b"# do not overwrite")
        with self.assertRaises(ValueError):
            self.update()
        self.assertEqual(self.backup.read_bytes(), b"# do not overwrite")
        self.assertEqual(self.target.read_bytes(), self.original)
        self.probe.assert_not_called()

    def test_refuses_symlinks_and_hardlinked_files(self):
        other = self.home / "other"
        other.write_bytes(self.original)
        for path in (
            self.run_dir / "trial.guard",
            self.run_dir / "trial.resource",
            self.backup,
            self.hardware_backup,
            self.target,
        ):
            path.unlink(missing_ok=True)
            path.symlink_to(other)
            with self.subTest(path=path.name), self.assertRaises(OSError):
                self.update()
            self.assertTrue(path.is_symlink())
            path.unlink()
        self.target.hardlink_to(other)
        with self.assertRaises(ValueError):
            self.update()
        self.assertEqual(other.read_bytes(), self.original)
        self.probe.assert_not_called()

    def test_install_accepts_no_extra_file_paths_or_malformed_source(self):
        config = dict(
            permit=self.permit, source=base64.b64encode(self.source.read_bytes()).decode()
        )
        for change in (
            dict(path="../elsewhere"),
            dict(source=""),
            dict(source="??"),
            dict(source=base64.b64encode(b"bad!").decode()),
            dict(source=base64.b64encode(b" " * 65537).decode()),
        ):
            with self.assertRaises((ValueError, SyntaxError)):
                install.apply(self.home, dict(config, **change))
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.target.read_bytes(), self.original)

    def test_registration_change_skips_probe_and_does_not_reenable_device(self):
        def pause(*args, **kwargs):
            result = self.transport(*args, **kwargs)
            self.registry.enable("cedar", False)
            return result

        self.ssh.side_effect = pause
        with self.assertRaisesRegex(ValueError, "verification failed"):
            self.update()
        self.assertFalse(self.registry._read("cedar")["enabled"])
        self.probe.assert_not_called()

    def test_worker_rejection_and_malformed_telemetry_never_report_success(self):
        self.ssh.side_effect = None
        self.ssh.return_value = SimpleNamespace(returncode=1, stdout=b"ok")
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.update()
        self.probe.assert_not_called()
        self.ssh.side_effect = self.transport
        for reply in (
            {},
            {"telemetry": dict(self.sample, cpu_pct=101)},
            {"telemetry": self.sample, "extra": 1},
        ):
            self.probe.return_value = reply, 12, 60
            with self.assertRaisesRegex(ValueError, "verification failed"):
                self.update()
        self.assertEqual(self.backup.read_bytes(), self.original)
        self.assertFalse(self.out.getvalue())
