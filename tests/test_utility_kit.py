"""Standalone document worker in a disposable HOME. No SSH, network or real files."""

import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from jarvis import document_audit, utility_runner

KIT = Path(__file__).resolve().parents[1] / "deploy/utilities"
SPEC = importlib.util.spec_from_file_location("utility_prepare", KIT / "prepare.py")
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)

BLOB = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
KEY = base64.b64encode(BLOB).decode()
PUBLIC = f"ssh-ed25519 {KEY} unused-comment\n"
HUB = "192.168.1.100"
TARGET = "fixture@192.168.1.101"
CONNECTION = f"{HUB} 56789 192.168.1.101 22"
SAMPLE = b"PRIVATE_TEXT_ONE\nunique example\nPRIVATE_TEXT_ONE\n"
JSONL = b'{"prompt":"PRIVATE_TEXT_ONE","response":"SAMPLE"}\n{"oops":}\n'


class UtilityKitTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kit = self.home / "staging"
        self.root = self.home / ".local/share/jarvis-utilities"
        self.expires = int(time.time()) + 3600
        self.args = dict(
            name="desk",
            target=TARGET,
            hub_ip=HUB,
            expires=self.expires,
            public=PUBLIC,
            label="Desk PC",
        )
        self.files = prepare.contents(**self.args)
        prepare.stage(self.kit, self.files)
        shutil.copytree(self.kit / "worker", self.root)
        self.registration = json.loads((self.kit / "device.json").read_bytes())
        self.permit = self.root / "permit.json"
        self.grant = json.loads(self.permit.read_bytes())
        self.worker = [sys.executable, "-I", "-B", "-S", str(self.root / "worker.py")]
        self.env = {"HOME": str(self.home), "SSH_CONNECTION": CONNECTION}

    def test_new_offline_kit_keeps_dedicated_key_private_and_expiry_exact(self):
        self.assertEqual(
            self.registration,
            dict(
                id="desk",
                target=TARGET,
                label="Desk PC",
                expires=self.expires,
                profiles=["document-audit"],
                token=self.grant["token"],
            ),
        )
        self.assertRegex(self.grant["token"], r"^[0-9a-f]{64}$")
        second = json.loads(prepare.contents(**self.args)["device.json"])
        self.assertNotEqual(second["token"], self.registration["token"])
        self.assertEqual(self.grant["hub_ip"], HUB)
        self.assertEqual(self.grant["expires"], self.expires)
        self.assertFalse(list(self.kit.rglob("key")))
        auth = (self.root / "authorized_key").read_text()
        expiry = datetime.fromtimestamp(self.expires, UTC).strftime("%Y%m%d%H%M%SZ")
        self.assertEqual(
            auth,
            f'restrict,from="{HUB}",expiry-time="{expiry}",'
            r'command="/usr/bin/python3 -I -B -S \"$HOME/.local/share/jarvis-utilities/worker.py\"" '
            f"ssh-ed25519 {KEY} jarvis-utility-desk\n",
        )
        self.assertNotIn(TARGET, auth)
        self.assertNotIn(self.grant["token"], auth)
        for path in [self.kit, *self.kit.rglob("*")]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        for line in (self.root / "SHA256SUMS").read_text().splitlines():
            digest, filename = line.split()
            self.assertEqual(
                hashlib.sha256((self.root / filename).read_bytes()).hexdigest(), digest
            )
        self.assertEqual(
            (self.root / "document_audit.py").read_bytes(),
            Path(document_audit.__file__).read_bytes(),
        )
        for path in (self.kit, self.home / "linked"):
            if path != self.kit:
                path.symlink_to(self.kit)
            with self.assertRaises(FileExistsError):
                prepare.stage(path, self.files)
        self.assertEqual(self.registration, json.loads((self.kit / "device.json").read_bytes()))

    def test_worker_key_check_rejects_reuse_with_compute_or_regular_login(self):
        # This is the same check run before installing a worker authorization.
        verify = self.root / "check_key.py"
        auth = (self.root / "authorized_key").read_bytes()
        before, after = self.home / "before", self.home / "candidate"
        cmd = [sys.executable, "-I", verify, before, after, self.root / "authorized_key"]
        for existing, allowed in [
            (b"# prior access\n", True),
            (PUBLIC.encode(), False),
            (b'restrict,command="compute" ' + PUBLIC.encode(), False),
            (auth, False),
        ]:
            before.write_bytes(existing)
            after.write_bytes(existing + auth)
            result = subprocess.run(cmd, env=self.env, capture_output=True, timeout=5)
            self.assertEqual(result.returncode == 0, allowed)
            self.assertNotIn(KEY.encode(), result.stderr)

        before.write_bytes(b"# prior access\n")
        for tampered in (
            auth.replace(b"restrict,", b""),
            auth.replace(b" -I -B -S ", b" "),
            auth.replace(b"jarvis-utilities", b"jarvis-compute"),
            auth.replace(HUB.encode(), b"10.0.1.4"),
        ):
            after.write_bytes(before.read_bytes() + tampered)
            result = subprocess.run(cmd, env=self.env, capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(KEY.encode(), result.stderr)

    def test_refuses_ambiguous_identities_expiry_and_key_options(self):
        for override in [
            {"name": "local"},
            {"name": "../../bad"},
            {"name": "host"},
            {"label": "invalid\nlabel"},
            {"target": "root@10.0.1.4"},
            {"target": "bad@203.0.113.19"},
            {"target": "-option@10.0.0.1"},
            {"target": f"worker@{HUB}"},
            {"hub_ip": "127.0.0.1"},
            {"hub_ip": "10.0.1.5/24"},
            {"hub_ip": "203.0.113.99"},
            {"public": 'command="false" ' + PUBLIC},
            {"public": PUBLIC + PUBLIC},
            {"public": "ssh-ed25519 YWJj"},
            {"expires": int(time.time())},
            {"expires": 4102444800},
            {"expires": True},
        ]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                prepare.contents(**(self.args | override))

    def test_cli_only_stages_and_refuses_existing_or_linked_input(self):
        public = self.home / "fixture.pub"
        public.write_text(PUBLIC)
        dest = self.home / "kit2"
        command = [
            sys.executable,
            "-I",
            str(KIT / "prepare.py"),
            "--target",
            TARGET,
            "--id",
            "spare",
            "--hub-ip",
            HUB,
            "--until",
            datetime.fromtimestamp(self.expires, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--out",
            str(dest),
            "--public-key",
            str(public),
        ]
        first = subprocess.run(command, env=self.env, capture_output=True, timeout=5, check=True)
        config = json.loads((dest / "device.json").read_bytes())
        self.assertEqual(config["label"], "spare")
        self.assertNotIn(config["token"].encode(), first.stdout + first.stderr)
        second = subprocess.run(command, env=self.env, capture_output=True, timeout=5)
        self.assertNotEqual(second.returncode, 0)
        self.assertFalse((self.home / ".ssh").exists())
        linked = self.home / "linked.pub"
        linked.symlink_to(public)
        command[-1] = str(linked)
        command[-3] = str(self.home / "another")
        bad = subprocess.run(command, env=self.env, capture_output=True, timeout=5)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse((self.home / "another").exists())

    def frame(self, body=SAMPLE, **overrides):
        header = dict(
            version=1,
            token=self.registration["token"],
            kind="text",
            size=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
        )
        header.update(overrides)
        return json.dumps(header).encode() + b"\n" + body

    def attempt(self, data, *, env=None, args=(), success=False):
        result = subprocess.run(
            [*self.worker, *args],
            input=data,
            capture_output=True,
            env=self.env | (env or {}),
            cwd=self.home,
            timeout=10,
        )
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(b"PRIVATE_TEXT_ONE", result.stdout)
        self.assertNotIn(self.registration["token"].encode(), result.stdout)
        if success:
            self.assertEqual(result.returncode, 0)
            self.assertLessEqual(len(result.stdout), 4096)
            self.assertEqual(result.stdout.count(b"\n"), 1)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def test_isolated_process_and_hub_pipe_match_local_without_retention(self):
        before = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        for kind, data in (
            ("text", SAMPLE),
            ("jsonl", JSONL),
            ("text", b""),
            ("text", b"alpha " * 32000 + b"\n" + b"b" * 100000),
        ):
            with self.subTest(kind=kind, size=len(data)):
                expected = document_audit.inspect_text(data, kind)
                self.assertEqual(self.attempt(self.frame(data, kind=kind), success=True), expected)
                # Replace only the SSH executable. Exercise real hub stdin framing and validation.
                runner = ["/usr/bin/env", f"SSH_CONNECTION={CONNECTION}", *self.worker]
                with (
                    patch.dict(os.environ, {"HOME": str(self.home)}),
                    patch.object(utility_runner, "_remote_command", return_value=runner),
                ):
                    output = utility_runner.run(
                        self.home,
                        data,
                        kind,
                        hashlib.sha256(data).hexdigest(),
                        (self.registration, None, self.registration["token"]),
                        lambda: None,
                    )
                self.assertEqual(output, expected)
        after = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(after, before)

    def test_rejects_malformed_header_data_and_extra_input_without_echoing(self):
        valid = self.frame()
        for bad in [
            b"",
            valid.replace(b"\n", b"", 1),
            b'{"version":1,' + valid[1:],
            b'{"x":"\xff"}\n',
            b" " * 1024 + valid,
            valid + valid,
            valid + b"\n",
            valid[:-1],
            self.frame(token="f" * 64),
            self.frame(version=True),
            self.frame(size=True),
            self.frame(size=-1),
            self.frame(size=document_audit.MAX_BYTES + 1),
            self.frame(sha256="0" * 64),
            self.frame(path="PRIVATE_TEXT_ONE"),
            self.frame(kind="other"),
            self.frame(b"PRIVATE_TEXT_ONE\x00abc"),
            self.frame(b"\xff"),
        ]:
            self.attempt(bad)

    def test_wrong_peer_original_command_and_unsafe_files_rejected(self):
        frame = self.frame()
        for env in (
            {"SSH_CONNECTION": ""},
            {"SSH_CONNECTION": "192.168.1.11 123 192.168.1.101 22"},
            {"SSH_ORIGINAL_COMMAND": "any-command"},
            {"SSH_TTY": "unexpected"},
        ):
            self.attempt(frame, env=env)
        self.attempt(frame, args=("path",))
        for path in (
            self.root,
            self.permit,
            self.root / "worker.py",
            self.root / "document_audit.py",
        ):
            old = stat.S_IMODE(path.stat().st_mode)
            path.chmod(old | 0o040)
            self.attempt(frame)
            path.chmod(old)
        self.permit.write_text(json.dumps(self.grant | {"expires": int(time.time()) - 1}))
        self.attempt(frame)
        backup = self.permit.rename(self.home / "permit-backup")
        backup.write_text(json.dumps(self.grant))
        self.permit.symlink_to(backup)
        self.attempt(frame)
        self.permit.unlink()
        self.permit.hardlink_to(backup)
        self.attempt(frame)

    def test_inflight_revocation_and_changed_grant_suppress_output(self):
        # Wait for the worker to acquire the single-request lease before revocation.
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, directory)
        with subprocess.Popen(
            self.worker,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as child:
            try:
                end = time.monotonic() + 4
                while True:
                    try:
                        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        break
                    fcntl.flock(directory, fcntl.LOCK_UN)
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.02)
                self.permit.rename(self.home / "revoked")
                output, errors = child.communicate(input=self.frame(), timeout=5)
                self.assertNotEqual(child.returncode, 0)
                self.assertEqual(output + errors, b"")
            finally:
                if child.poll() is None:
                    child.kill()

    def test_parallel_request_is_rejected_and_lock_released(self):
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.attempt(self.frame())
        finally:
            os.close(directory)
        self.attempt(self.frame(), success=True)

    def test_stalled_input_has_a_real_wall_clock_limit(self):
        # Accelerate the deadline only in this disposable copy.
        worker = self.root / "worker.py"
        worker.write_text(worker.read_text().replace("DEADLINE = 30", "DEADLINE = 1"))
        with subprocess.Popen(
            self.worker,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as child:
            try:
                child.stdin.write(b'{"version":1')
                child.stdin.flush()
                self.assertEqual(child.wait(timeout=5), -signal.SIGALRM)
                self.assertEqual(child.stdout.read() + child.stderr.read(), b"")
            finally:
                if child.poll() is None:
                    child.kill()
