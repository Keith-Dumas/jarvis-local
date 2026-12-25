"""Temporary hub and desktop, fake SSH transport, status-only service fixture."""

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes, compute_dedicated, compute_nodes, compute_roles

PROJECT = Path(__file__).resolve().parents[1]


def load(path):
    source = PROJECT / path
    spec = importlib.util.spec_from_file_location(source.stem, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("scripts/compute_role_setup.py")
dedicated = load("scripts/compute_dedicated_setup.py")
hub = load("scripts/compute_hub.py")
install = load("deploy/compute/role_install.py")
helpers = load("deploy/compute/dedicated_install.py")
switch = load("deploy/compute/role_switch.py")
worker = load("deploy/compute/worker.py")


class RoleSetupTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = tmp / "desktop"
        self.root = self.home / ".local/share/jarvis-compute"
        self.agent = self.root.parent / "jarvis-agent"
        self.unit = self.home / ".config/systemd/user/jarvis-agent.service"
        self.unit.parent.mkdir(parents=True)
        self.unit.write_bytes((PROJECT / "deploy/agents/jarvis-agent.service").read_bytes())
        self.target = "fixture@192.168.20.7"
        for folder in (self.root, self.agent):
            (folder / "run").mkdir(parents=True)
        self.old = b"# former fixture worker"
        self.enterContext(patch.object(install, "ORIGINAL", hashlib.sha256(self.old).hexdigest()))
        self.worker = self.root / "worker.py"
        self.worker.write_bytes(self.old)
        (self.agent / "worker.py").write_bytes(b"# AI worker")
        self.profile = self.agent / "profile"
        self.expires = int(time.time()) + 900
        self.profile.write_text(f"nine {self.expires}\n")
        self.profile.chmod(0o664)
        settings = SimpleNamespace(home=tmp / "hub")
        self.compute = compute_nodes.Registry(settings)
        self.ai = agent_nodes.Registry(settings)
        self.ai.root.mkdir(parents=True)
        self.key = self.ai.root / "assistant.key"
        self.key.touch()
        self.peer = dict(
            id="assistant",
            label="AI",
            profile="nine",
            enabled=False,
            target=self.target,
            expires=self.expires,
        )
        agent_nodes.save(self.ai.root, self.peer)
        self.pc = self.compute.root / "devices/cedar"
        self.pc.mkdir(parents=True)
        self.base = dict(
            token="de" * 32, profiles=["compression", "randomx"], expires=self.expires + 90
        )
        (self.root / "permit.json").write_text(json.dumps(self.base))
        (self.pc / "device.json").write_text(
            json.dumps(dict(self.base, id="cedar", target=self.target, label="PC"))
        )
        (self.pc / "key").touch()
        item, stamp, token = compute_nodes._load(self.compute.root, "cedar")
        self.binding = compute_dedicated.binding(item, stamp, token)
        grant = dict(expires=self.base["expires"], max_threads=12)
        (self.root / "dedicated.json").write_text(
            json.dumps(dict(grant, identity=worker.identity(self.base)))
        )
        folder = self.compute.root / "dedicated"
        folder.mkdir()
        (folder / "cedar.json").write_text(json.dumps(dict(grant, binding=self.binding)))
        self.local = self.compute.root / "roles/cedar.json"
        self.pending = self.local.with_name(".cedar.pending")
        self.state = self.local.with_suffix(".state")
        self.remote = self.root / "role-permit.json"
        self.marker = self.root / "run/ai-role.json"
        self.status = dict(
            Id=self.unit.name,
            LoadState="loaded",
            UnitFileState="disabled",
            ActiveState="inactive",
            MainPID="0",
            FragmentPath=str(self.unit),
            DropInPaths="",
            NeedDaemonReload="no",
            ExecStart="{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I "
            + str(self.agent)
            + "/worker.py serve ; }",
        )
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.transport))
        self.log = []
        self.lose = self.run_inline = False

    def transport(self, args, **kwargs):
        if args[0] == "/usr/bin/systemctl":
            self.assertEqual(args[1:4], ["--user", "show", "--all"])
            self.assertEqual(args[-1], self.unit.name)
            data = "\n".join(f"{k}={v}" for k, v in self.status.items()).encode()
            return SimpleNamespace(stdout=data)
        self.assertEqual(args[:-2], compute_nodes.SSH)
        self.assertEqual(args[-2], self.target)
        data = kwargs["input"]
        body = json.loads(data)
        self.assertNotIn(body["token"], repr(args))
        self.assertNotIn(self.base["token"], repr(args))
        self.log.append(body)
        if self.run_inline:
            cmd = shlex.split(args[-1])
            self.assertEqual(cmd[:-1], ["/usr/bin/python3", "-I", "-c"])
            with (
                patch.object(Path, "home", return_value=self.home),
                patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data))),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                exec(compile(cmd[-1], "<fixture>", "exec"), {"__name__": "__main__"})
            self.assertEqual(out.getvalue(), "ok\n")
        else:
            install.apply(self.home, body, helpers, switch)
        if self.lose:
            raise subprocess.TimeoutExpired("synthetic SSH", 45)
        return SimpleNamespace(returncode=0, stdout=b"ok\n")

    def change(self, action="enable"):
        setup.run(self.compute, action, "cedar", "assistant")

    def test_two_shard_gpu_profile_requires_its_own_matching_grant(self):
        agent_nodes.save(self.ai.root, dict(self.peer, profile="qwen4-35-iq3"))
        with self.assertRaises(ValueError):
            self.change()
        self.profile.write_text(f"qwen4-35-iq3 {self.expires}\n")
        self.change()
        self.assertEqual(self.log[-1]["profile"], "qwen4-35-iq3")

    def test_role_grant_matches_both_runtimes_and_preserves_setup(self):
        self.change()
        self.assertEqual((self.root / "worker.py.before-role").read_bytes(), self.old)
        self.assertEqual(self.worker.read_bytes(), setup.source("worker.py"))
        self.assertEqual(
            (self.root / "role_switch.py").read_bytes(), setup.source("role_switch.py")
        )
        self.assertEqual(
            json.loads((self.agent / "profile.before-role.json").read_text()),
            dict(mode="0664", content=f"nine {self.expires}\n"),
        )
        for path in (
            self.profile,
            self.worker,
            self.local,
            self.remote,
            self.root / "role_switch.py",
        ):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        pair = compute_roles._pair(self.compute.root, "cedar")
        self.assertEqual(pair.mode, "compute")
        self.assertEqual(pair.agent, self.peer)
        self.assertNotEqual(pair.token, self.base["token"])
        with (
            patch.object(worker, "ROOT", self.root),
            patch.object(worker, "RUN", self.root / "run"),
        ):
            grant = switch._grant(worker, dict(token=pair.token), self.agent, self.unit)
        self.assertEqual(grant["expires"], self.expires)
        self.assertEqual(grant["unit_sha256"], hashlib.sha256(self.unit.read_bytes()).hexdigest())
        self.assertFalse(self.marker.exists())
        self.change()
        self.assertEqual(json.loads(self.remote.read_text()), grant)
        self.assertEqual(self.ai.registrations(), [self.peer])
        setup.run(self.compute, "disable", "cedar")
        self.assertFalse(any(p.exists() for p in (self.local, self.remote, self.pending)))
        self.assertEqual(self.compute._read("cedar")["enabled"], True)
        self.assertFalse((self.home / ".ssh").exists())

    def test_actual_installer_command_works_with_current_worker(self):
        self.run_inline = True
        self.worker.write_bytes(setup.source("worker.py"))
        self.change()
        self.assertTrue(self.remote.is_file())
        self.change("disable")
        self.assertFalse(self.remote.exists())

    def test_lost_acknowledgements_keep_permission_for_retry_only(self):
        for action in ("enable", "disable"):
            self.lose = True
            with self.assertRaises(subprocess.TimeoutExpired):
                self.change(action)
            self.assertTrue(self.pending.exists())
            self.assertFalse(self.local.exists())
            self.assertEqual(self.remote.exists(), action == "enable")
            self.lose = False
            self.change(action)
            self.assertFalse(self.pending.exists())
            self.assertEqual(self.log[-2]["token"], self.log[-1]["token"])

    def test_role_locks_and_markers_protect_both_directions(self):
        for action in ("enable", "disable"):
            for lock in (
                self.root / "run/trial.guard",
                self.root / "run/trial.resource",
                self.agent / "run/agent.lock",
            ):
                with lock.open("a") as f:
                    fcntl.flock(f, fcntl.LOCK_EX)
                    with self.assertRaises(BlockingIOError):
                        self.change(action)
            for marker in (self.marker, self.state):
                marker.touch()
                with self.assertRaises(ValueError):
                    self.change(action)
                marker.unlink()
            self.assertEqual(self.remote.exists(), action == "disable")
            self.change(action)

    def test_registration_or_profile_conflict(self):
        for diff in (
            {"expires": 1},
            {"target": "other@192.168.20.7"},
            {"target": "fixture@192.168.20.8"},
            {"enabled": True},
        ):
            (self.ai.root / "assistant.json").write_text(json.dumps(dict(self.peer, **diff)))
            with self.assertRaises(ValueError):
                self.change()
        agent_nodes.save(self.ai.root, self.peer)
        (self.ai.root / "other.key").touch()
        agent_nodes.save(self.ai.root, dict(self.peer, id="other"))
        with self.assertRaises(ValueError):
            self.change()
        self.assertFalse(self.log)
        (self.ai.root / "other.json").unlink()
        self.profile.write_text("cpu 1")
        with self.assertRaises(ValueError):
            self.change()
        self.assertEqual(self.worker.read_bytes(), self.old)
        self.assertFalse(self.remote.exists())

    def test_preexisting_files_permissions_and_busy_services(self):
        for field, value in (
            ("ActiveState", "active"),
            ("DropInPaths", "unexpected"),
            ("NeedDaemonReload", "yes"),
            ("UnitFileState", "enabled"),
        ):
            with patch.dict(self.status, {field: value}), self.assertRaises(ValueError):
                self.change()
        self.profile.chmod(0o666)
        with self.assertRaises(ValueError):
            self.change()
        self.profile.chmod(0o664)
        for p in (self.root / "worker.py.before-role", self.root / "role_switch.py"):
            p.write_text("existing")
            with self.assertRaises(ValueError):
                self.change()
            self.assertEqual(p.read_text(), "existing")
            p.unlink()
        self.worker.write_text("unrecognized")
        with self.assertRaises(ValueError):
            self.change()
        self.assertEqual(self.worker.read_text(), "unrecognized")
        self.assertEqual(stat.S_IMODE(self.profile.stat().st_mode), 0o664)
        self.assertFalse(self.remote.exists())

    def test_key_change_during_transfer_never_publishes(self):
        remote = setup.remote

        def rotate(*args):
            remote(*args)
            self.key.write_text("rotated")

        with patch.object(setup, "remote", side_effect=rotate), self.assertRaises(ValueError):
            self.change()
        self.assertFalse(self.local.exists())
        self.assertTrue(self.pending.exists())
        with self.assertRaises(ValueError):
            self.change()
        self.change("disable")
        self.assertFalse(self.remote.exists())

    def test_disable_validates_matching_permission(self):
        self.change()
        raw = self.remote.read_text()
        self.remote.write_text(json.dumps(dict(json.loads(raw), token="ea" * 32)))
        with self.assertRaises(ValueError):
            self.change("disable")
        self.assertTrue(self.remote.exists())
        self.remote.write_text(raw)
        self.change("disable")
        self.assertFalse(self.remote.exists())

    def test_only_owner_group_on_legacy_configuration(self):
        for p in (self.home / ".config", self.home / ".config/systemd"):
            p.chmod(0o775)
        me = SimpleNamespace(pw_name="fixture", pw_uid=os.getuid(), pw_gid=os.getgid())
        other = SimpleNamespace(pw_name="another", pw_uid=os.getuid() + 1, pw_gid=os.getgid())
        with (
            patch.object(install.pwd, "getpwuid", return_value=me),
            patch.object(install.pwd, "getpwall", return_value=[me, other]) as users,
            patch.object(
                install.grp, "getgrgid", return_value=SimpleNamespace(gr_mem=["another"])
            ) as members,
        ):
            with self.assertRaises(ValueError):
                self.change()
            users.return_value = [me]
            with self.assertRaises(ValueError):
                self.change()
            members.return_value.gr_mem = []
            self.change()
        self.assertEqual(stat.S_IMODE((self.home / ".config").stat().st_mode), 0o775)

    def test_prevent_disabling_dedicated_or_removing_until_role_revoked(self):
        self.local.parent.mkdir()
        for path in (self.local, self.pending, self.state):
            path.touch()
            with self.assertRaisesRegex(ValueError, "compute_role_setup"):
                dedicated.run(self.compute, "disable", "cedar")
            with self.assertRaisesRegex(ValueError, "compute_role_setup"):
                hub.remove(self.compute, "cedar")
            path.unlink()
        self.assertFalse(self.log)
