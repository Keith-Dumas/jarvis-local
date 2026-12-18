"""Disposable hardware, keys, registrations and bridge responses. No SSH or models."""

import base64
import hashlib
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes as nodes

KIT = Path(__file__).resolve().parents[1] / "deploy/agents"


def script(name):
    spec = importlib.util.spec_from_file_location(name, KIT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight, prepare, check_key, worker = map(script, ("preflight", "prepare", "check_key", "worker"))
BLOB = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)
PUBLIC = "ssh-ed25519 " + base64.b64encode(BLOB).decode() + " ignored comment"
TARGET = "fixture@192.168.1.123"


class KitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.expires = int(time.time()) + 3600
        self.enterContext(
            patch.object(nodes.subprocess, "Popen", side_effect=AssertionError("No SSH"))
        )

    def test_synthetic_preflight_reports_common_flags_and_degrades_on_missing_fields(self):
        proc = self.root / "proc"
        proc.mkdir()
        pci = self.root / "sys/bus/pci/devices/display"
        pci.mkdir(parents=True)
        (pci / "class").write_text("0x030000")
        (pci / "vendor").write_text("0x8086")
        (pci / "driver").symlink_to("../../drivers/i915")
        flags = " ".join(sorted(preflight.FEATURES))
        cpu = proc / "cpuinfo"
        cpu.write_text(f"model name : synthetic\nflags : {flags}\nflags : {flags}\n")
        memory = proc / "meminfo"
        memory.write_text("MemTotal: 33554432 kB\nMemAvailable: 16777216 kB\n")
        with patch.object(
            preflight.shutil, "disk_usage", return_value=SimpleNamespace(free=16 << 30)
        ):
            report = preflight.report(self.root, self.root, "x86_64", 4)
        self.assertEqual(report["review"], [])
        self.assertEqual(report["available_mib"], 16384)
        self.assertEqual(report["pci_display_controllers"][0]["driver"], "i915")
        self.assertFalse((self.root / ".local").exists())
        cpu.write_text(f"flags : {flags}\nflags : avx\n")
        memory.write_text("MemAvailable: unknown\n")
        with patch.object(preflight.shutil, "disk_usage", side_effect=OSError):
            report = preflight.report(self.root, self.root, "x86_64", 2)
        self.assertIn("fma", report["missing_or_unknown"])
        self.assertIsNone(report["available_mib"])
        self.assertEqual(len(report["review"]), 4)

    def test_stage_keeps_private_material_out_of_worker_and_refuses_overwrite(self):
        bundle = self.root / "bundle"
        files = prepare.contents("dell", TARGET, self.expires, PUBLIC)
        prepare.stage(bundle, files)
        with self.assertRaises(FileExistsError):
            prepare.stage(bundle, files)
        remote = bundle / "worker"
        self.assertEqual((bundle.stat().st_mode & 0o777), 0o700)
        self.assertEqual((remote / "profile").read_text().strip(), f"cpu {self.expires}")
        self.assertEqual((remote / "worker.py").read_bytes(), (KIT / "worker.py").read_bytes())
        self.assertFalse(list(bundle.rglob("*.key")))
        self.assertFalse(list(remote.glob("*.json")))
        manifest = json.loads((bundle / "deployment.manifest.json").read_text())
        self.assertEqual(manifest["laptop_registry_files"], ["dell.key", "dell.json"])
        self.assertEqual(manifest["state"], "planned")
        self.assertTrue(manifest["worker_key"].startswith("SHA256:"))
        self.assertNotIn(PUBLIC, str(manifest))
        for line in (remote / "SHA256SUMS").read_text().splitlines():
            digest, path = line.split()
            self.assertEqual(digest, hashlib.sha256((remote / path).read_bytes()).hexdigest())
        auth = files["worker/authorized_key"]
        expiry = datetime.fromtimestamp(self.expires, UTC).strftime("%Y%m%d%H%M%SZ")
        self.assertTrue(auth.startswith(f'restrict,expiry-time="{expiry}",command="'.encode()))
        self.assertIn(b'worker.py\\" request"', auth)
        self.assertNotIn(b"ignored", auth)
        with patch.object(worker, "ROOT", remote):
            self.assertEqual(worker.config(), ("cpu", self.expires))
        self.assertEqual(worker.PROFILES["cpu"][:2], (nodes.PROFILES["cpu"], 0))

    def test_cli_cpu_default_and_gpu_kit_match_registration_runtime_and_health(self):
        public = self.root / "fixture.pub"
        public.write_text(PUBLIC)
        deadline = datetime.fromtimestamp(self.expires, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for options, profile, device, layers in [
            ([], "cpu", "none", "0"),
            (["--profile", "cpu"], "cpu", "none", "0"),
            (["--profile", "nine"], "nine", "CUDA0", "99"),
        ]:
            with self.subTest(options=options):
                bundle = self.root / ("explicit-" + profile if options else "default")
                argv = [
                    "prepare.py",
                    "--id",
                    "worker1",
                    "--target",
                    TARGET,
                    "--until",
                    deadline,
                    "--public-key",
                    str(public),
                    "--out",
                    str(bundle),
                    *options,
                ]
                with (
                    patch.object(sys, "argv", argv),
                    patch.object(prepare.os, "umask"),
                    patch("builtins.print"),
                ):
                    prepare.main()
                remote = bundle / "worker"
                registration = json.loads((bundle / "worker1.json").read_text())
                manifest = json.loads((bundle / "deployment.manifest.json").read_text())
                self.assertEqual(manifest["registration"], registration)
                self.assertEqual(registration["profile"], profile)
                self.assertFalse(registration["enabled"])
                self.assertEqual((remote / "profile").read_text(), f"{profile} {self.expires}\n")
                with (
                    patch.object(worker, "ROOT", remote),
                    patch.object(worker, "SOCKET", remote / "model.sock"),
                    patch.object(worker, "call", return_value={"status": "ok"}),
                    patch.object(worker.subprocess, "Popen") as launch,
                ):
                    health = worker.answer({"type": "health"})
                    self.assertEqual(health["profile"], registration["profile"])
                    self.assertEqual(health["model"], nodes.PROFILES[profile])
                    self.assertEqual(health["expires"], registration["expires"])
                    launch.return_value.poll.return_value = None
                    with patch.object(
                        worker.time, "time", side_effect=[self.expires - 1, self.expires]
                    ):
                        worker.serve()
                    args = launch.call_args.args[0]
                    self.assertEqual(args[args.index("-m") + 1], str(remote / "models/nine.gguf"))
                    self.assertEqual(args[args.index("--device") + 1], device)
                    self.assertEqual(args[args.index("-ngl") + 1], layers)

    def test_never_stage_other_models_or_reserved_output_ids(self):
        for profile in ("coder", "dell", "gpu", "nine\ncpu", ""):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                prepare.contents("worker1", TARGET, self.expires, PUBLIC, profile=profile)
        for name in ("local", "laptop", "auto", "iphone", "synthesis"):
            self.assertFalse(nodes.valid_name(name))
            with self.subTest(name=name), self.assertRaises(ValueError):
                prepare.contents(name, TARGET, self.expires, PUBLIC)

    def test_no_public_hosts_invalid_id_key_or_expiry(self):
        for name, target, expires, key in [
            ("local", TARGET, self.expires, PUBLIC),
            ("../dell", TARGET, self.expires, PUBLIC),
            ("dell", "fixture@203.0.113.4", self.expires, PUBLIC),
            ("dell", "fixture@10.0.0.1 -p22", self.expires, PUBLIC),
            ("dell", TARGET, 1, PUBLIC),
            ("dell", TARGET, self.expires, "ssh-ed25519 AAAA"),
            ("dell", TARGET, self.expires, PUBLIC + "\n" + PUBLIC),
        ]:
            with self.subTest(name=name, target=target), self.assertRaises(ValueError):
                prepare.contents(name, target, expires, key)

    def test_revoke_only_exact_worker_authorization_and_keep_other_lines_unchanged(self):
        expected = prepare.contents("dell", TARGET, self.expires, PUBLIC)["worker/authorized_key"]
        first, last = b"# ordinary key\nssh-ed25519 other normal\n", b"# later edit\n"
        before = first + expected + last
        check_key.verify(first + last, before, expected)
        for without, with_key in [
            (first, before),
            (first + last, before + expected),
            (before, before),
            (first + last, before.replace(b"restrict,", b"")),
            (first + last, before.replace(b"normal", b"modified")),
        ]:
            with self.assertRaises(ValueError):
                check_key.verify(without, with_key, expected)

    def test_compatible_paused_peer_other_version_expiry_and_removal(self):
        registry = nodes.Registry(SimpleNamespace(home=self.root))
        registry.root.mkdir(mode=0o700)
        self.assertEqual(registry.describe(), [])
        for name in ("dell", "legacy"):
            data = prepare.contents(name, TARGET, self.expires, PUBLIC)
            item = json.loads(data[f"{name}.json"])
            self.assertFalse(item["enabled"])
            nodes.save(registry.root, item)
            (registry.root / f"{name}.key").touch(mode=0o600)

        def fake_exchange(root, item, request, cancel, timeout):
            self.assertEqual(request, {"type": "health"})
            return (
                dict(
                    version=1 if item["id"] == "dell" else 2,
                    model=nodes.PROFILES["cpu"],
                    profile="cpu",
                    capabilities=["review"],
                    expires=self.expires,
                ),
                0,
                0,
            )

        with patch.object(nodes, "exchange", side_effect=fake_exchange) as exchange:
            self.assertFalse(any(r["online"] for r in registry.describe()))
            exchange.assert_not_called()
            for name in ("dell", "legacy"):
                registry.configure(name, True)
            rows = {row["id"]: row["online"] for row in registry.describe()}
            self.assertEqual(rows, {"dell": True, "legacy": False})
            registry.configure("dell", False)
            with self.assertRaises(ValueError):
                registry.ask("dell", "synthetic", threading.Event())
            with patch.object(nodes.time, "time", return_value=self.expires):
                with self.assertRaises(ValueError):
                    registry.configure("dell", True)
                self.assertFalse(any(r["online"] for r in registry.describe()))
            for suffix in (".json", ".key"):
                (registry.root / ("dell" + suffix)).unlink()
            self.assertEqual([r["id"] for r in registry.describe()], ["legacy"])
            with self.assertRaises(ValueError):
                registry.ask("dell", "synthetic", threading.Event())
