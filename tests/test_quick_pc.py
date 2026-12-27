"""Exercise the two ends of a disposable kit. No remote host or actual account is used."""

import base64
import io
import json
import os
import runpy
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import compute_nodes, quick_pc

PROJECT = Path(__file__).resolve().parents[1]
HOST_KEY = "ssh-ed25519 " + base64.b64encode(quick_pc._RFC_KEY + bytes(range(32))).decode()
SAMPLE = dict(
    cpu="Test CPU",
    cpu_c=40,
    cpu_pct=4.5,
    threads=4,
    ram_total_mib=8192,
    ram_available_mib=5432,
    uptime_s=5555,
    gpus=[],
)


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").is_file(), "OpenSSH is needed to generate keys")
class KitTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.base / "hub"
        self.remote = self.base / "synthetic"
        self.kit = self.base / "kit"
        for folder in (self.home, self.remote, self.kit):
            folder.mkdir(mode=0o700)
        self.lease = threading.Event()
        self.monitor = SimpleNamespace(
            home=self.home / "compute-hub",
            registry=compute_nodes.Registry(SimpleNamespace(home=self.home)),
            team=SimpleNamespace(lock=threading.RLock(), remote_access=lambda: self.lease),
            lock=threading.Lock(),
            closed=threading.Event(),
            _stopped=lambda: False,
            pool=SimpleNamespace(active_device=lambda: None),
            cache={},
            workers={},
            switching=None,
            stop_generation=0,
        )
        self.pending = self.home / "quick-pc/compute/cedar"
        self.local = self.monitor.home / "devices/cedar"
        self.auth = self.remote / ".ssh/authorized_keys"
        self.installed = self.remote / ".local/share/jarvis-compute"
        self.args = dict(name="cedar", label="Cedar PC", days=2, confirmed=True)
        self.peer = self.enterContext(patch.object(compute_nodes, "exchange"))
        self.peer.side_effect = self.health

    def prepare(self):
        self.offer = quick_pc.prepare(self.monitor, **self.args)
        raw = base64.b64decode(self.offer["zip_base64"], validate=True)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(
                set(z.namelist()),
                {
                    "quick_pc.py",
                    "__main__.py",
                    "invite.json",
                    "START_HERE.md",
                    "worker.py",
                    "enroll.py",
                    "compute_metrics.py",
                },
            )
            for filename in z.namelist():
                self.assertNotIn((self.pending / "key").read_bytes(), z.read(filename))
            z.extractall(self.kit)
        self.helper = runpy.run_path(str(self.kit / "quick_pc.py"))
        self.invite = self.helper["load"](self.kit)
        self.assertEqual(
            self.offer["fingerprint"], self.helper["fingerprint"](self.invite["client_key"])
        )
        self.assertNotIn("token", self.invite)
        self.assertNotIn("target", self.invite)

    def install(self):
        path = self.helper["install"](
            self.kit, self.remote, self.invite, "pilot@192.168.20.7", HOST_KEY
        )
        self.assertEqual(path.name, "jarvis-pair.json")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.receipt = path.read_text()
        self.public = quick_pc.preview(self.monitor, receipt=self.receipt)
        self.assertNotIn("token", self.public)
        self.assertEqual(self.public["fingerprint"], quick_pc.fingerprint(HOST_KEY))
        self.assertFalse(self.monitor.registry._snapshots())
        self.peer.assert_not_called()

    def health(self, root, item, request, gate, timeout):
        # Run the real installed worker's request parser against a synthetic sensor.
        self.assertFalse(self.monitor.registry._snapshots())
        self.assertNotEqual(root, self.monitor.home)
        self.assertEqual(item["target"], self.public["target"])
        self.assertEqual(item["profiles"], ["compression"])
        self.assertEqual(request, {"type": "telemetry"})
        self.assertEqual(item["quick_pin"], self.public["fingerprint"])
        self.assertFalse(gate.is_set())
        self.assertLessEqual(timeout, 10)
        self.assertEqual(
            compute_nodes._load(root, "cedar")[2],
            json.loads((self.installed / "permit.json").read_bytes())["token"],
        )
        parse = runpy.run_path(str(self.installed / "worker.py"))["request"]
        with patch.dict(
            parse.__globals__,
            ROOT=self.installed,
            RUN=self.installed / "run",
            telemetry=lambda: SAMPLE,
        ):
            response = parse(io.BytesIO(json.dumps(request).encode()))
            with self.assertRaises(ValueError):
                parse(io.BytesIO(b'{"type":"offline_trial","profile":"gpu-copy"}'))
        return response, 0, 0

    def accept(self, **overrides):
        return quick_pc.accept(
            self.monitor,
            **(
                dict(receipt=self.receipt, revision=self.public["revision"], confirmed=True)
                | overrides
            ),
        )

    def test_cancel_during_handshake_cannot_register_or_remove_a_remote_grant(self):
        self.prepare()
        self.install()
        original = self.auth.read_bytes()
        (card,) = quick_pc.waiting(self.home, "compute")

        def cancel_during_check(*args):
            reply = self.health(*args)
            quick_pc.cancel(
                self.monitor, "compute", name="cedar", revision=card["revision"], confirmed=True
            )
            return reply

        self.peer.side_effect = cancel_during_check
        with self.assertRaises(ValueError):
            self.accept()
        self.peer.assert_called_once()
        self.assertEqual(self.auth.read_bytes(), original)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.local.exists())
        self.assertFalse(self.monitor.registry._snapshots())

    def test_round_trip_no_other_key_changes_or_automatic_work(self):
        self.prepare()
        original = b"existing entry\n"
        self.auth.parent.mkdir()
        self.auth.write_bytes(original)
        self.install()
        after = self.auth.read_bytes()
        self.assertTrue(after.startswith(original + b'restrict,expiry-time="'))
        self.assertIn(b'command="/usr/bin/python3 -I .local/share/jarvis-compute/worker.py"', after)
        self.assertEqual(
            next(self.auth.parent.glob("authorized_keys.before*")).read_bytes(), original
        )
        self.assertEqual(
            {p.name for p in self.installed.iterdir()},
            {"worker.py", "compute_metrics.py", "run", "permit.json"},
        )
        result = self.accept()
        self.assertEqual(result["name"], "cedar")
        self.peer.assert_called_once()
        self.assertFalse(self.pending.exists())
        self.assertFalse(list((self.installed / "run").iterdir()))
        self.assertEqual(quick_pc.registered(self.monitor)[0]["enabled"], True)
        with self.assertRaises(ValueError):
            self.accept()
        with self.assertRaises(ValueError):
            self.helper["install"](
                self.kit, self.remote, self.invite, "pilot@192.168.20.7", HOST_KEY
            )
        with self.assertRaises(ValueError):
            quick_pc.prepare(self.monitor, **self.args)
        with self.auth.open("ab") as f:
            f.write(b"later key\n")
        self.helper["remove"](self.kit, self.remote, self.invite)
        self.assertEqual(self.auth.read_bytes(), original + b"later key\n")
        self.assertFalse(self.installed.exists())
        self.monitor.registry.enable("cedar", False)
        (row,) = quick_pc.registered(self.monitor)
        quick_pc.forget(self.monitor, name="cedar", revision=row["revision"], confirmed=True)
        self.assertFalse(self.local.exists())
        self.assertEqual(quick_pc.registered(self.monitor), [])

    def test_generated_ssh_arguments_require_a_matching_pinned_key(self):
        self.prepare()
        self.install()
        self.accept()
        request = {"type": "telemetry"}
        pc = self.monitor.registry._read("cedar")
        with patch("subprocess.Popen", side_effect=OSError("synthetic")) as launch:
            with self.assertRaises(OSError):
                ORIGINAL_EXCHANGE(self.monitor.home, pc, request, threading.Event(), 2)
            argv = launch.call_args.args[0]
            self.assertEqual(argv[-1], self.public["target"])
            self.assertIn("-oGlobalKnownHostsFile=/dev/null", argv)
            self.assertIn("-oIdentityAgent=none", argv)
            self.assertIn("-oStrictHostKeyChecking=yes", argv)
            self.assertIn("-oHostKeyAlgorithms=ssh-ed25519", argv)
            self.assertIn(f'-oUserKnownHostsFile="{self.local / "known_hosts"}"', argv)
            self.assertNotIn(json.loads(self.receipt)["token"], str(argv))
            pin = self.local / "known_hosts"
            for bad in (
                b"",
                b"* " + HOST_KEY.encode() + b"\n",
                b"192.168.20.7 " + self.invite["client_key"].encode() + b"\n",
                None,
            ):
                if bad is None:
                    pin.unlink()
                else:
                    pin.write_bytes(bad)
                self.assertFalse(self.monitor.registry._snapshots())
                with self.assertRaises(ValueError):
                    ORIGINAL_EXCHANGE(self.monitor.home, pc, request, threading.Event(), 2)
            launch.assert_called_once()

    def test_name_expiry_confirmation_and_path_checks(self):
        for change in (
            dict(name="../outside"),
            dict(name=""),
            dict(name=True),
            dict(name="host"),
            dict(days=0),
            dict(days=31),
            dict(days=True),
            dict(label="A\nB"),
            dict(confirmed=1),
            dict(confirmed=False),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                quick_pc.prepare(self.monitor, **(self.args | change))
        self.assertFalse(self.pending.exists())
        self.prepare()
        with self.assertRaises(ValueError):
            quick_pc.prepare(self.monitor, **self.args)
        with self.assertRaises(ValueError):
            quick_pc.asset("../sensitive.py")
        with self.assertRaises(ValueError):
            quick_pc.archive(self.invite, {"../../a.py": b""})
        self.peer.assert_not_called()

    def test_untrusted_receipts_never_connect(self):
        self.prepare()
        self.install()
        current = json.loads(self.receipt)
        for data in (
            {"kind": "ai"},
            {"v": True},
            {"name": "../bad"},
            {"token": "0" * 64},
            {"nonce": "b" * 64},
            {"host_key": self.invite["client_key"]},
            {"host_key": HOST_KEY + "\nextra"},
            {"target": "root@192.168.20.7"},
            {"target": "pilot@192.168.20.7 -oX"},
            {"target": "pilot@127.0.0.1"},
            {"target": "pilot@8.8.8.8"},
            {"target": False},
            {"profile": "extra"},
            {"command": "unused"},
        ):
            with self.subTest(change=list(data)), self.assertRaises(ValueError):
                quick_pc.preview(self.monitor, receipt=json.dumps(current | data))
        for raw in ["{}", "", "{" * 4097, '["secret"]', self.receipt.replace("{", '{"v":1,', 1)]:
            with self.assertRaises(ValueError):
                quick_pc.preview(self.monitor, receipt=raw)
        with self.assertRaises(ValueError):
            self.accept(receipt=self.receipt.replace("20.7", "20.8"))
        with self.assertRaises(ValueError):
            self.accept(confirmed=1)
        with self.assertRaises(ValueError):
            self.accept(revision="stale")
        with patch("time.time", return_value=self.invite["accept_until"]):
            with self.assertRaises(ValueError):
                self.accept()
        (self.home / "ssh-routes.json").write_text(json.dumps({current["target"]: "192.168.20.8"}))
        with self.assertRaises(ValueError):
            self.accept()
        self.peer.assert_not_called()

    def test_cancel_stop_and_malformed_probe_fail_without_enrollment(self):
        self.prepare()
        self.install()
        self.lease.set()
        with self.assertRaises(ValueError):
            self.accept()
        self.lease.clear()
        self.peer.assert_not_called()
        for failure in (OSError(), ValueError(), subprocess.TimeoutExpired("fixture", 1)):
            self.peer.side_effect = failure
            with self.assertRaises(ValueError):
                self.accept()
        self.peer.side_effect = None
        for reply in [
            {},
            {"telemetry": {}},
            {"telemetry": SAMPLE, "other": True},
            {"telemetry": SAMPLE | {"threads": 0}},
        ]:
            self.peer.return_value = reply, 0, 0
            with self.assertRaises(ValueError):
                self.accept()

        def revoked(*args):
            ok = self.health(*args)
            self.monitor.stop_generation += 1
            return ok

        self.peer.side_effect = revoked
        with self.assertRaises(ValueError):
            self.accept()
        self.assertTrue(self.pending.exists())
        self.assertFalse(self.local.exists())
        self.peer.side_effect = self.health
        self.accept()

    def test_helper_refuses_existing_worker_and_linked_authorizations(self):
        self.prepare()
        self.auth.parent.mkdir()
        saved = self.remote / "keep"
        saved.write_text("earlier entry\n")
        self.auth.symlink_to(saved)
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.kit / "jarvis-pair.json").exists())
        self.auth.unlink()
        self.installed.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.kit / "jarvis-pair.json").exists())
        self.assertEqual(saved.read_text(), "earlier entry\n")
        self.assertTrue(self.installed.is_dir())
        self.assertEqual(list(self.installed.iterdir()), [])

    def test_helper_locks_login_and_refuses_orphaned_worker_keys(self):
        self.prepare()
        with self.helper["locked_role"](self.remote, "docs"):
            with self.assertRaisesRegex(ValueError, "Another JARVIS helper"):
                self.install()
        self.assertFalse(self.auth.exists())
        for name in ("jarvis-utilities", "jarvis-agent"):
            directory = self.installed.parent / name
            directory.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "separate"):
                self.install()
            self.assertFalse(self.auth.exists())
            directory.rmdir()
        self.auth.parent.mkdir()
        old = b'command="python3 .local/share/jarvis-compute/worker.py" old-key\n'
        self.auth.write_bytes(old)
        with self.assertRaisesRegex(ValueError, "authorization"):
            self.install()
        self.assertEqual(self.auth.read_bytes(), old)
        self.assertFalse((self.kit / "jarvis-pair.json").exists())
        self.assertFalse(self.installed.exists())

    def test_helper_removal_leaves_extra_files_and_foreign_locks_alone(self):
        self.prepare()
        self.install()
        before = self.auth.read_bytes()
        added = self.installed / "pool-permit.json"
        added.write_bytes(b"other configuration")
        with self.assertRaises(ValueError):
            self.helper["remove"](self.kit, self.remote, self.invite)
        self.assertEqual(added.read_bytes(), b"other configuration")
        self.assertEqual(self.auth.read_bytes(), before)
        added.unlink()
        lock = self.installed / "run/trial.guard"
        lock.symlink_to(self.auth)
        with self.assertRaises(ValueError):
            self.helper["remove"](self.kit, self.remote, self.invite)
        self.assertEqual(self.auth.read_bytes(), before)
        lock.unlink()
        self.helper["remove"](self.kit, self.remote, self.invite)
        self.assertFalse(self.installed.exists())

    def test_private_pending_path_and_extra_files_protect_local_state(self):
        self.prepare()
        self.install()
        key = self.pending / "key"
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            self.accept()
        key.chmod(0o600)
        other = self.pending / "not-mine.txt"
        other.write_text("must keep")
        with self.assertRaises(ValueError):
            self.accept()
        with patch("time.time", return_value=time.time() + 86401):
            with self.assertRaises(ValueError):
                quick_pc.prepare(self.monitor, **self.args)
        self.assertEqual(other.read_text(), "must keep")
        self.peer.assert_not_called()

    def test_forget_requires_pause_exact_revision_confirmation_and_idle(self):
        self.prepare()
        self.install()
        self.accept()
        (row,) = quick_pc.registered(self.monitor)

        def forget(revision, confirmed=True):
            quick_pc.forget(self.monitor, name=row["name"], revision=revision, confirmed=confirmed)

        with self.assertRaises(ValueError):
            forget(row["revision"])
        self.monitor.registry.enable("cedar", False)
        with self.assertRaises(ValueError):
            forget(row["revision"])
        (current,) = quick_pc.registered(self.monitor)
        with self.assertRaises(ValueError):
            forget(current["revision"], False)
        self.monitor.switching = "cedar"
        with self.assertRaises(ValueError):
            forget(current["revision"])
        self.monitor.switching = None
        other = self.local / "keep"
        other.touch()
        self.assertEqual(quick_pc.registered(self.monitor), [])
        with self.assertRaises(ValueError):
            forget(current["revision"])
        self.assertTrue((self.local / "key").exists())
        self.assertTrue(other.exists())


ORIGINAL_EXCHANGE = compute_nodes.exchange
