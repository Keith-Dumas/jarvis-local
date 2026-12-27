"""Pairing with disposable keys, a Unix socket fixture and no network or real weights."""

import base64
import hashlib
import importlib.util
import io
import json
import os
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_inventory, agent_nodes, agents, compute_nodes, quick_ai, quick_pc

TARGET = "fixture@192.168.50.40"
KEY = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"A" * 32).decode()
NAME = "fixture"
UNIT = "jarvis-agent.service"


class QuickAITests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ai-", dir="/tmp")))
        self.settings = SimpleNamespace(home=self.home)
        self.team = SimpleNamespace(
            registry=agent_nodes.Registry(self.settings),
            lock=threading.RLock(),
            closed=False,
            running=None,
            _remote_stop=threading.Event(),
        )
        self.team.remote_access = lambda old=None: agents.Team.remote_access(self.team, old)
        self.team.inventory = agent_inventory.Inventory(self.team)
        self.registry = self.team.registry
        self.monitor = SimpleNamespace(
            team=self.team,
            home=self.home / "compute-hub",
            lock=threading.Lock(),
            registry=compute_nodes.Registry(self.settings),
            closed=threading.Event(),
            switching=None,
        )
        self.exchange = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.health)
        )

    def health(self, root, item, body, cancel, timeout):
        self.assertEqual(root.parent, self.home)
        self.assertEqual(body, {"type": "health"})
        self.assertEqual(timeout, 6)
        self.assertEqual(item["host_key"], KEY)
        self.assertFalse(self.monitor.lock.locked())
        self.assertFalse(self.registry.lock.locked())
        return (
            dict(
                version=1,
                expires=item["expires"],
                profile=item["profile"],
                model=agent_nodes.PROFILES[item["profile"]],
                capabilities=["text"],
            ),
            1,
            1,
        )

    def prepare(self, profile="cpu", name=NAME):
        bundle = quick_ai.prepare(
            self.monitor, name=name, label="Sample PC", days=1, profile=profile, confirmed=True
        )
        self.packed = base64.b64decode(bundle["zip_base64"], validate=True)
        with zipfile.ZipFile(io.BytesIO(self.packed)) as kit:
            self.invite = json.loads(kit.read("invite.json"))
            self.assertEqual(self.invite["profile"], profile)
            self.assertEqual(quick_pc.fingerprint(self.invite["client_key"]), bundle["fingerprint"])
            self.assertEqual(set(kit.namelist()), {"invite.json", "__main__.py", *quick_ai._ASSETS})
            for path in kit.namelist():
                self.assertNotIn(b"PRIVATE KEY", kit.read(path))
        self.pending = self.home / "quick-pc/ai" / name
        self.receipt = json.dumps(
            dict(
                v=1,
                kind="ai",
                name=name,
                nonce=self.invite["nonce"],
                host_key=KEY,
                target=TARGET,
                token="0" * 64,
            )
        )
        self.view = quick_ai.preview(self.monitor, receipt=self.receipt)
        self.assertEqual(self.view["profile"], profile)
        self.assertEqual(self.view["fingerprint"], quick_pc.fingerprint(KEY))
        self.assertNotIn(self.invite["nonce"], json.dumps(self.view))

    def pair(self, **changes):
        fields = dict(receipt=self.receipt, revision=self.view["revision"], confirmed=True)
        return quick_ai.accept(self.monitor, **(fields | changes))

    def test_offline_until_exact_receipt_confirmation_and_pin_for_later_requests(self):
        self.prepare()
        self.exchange.assert_not_called()
        with self.assertRaises(ValueError):
            self.pair(confirmed=1)
        with self.assertRaises(ValueError):
            self.pair(revision="bad")
        with self.assertRaises(ValueError):
            self.pair(receipt=self.receipt.replace(".40", ".41"))
        self.exchange.assert_not_called()
        self.assertFalse(self.registry.registrations())
        self.assertEqual(self.pair()["name"], NAME)
        self.exchange.assert_called_once()
        self.assertFalse(self.pending.exists())
        (item,) = self.registry.registrations()
        self.assertEqual(item["target"], TARGET)
        self.assertTrue(item["enabled"])
        self.assertEqual(item["profile"], "cpu")
        self.assertNotIn(KEY, json.dumps(self.team.inventory.snapshot()))
        with agent_nodes._destination(self.registry.root, item) as opts:
            self.assertEqual(opts[-2:], [TARGET, "false"])
            self.assertIn("-oGlobalKnownHostsFile=/dev/null", opts)
            self.assertIn("-oStrictHostKeyChecking=yes", opts)
            self.assertIn("-oHostKeyAlgorithms=ssh-ed25519", opts)
            path = Path(
                next(o.split("=", 1)[1].strip('"') for o in opts if "UserKnownHostsFile=" in o)
            )
            self.assertEqual(path.read_text(), "192.168.50.40 " + KEY + "\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(path.exists())
        with self.assertRaises(ValueError):
            self.pair()
        self.assertEqual(self.exchange.call_count, 1)

    def test_legacy_worker_does_not_pick_up_a_quick_grant(self):
        with agent_nodes._destination(self.registry.root, dict(target=TARGET)) as opts:
            self.assertEqual(opts, [TARGET])
        self.registry.root.mkdir(mode=0o700)
        quick_pc._save(self.registry.root / "fixture.key", b"old")
        agent_nodes.save(
            self.registry.root,
            dict(
                id=NAME,
                target=TARGET,
                enabled=False,
                label="Old",
                profile="cpu",
                expires=int(time.time()) + 600,
            ),
        )
        self.assertEqual(quick_ai.registered(self.monitor), [])
        r = self.team.inventory.snapshot()["pcs"][0]["revision"]
        with self.assertRaises(ValueError):
            quick_ai.forget(self.monitor, name=NAME, revision=r, confirmed=True)
        self.assertEqual((self.registry.root / "fixture.key").read_bytes(), b"old")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_reject_unsafe_invites_before_generating_credentials(self):
        defaults = dict(name=NAME, profile="cpu", confirmed=True)
        with patch.object(quick_pc, "mint") as mint:
            for kwargs in (
                dict(profile="coder"),
                dict(profile=[]),
                dict(confirmed=1),
                dict(name="../bad"),
                dict(name="laptop"),
            ):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    quick_ai.prepare(self.monitor, **(defaults | kwargs))
            mint.assert_not_called()

    def test_reject_unsafe_receipts_and_wrong_kind_before_any_probe(self):
        self.prepare()
        for fields in (
            dict(target="root@192.168.50.40"),
            dict(target="fixture@8.8.8.8"),
            dict(target=TARGET + " -ofoo"),
            dict(host_key=KEY + "\nother"),
            dict(nonce="0" * 64),
            dict(token="1" * 64),
            dict(kind="compute"),
            dict(host_key=self.invite["client_key"]),
            dict(profile="nine"),
            dict(extra=True),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                quick_ai.preview(
                    self.monitor, receipt=json.dumps(json.loads(self.receipt) | fields)
                )
        with (
            patch("jarvis.compute_dedicated.reserved", return_value=True),
            self.assertRaises(ValueError),
        ):
            self.pair()
        self.team._remote_stop.set()
        with self.assertRaises(ValueError):
            self.pair()
        self.exchange.assert_not_called()
        self.assertTrue(self.pending.exists())

    def test_failed_probe_revocation_or_conflict_never_publishes_a_worker(self):
        self.prepare("qwen4-35-iq4-cpu")

        def changed(*args):
            value = self.health(*args)
            value[0]["profile"] = "nine"
            return value

        self.exchange.side_effect = changed
        with self.assertRaises(ValueError):
            self.pair()
        self.assertFalse(self.registry.registrations())

        def paused(*args):
            self.team._remote_stop.set()
            return self.health(*args)

        self.exchange.side_effect = paused
        with self.assertRaises(ValueError):
            self.pair()
        self.team._remote_stop = threading.Event()
        self.assertFalse(self.registry.registrations())

        def edited(*args):
            quick_pc._save(self.pending / "extra", b"changed")
            return self.health(*args)

        self.exchange.side_effect = edited
        with self.assertRaises(ValueError):
            self.pair()
        self.assertFalse(self.registry.root.exists())
        self.assertTrue(self.pending.exists())

    def test_same_pc_cannot_be_enrolled_twice_and_manual_edits_invalidate_the_binding(self):
        self.prepare()
        self.pair()
        with self.assertRaisesRegex(ValueError, "already"):
            self.prepare(name="other")
        self.exchange.assert_called_once()
        self.registry.configure(NAME, False)
        key = self.registry.root / "fixture.key"
        key.write_bytes(b"changed")
        (row,) = quick_ai.registered(self.monitor)
        with (
            self.assertRaises(ValueError),
            agent_nodes._destination(
                self.registry.root, agent_nodes.load(self.registry.root, NAME)
            ),
        ):
            self.fail("A rotated credential must not dispatch")
        with self.assertRaises(ValueError):
            quick_ai.forget(self.monitor, name=NAME, revision=row["revision"], confirmed=True)
        self.assertEqual(key.read_bytes(), b"changed")

    def test_local_forget_requires_paused_unchanged_kit_and_preserves_siblings(self):
        self.prepare()
        self.pair()
        (row,) = quick_ai.registered(self.monitor)

        def forget(r):
            return quick_ai.forget(self.monitor, name=NAME, revision=r["revision"], confirmed=True)

        with self.assertRaises(ValueError):
            forget(row)
        self.registry.configure(NAME, False)
        with self.assertRaises(ValueError):
            forget(row)
        (paused,) = quick_ai.registered(self.monitor)
        self.assertFalse(paused["enabled"])
        sibling = self.registry.root / "manual.txt"
        sibling.write_bytes(b"kept")
        self.assertEqual(forget(paused)["name"], NAME)
        self.assertEqual(quick_ai.registered(self.monitor), [])
        self.assertEqual(list(self.registry.root.iterdir()), [sibling])
        self.exchange.assert_called_once()


class _Health(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (
            self.path != "/v1/chat/completions"
            or body["messages"][-1]["content"] != "Synthetic prompt"
            or body.get("cache_prompt") is not False
        ):
            self.send_error(400)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"choices":[{"finish_reason":"stop","message":{"content":"Cedar"}}]}')

    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, *args):
        pass


class InstallerTests(unittest.TestCase):
    """Run the extracted helper against a disposable HOME and a private fake socket."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp", prefix="qai-")))
        self.home = self.root / "helper"
        self.home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.kit = self.root / "kit"
        self.kit.mkdir(mode=0o700)
        for path, source in quick_ai._ASSETS.items():
            (self.kit / path).write_bytes(quick_pc.asset(source))
        spec = importlib.util.spec_from_file_location("quick_fixture", self.kit / "quick_ai.py")
        helper = self.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        self.identity = helper._kit("_identity.py")
        self.login = self.identity["check_login"]
        self.auth = self.login(self.home)
        self.previous = b"# ordinary maintenance login\n"
        self.auth.write_bytes(self.previous)
        self.invite = quick_pc.mint(self.root, "ai", NAME, "Example", 1, True, profile="cpu")
        self.receipt = dict(
            v=1,
            kind="ai",
            name=NAME,
            nonce=self.invite["nonce"],
            target=TARGET,
            host_key=KEY,
            token="0" * 64,
        )
        self.builder = helper._kit("prepare.py")
        self.bundle = self.builder["contents"](
            NAME, TARGET, self.invite["expires"], self.invite["client_key"], profile="cpu"
        )
        self.runtime = self.root / "runner"
        self.model = self.root / "model"
        self.runtime.write_bytes(b"\x7fELFsynthetic")
        self.runtime.chmod(0o700)
        self.model.write_bytes(b"GGUFsynthetic")
        self.model.chmod(0o600)
        self.sha = hashlib.sha256(self.model.read_bytes()).hexdigest()
        with patch("builtins.input", side_effect=[str(self.runtime), str(self.model), self.sha]):
            self.files = helper._inputs("cpu")
        self.service = self.home / ".config/systemd/user" / UNIT
        self.installation = self.home / ".local/share/jarvis-agent"
        self.output = self.kit / "jarvis-pair.json"
        self.control = self.enterContext(
            patch.object(helper, "_control", side_effect=self.service_call)
        )
        self.enterContext(
            patch.object(helper.shutil, "disk_usage", return_value=SimpleNamespace(free=2**32))
        )

    def service_call(self, *args):
        if "LoadState" in args:
            return "not-found"
        if "FragmentPath" in args:
            return str(self.service)
        if args[0] == "start":
            address = self.installation / "run/model.sock"
            server = socketserver.UnixStreamServer(str(address), _Health)
            thread = threading.Thread(
                target=server.serve_forever, kwargs=dict(poll_interval=0.01), daemon=True
            )
            thread.start()
            self.addCleanup(thread.join, 1)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        return "active"

    def install(self):
        self.helper._install(
            self.home, self.invite, self.bundle, self.files, self.receipt, self.login
        )

    def test_paired_worker_answers_and_pause_stops_dispatch_without_real_ssh(self):
        self.install()
        settings = SimpleNamespace(home=self.root)
        team = SimpleNamespace(
            registry=agent_nodes.Registry(settings),
            lock=threading.RLock(),
            closed=False,
            running=None,
            _remote_stop=threading.Event(),
        )
        team.remote_access = lambda old=None: agents.Team.remote_access(team, old)
        monitor = SimpleNamespace(
            team=team,
            home=self.root / "compute-hub",
            registry=compute_nodes.Registry(settings),
            lock=threading.Lock(),
            closed=threading.Event(),
            switching=None,
        )
        launch = subprocess.Popen

        def local_bridge(args, **kwargs):
            self.assertEqual(args[0], "/usr/bin/ssh")
            self.assertEqual(args[-2:], [TARGET, "false"])
            self.assertIn("-oIdentityAgent=none", args)
            self.assertIn("-oStrictHostKeyChecking=yes", args)
            self.assertIn("-oGlobalKnownHostsFile=/dev/null", args)
            self.assertNotIn("Synthetic prompt", str(args))
            self.assertTrue(Path(args[args.index("-i") + 1]).is_file())
            return launch(
                ["/usr/bin/python3", "-I", str(self.installation / "worker.py"), "request"],
                **kwargs,
            )

        with patch.object(subprocess, "Popen", side_effect=local_bridge) as dispatch:
            receipt = self.output.read_text()
            view = quick_ai.preview(monitor, receipt=receipt)
            dispatch.assert_not_called()
            quick_ai.accept(monitor, receipt=receipt, revision=view["revision"], confirmed=True)
            (row,) = team.registry.describe([NAME])
            self.assertTrue(row["online"])
            result = team.registry.ask(
                NAME, "Synthetic prompt", threading.Event(), expected_revision=row["revision"]
            )
            self.assertEqual(result["answer"], "Cedar")
            calls = dispatch.call_count
            self.assertEqual(calls, 3)
            team.registry.configure(NAME, False)
            with self.assertRaises(ValueError):
                team.registry.ask(NAME, "Synthetic prompt", threading.Event())
            self.assertEqual(dispatch.call_count, calls)

    def test_helper_requires_explicit_consent_before_installing(self):
        (self.kit / "invite.json").write_text(json.dumps(self.invite))
        get = self.helper._kit

        def kit(name):
            if name == "preflight.py":
                return {"report": lambda *args: dict(review=[], active_worker_limits=[])}
            if name == "_identity.py":
                return self.identity | {"local_identity": lambda: (TARGET, KEY)}
            return get(name)

        fake = SimpleNamespace(
            version_info=(3, 11),
            flags=SimpleNamespace(isolated=True),
            platform="linux",
            argv=["quick_ai.py"],
        )
        with (
            patch.object(self.helper, "sys", fake),
            patch.object(self.helper, "_kit", side_effect=kit),
            patch.object(self.helper, "_account", return_value=self.home),
            patch.object(self.helper, "_inputs", return_value=self.files),
            patch.object(self.helper.os, "umask"),
            patch("builtins.input", side_effect=["no", "INSTALL"]),
        ):
            with self.assertRaisesRegex(ValueError, "Cancelled"):
                self.helper.main()
            self.assertEqual(self.auth.read_bytes(), self.previous)
            self.control.assert_not_called()
            self.helper.main()
        self.assertEqual(json.loads(self.output.read_bytes()), self.receipt)

    def test_install_and_remove_validates_real_bridge_on_disposable_socket(self):
        self.install()
        self.assertEqual(json.loads(self.output.read_text()), self.receipt)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            (self.installation / "models/nine.gguf").read_bytes(), self.model.read_bytes()
        )
        self.assertEqual(
            self.auth.read_bytes(), self.previous + self.bundle["worker/authorized_key"]
        )
        self.assertIn(b"restrict,expiry-time=", self.auth.read_bytes())
        self.assertIn(b"worker.py", self.auth.read_bytes())
        self.assertIn(b"ProtectHome=tmpfs", self.service.read_bytes())
        self.assertEqual(self.identity["fingerprint"](KEY), quick_pc.fingerprint(KEY))
        self.assertEqual(
            self.helper._validate(self.invite, quick_pc.fingerprint),
            quick_pc.fingerprint(self.invite["client_key"]),
        )
        with self.assertRaises(ValueError):
            self.install()
        with patch("builtins.input", return_value="REMOVE"):
            with self.assertRaises(ValueError):
                self.helper._remove(self.home, dict(self.invite, nonce="1" * 64))
            self.helper._remove(self.home, self.invite)
        self.assertEqual(self.auth.read_bytes(), self.previous)
        self.assertFalse(self.service.exists())
        self.assertFalse(self.installation.exists())
        self.assertEqual(self.model.read_bytes(), b"GGUFsynthetic")
        self.assertEqual(len(list(self.installation.parent.glob("jarvis-ai-retired-*"))), 1)

    def test_expired_pairing_blocks_new_install_but_can_retire(self):
        stale = dict(self.invite, accept_until=int(time.time()) - 1)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.helper._validate(stale, quick_pc.fingerprint)
        self.assertTrue(self.helper._validate(stale, quick_pc.fingerprint, removing=True))
        with self.assertRaisesRegex(ValueError, "expired"):
            self.helper._install(
                self.home, stale, self.bundle, self.files, self.receipt, self.login
            )
        self.assertFalse(self.installation.exists())

    def test_a_second_role_cannot_start_or_change_a_helpers_login(self):
        with self.identity["locked_role"](self.home, "compute"):
            with self.assertRaisesRegex(ValueError, "Another JARVIS helper"):
                self.install()
        for other in ("jarvis-compute", "jarvis-utilities"):
            root = self.installation.parent / other
            root.mkdir(mode=0o700, parents=True)
            with self.assertRaises(ValueError):
                self.install()
            root.rmdir()
        self.control.assert_not_called()
        self.assertFalse(self.installation.exists())
        self.assertFalse(self.output.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous)

    def test_stale_login_cannot_reactivate_on_a_new_install(self):
        existing = self.previous + self.bundle["worker/authorized_key"]
        self.auth.write_bytes(existing)
        with self.assertRaises(ValueError):
            self.install()
        self.control.assert_not_called()
        self.assertFalse(self.installation.exists())
        self.assertEqual(self.auth.read_bytes(), existing)

    def test_no_start_on_wrong_checksum_or_existing_unit(self):
        self.model.write_bytes(b"GGUFchanged")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            self.install()
        self.assertFalse(self.service.exists())
        self.assertFalse(self.installation.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous)
        self.service.write_text("existing deployment")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.install()
        self.assertEqual(self.service.read_text(), "existing deployment")
        self.assertFalse(self.output.exists())
        self.assertFalse(any(c.args[0] == "start" for c in self.control.call_args_list))

    def test_no_auth_on_failed_health_and_cleanup(self):
        with (
            patch.object(self.helper, "_ready", side_effect=ValueError("not ready")),
            self.assertRaisesRegex(ValueError, "not ready"),
        ):
            self.install()
        self.assertFalse(self.service.exists())
        self.assertFalse(self.installation.exists())
        self.assertEqual(self.auth.read_bytes(), self.previous)
        self.assertFalse(self.output.exists())
        self.assertIn(("stop", UNIT), [c.args for c in self.control.call_args_list])

    def test_auth_and_service_rollback_on_receipt_failure(self):
        write = self.helper._write

        def fail(path, data):
            if path == self.output:
                raise OSError("Synthetic failure")
            write(path, data)

        with (
            patch.object(self.helper, "_write", side_effect=fail),
            self.assertRaisesRegex(OSError, "Synthetic failure"),
        ):
            self.install()
        self.assertEqual(self.auth.read_bytes(), self.previous)
        self.assertFalse(self.service.exists())
        self.assertFalse(self.installation.exists())

    def test_no_symlink_or_mismatched_format(self):
        fake = self.root / "alias"
        fake.symlink_to(self.runtime)
        for file in (self.model, fake):
            with (
                self.subTest(file=file),
                patch("builtins.input", return_value=str(file)),
                self.assertRaises(ValueError),
            ):
                self.helper._inputs("tiny4")
        self.auth.unlink()
        self.auth.symlink_to(self.model)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(self.model.read_bytes(), b"GGUFsynthetic")

    def test_all_supported_profiles_have_matching_kit_files(self):
        self.assertEqual(set(self.builder["PROFILES"]), set(quick_ai.PROFILES))
        preflight = self.helper._kit("preflight.py")
        self.assertEqual(set(preflight["PROFILES"]) - {"documents"}, set(quick_ai.PROFILES))
        worker = self.helper._kit("worker.py")
        for profile, name in quick_ai.PROFILES.items():
            with self.subTest(profile=profile):
                kit = self.builder["contents"](
                    NAME, TARGET, self.invite["expires"], self.invite["client_key"], profile=profile
                )
                self.assertEqual(worker["PROFILES"][profile][0], name)
                expected = set(
                    json.loads(kit["deployment.manifest.json"])["worker_files_under_jarvis_agent"]
                )
                inputs = [str(self.runtime), str(self.model)]
                if profile not in self.helper.HASHES:
                    inputs.append(self.sha)
                elif profile in (
                    "qwen4-35-iq3",
                    "qwen4-35-iq4-cpu",
                    "horizon-heretic",
                    "horizon7-heretic",
                ):
                    inputs.append(str(self.model))
                with patch("builtins.input", side_effect=inputs):
                    files = self.helper._inputs(profile)
                self.assertEqual(set(files) | {"profile", "worker.py"}, expected)
                self.assertTrue(all(len(sha) == 64 for _, sha in files.values()))
