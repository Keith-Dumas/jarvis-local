"""A complete synthetic document checker pairing with a disposable restricted worker."""

import base64
import io
import json
import os
import runpy
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import test_qwen_warm

from jarvis import quick_docs, quick_pc, utility_runner

IP = "192.168.20.11"
TARGET = "tester@192.168.20.18"
KEY = "ssh-ed25519 " + base64.b64encode(quick_pc._RFC_KEY + bytes(range(32))).decode()


class Interfaces(unittest.TestCase):
    def test_private_primary_route_only_without_network(self):
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = b'[{"prefsrc":"8.8.8.8"}]'
            with self.assertRaises(ValueError):
                quick_docs._hub_ip()
            run.return_value.stdout = json.dumps(
                [{"prefsrc": "10.20.30.40", "metric": 80}, {"prefsrc": IP, "metric": 4}]
            ).encode()
            self.assertEqual(quick_docs._hub_ip(), IP)
            self.assertEqual(run.call_args.args[0][-3:], ["route", "show", "default"])


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").is_file(), "OpenSSH client required")
class DocsTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        self.pc = self.app.compute
        self.kit = self.root / "docs-kit"
        self.remote = self.root / "helper"
        self.remote.mkdir(mode=0o700)
        self.auth = self.remote / ".ssh/authorized_keys"
        self.auth.parent.mkdir(mode=0o700)
        self.auth.write_bytes(b"other key\n")
        self.installed = self.remote / ".local/share/jarvis-utilities"
        self.registered = self.app.utilities.root / "devices/cedar"
        self.pipe = self.enterContext(
            patch.object(utility_runner, "_pipe", side_effect=self.bridge)
        )
        self.enterContext(patch.object(quick_docs, "_hub_ip", return_value=IP))
        self.peer_address = IP
        self.params = dict(name="cedar", label="Cedar", days=1, confirmed=True)
        self.offer = quick_docs.prepare(self.pc, **self.params)
        self.assertEqual(self.offer["hub_ip"], IP)
        raw = base64.b64decode(self.offer["zip_base64"])
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(json.loads(z.read("invite.json"))["kind"], "docs")
            self.assertNotIn("local_key", json.loads(z.read("invite.json")))
            self.assertNotIn("token", json.loads(z.read("invite.json")))
            self.assertNotIn("key", z.namelist())
            z.extractall(self.kit)
        self.worker = runpy.run_path(str(self.kit / "quick_docs.py"))
        self.invite = self.worker["_tools"](self.kit)[0]["load"](self.kit, kind="docs")

    def install(self):
        receipt = self.worker["install"](self.kit, self.remote, self.invite, TARGET, KEY)
        self.receipt = receipt.read_text()
        self.preview = quick_docs.preview(self.pc, receipt=self.receipt)
        self.assertEqual(self.preview["target"], TARGET)
        self.assertEqual(self.preview["fingerprint"], quick_pc.fingerprint(KEY))
        self.assertNotIn("token", self.preview)
        self.assertFalse(self.registered.exists())
        self.pipe.assert_not_called()

    def bridge(self, command, parts, check):
        # Substitute a real local process only after checking the complete SSH arguments.
        self.assertEqual(command[0], "/usr/bin/ssh")
        self.assertEqual(command[-1], TARGET)
        self.assertIn("-oGlobalKnownHostsFile=/dev/null", command)
        (pin,) = [x for x in command if x.startswith("-oUserKnownHostsFile=")]
        self.assertEqual(Path(pin.split('"')[1]).read_text(), f"192.168.20.18 {KEY}\n")
        check()
        reply = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", "-S", str(self.installed / "worker.py")],
            input=b"".join(parts),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=4,
            env={
                "HOME": str(self.remote),
                "SSH_CONNECTION": f"{self.peer_address} 1234 192.168.20.18 22",
            },
        )
        check()
        if reply.returncode:
            raise ValueError("Worker declined")
        return json.loads(reply.stdout)

    def accept(self, **changes):
        return quick_docs.accept(
            self.pc,
            **(
                dict(receipt=self.receipt, revision=self.preview["revision"], confirmed=True)
                | changes
            ),
        )

    def toggle(self, enabled):
        (row,) = quick_docs.registered(self.pc)
        quick_docs.enable(
            self.pc, name="cedar", revision=row["revision"], enabled=enabled, confirmed=True
        )

    def forget(self):
        (row,) = quick_docs.registered(self.pc)
        return quick_docs.forget(self.pc, name="cedar", revision=row["revision"], confirmed=True)

    def test_add_check_real_worker_revoke_and_forget(self):
        self.install()
        self.assertIn(f'restrict,from="{IP}",expiry-time="'.encode(), self.auth.read_bytes())
        self.assertIn(b'command="/usr/bin/python3 -I -B -S', self.auth.read_bytes())
        self.accept()
        self.assertEqual(self.pipe.call_args.args[1][-1], quick_docs._SAMPLE)
        self.assertFalse(self.pc.registry._snapshots())
        self.assertFalse(quick_pc.registered(self.pc))
        self.assertEqual(quick_docs.registered(self.pc)[0]["enabled"], True)
        with self.assertRaises(ValueError):
            self.forget()
        document = self.workspace / "sample.jsonl"
        data = b'{"prompt":"fictional","response":"hello"}\n' * 2
        document.write_bytes(data)
        pending = dict(action="preview", device="cedar", path="sample.jsonl")
        ticket = self.api("utilities", pending)
        self.assertEqual(self.pipe.call_count, 1)
        self.toggle(False)
        self.toggle(True)
        self.assertIsNone(self.app.utilities.ticket)
        self.assertEqual(self.pipe.call_count, 1)
        ticket = self.api("utilities", pending)
        self.api("utilities", dict(action="run", id=ticket["id"], confirmed=True))
        self.app.utilities.worker.join(4)
        result = self.api("utilities")["job"]
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["report"]["duplicate_lines"], 1)
        self.assertEqual(result["report"]["examples"], 2)
        self.assertEqual(self.pipe.call_args.args[1][-1], data)
        self.assertEqual(document.read_bytes(), data)
        self.assertEqual({p.name for p in self.installed.iterdir()}, self.worker["FILES"])
        self.assertNotIn("fictional", json.dumps(self.db.recent_audit(8)))
        self.toggle(False)
        with self.auth.open("ab") as f:
            f.write(b"later entry\n")
        self.worker["remove"](self.kit, self.remote, self.invite)
        self.assertFalse(self.installed.exists())
        self.assertEqual(self.auth.read_bytes(), b"other key\nlater entry\n")
        self.forget()
        self.assertFalse(self.registered.exists())
        self.assertEqual(quick_docs.registered(self.pc), [])

    def test_helper_rejects_login_already_used_for_compute_or_ai(self):
        for name in ("jarvis-compute", "jarvis-agent"):
            root = self.installed.parent / name
            root.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "separate"):
                self.install()
            self.assertEqual(self.auth.read_bytes(), b"other key\n")
            self.assertFalse((self.kit / "jarvis-pair.json").exists())
            self.assertFalse(self.installed.exists())
            root.rmdir()

    def test_reject_wrong_permission_source_and_stale_pairing(self):
        self.install()
        with self.assertRaises(ValueError):
            self.accept(confirmed=False)
        with self.assertRaises(ValueError):
            quick_pc.preview(self.pc, receipt=self.receipt)
        with self.assertRaises(ValueError):
            self.accept(receipt=self.receipt + "\n")
        self.pc.change("stop")
        with self.assertRaises(ValueError):
            self.accept()
        self.pc.change("reset")
        self.app.team.pause_remote(True)
        with self.assertRaises(ValueError):
            self.accept()
        self.app.team.pause_remote(False)
        self.pipe.assert_not_called()
        self.peer_address = "192.168.20.49"
        with self.assertRaises(ValueError):
            self.accept()
        self.peer_address = IP
        bad = json.dumps(json.loads(self.receipt) | dict(token="b" * 64))
        view = quick_docs.preview(self.pc, receipt=bad)
        with self.assertRaises(ValueError):
            self.accept(receipt=bad, revision=view["revision"])
        self.assertFalse(self.registered.exists())
        self.accept()
        with self.assertRaises(ValueError):
            self.accept()

    def test_grant_and_ssh_route_changes_cannot_redirect_file(self):
        self.install()
        route = self.app.agent.settings.home / "ssh-routes.json"
        route.write_text(json.dumps({TARGET: "192.168.20.19"}))
        with self.assertRaises(ValueError):
            self.accept()
        self.pipe.assert_not_called()
        route.unlink()
        self.accept()
        record = self.app.utilities._registration("cedar")[0]
        route.write_text(json.dumps({TARGET: "192.168.20.19"}))
        argv = utility_runner._remote_command(self.app.utilities.root, record)
        self.assertEqual(
            argv[-3:], ["-oHostName=192.168.20.19", "-oHostKeyAlias=192.168.20.18", TARGET]
        )
        self.assertIn("-oGlobalKnownHostsFile=/dev/null", argv)
        (self.registered / "known_hosts").unlink()
        with self.assertRaises(ValueError):
            utility_runner._remote_command(self.app.utilities.root, record)
        self.assertEqual(quick_docs.registered(self.pc), [])
        self.assertEqual(self.pipe.call_count, 1)

    def test_inflight_pause_missing_or_unexpected_files_no_overwrite(self):
        self.install()

        def revoke(*args):
            result = self.bridge(*args)
            self.app.team.pause_remote(True)
            return result

        self.pipe.side_effect = revoke
        with self.assertRaises(ValueError):
            self.accept()
        self.assertFalse(self.registered.exists())
        self.app.team.pause_remote(False)
        self.pipe.side_effect = self.bridge
        self.accept()
        with self.assertRaises(ValueError):
            quick_docs.prepare(self.pc, **self.params)
        with self.assertRaises(ValueError):
            self.worker["install"](self.kit, self.remote, self.invite, TARGET, KEY)
        sentinel = self.installed / "foreign"
        sentinel.touch()
        original = self.auth.read_bytes()
        with self.assertRaises(ValueError):
            self.worker["remove"](self.kit, self.remote, self.invite)
        self.assertEqual(self.auth.read_bytes(), original)
        self.assertTrue(sentinel.exists())
        (self.registered / "key").write_bytes(b"unrelated")
        self.assertEqual(quick_docs.registered(self.pc), [])
        self.assertTrue((self.registered / "key").exists())
