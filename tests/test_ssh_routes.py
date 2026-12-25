"""Route a registered PC between interfaces without creating a second identity."""

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_compute

from jarvis import agent_nodes, compute_nodes, compute_pool_stream, utility_runner

TARGET = "pilot@192.168.10.4"
DEST = "192.168.10.21"
ROUTED = [f"-oHostName={DEST}", "-oHostKeyAlias=192.168.10.4", TARGET]


class SSHRouteTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / "ssh-routes.json"
        self.root = self.home / "compute-hub"
        test_compute.add_worker(self.root, target=TARGET)

    def route(self, raw=None):
        self.path.touch(mode=0o600)
        self.path.write_text(raw if raw is not None else json.dumps({TARGET: DEST}))

    def test_exact_identity_only_and_reversible(self):
        before = compute_nodes._load(self.root, "cedar")
        self.assertEqual(compute_nodes.ssh_target(self.home, TARGET), [TARGET])
        self.route()
        self.assertEqual(compute_nodes.ssh_target(self.home, TARGET), ROUTED)
        other = "other@10.100.20.3"
        self.assertEqual(compute_nodes.ssh_target(self.home, other), [other])
        self.assertEqual(compute_nodes.check_new_target(self.home, other), other)
        for target in ("other@192.168.10.4", "pilot@" + DEST, "other@" + DEST):
            with self.assertRaises(ValueError):
                compute_nodes.ssh_target(self.home, target)
        with self.assertRaises(ValueError):
            compute_nodes.check_new_target(self.home, TARGET)
        self.assertEqual(compute_nodes._load(self.root, "cedar"), before)
        self.path.unlink()
        self.assertEqual(compute_nodes.ssh_target(self.home, TARGET), [TARGET])

    def test_two_explicit_accounts_may_follow_one_pc(self):
        docs = "docs@192.168.10.4"
        for entries in ({TARGET: DEST, docs: DEST}, {docs: DEST, TARGET: DEST}):
            self.route(json.dumps(entries))
            self.assertEqual(compute_nodes.ssh_target(self.home, TARGET), ROUTED)
            self.assertEqual(compute_nodes.ssh_target(self.home, docs), [*ROUTED[:-1], docs])
            for unknown in ("extra@192.168.10.4", "docs@" + DEST, "extra@" + DEST):
                with self.assertRaises(ValueError):
                    compute_nodes.ssh_target(self.home, unknown)
            for registered in (TARGET, docs):
                with self.assertRaises(ValueError):
                    compute_nodes.check_new_target(self.home, registered)
        for account, address in (
            ("third@" + DEST, "192.168.10.4"),
            ("third@192.168.10.4", "192.168.10.23"),
            ("third@192.168.10.23", DEST),
        ):
            self.route(json.dumps({TARGET: DEST, docs: DEST, account: address}))
            with self.assertRaises(ValueError):
                compute_nodes.ssh_target(self.home, docs)

    def test_invalid_values_never_fall_back(self):
        for bad in (
            None,
            123,
            True,
            [],
            {},
            "localhost",
            "8.8.8.8",
            "127.0.0.1",
            "192.168.10.4",
            "-oProxyCommand=bad",
            "10.0.0.1\n",
            "192.168.1.4 user",
            "172.33.1.1",
            "::1",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.route(json.dumps({TARGET: bad}))
                compute_nodes.ssh_target(self.home, TARGET)

    def test_no_chain_or_conflicting_entries(self):
        for bad in (
            "[]",
            "{",
            " " * 8200,
            "null",
            '{"fake@10.0.1.1":"10.1.1.1","fake@10.0.1.1":"10.1.1.2"}',
            json.dumps({TARGET: DEST, "pilot@" + DEST: "192.168.10.2"}),
            json.dumps({TARGET: DEST, "other@192.168.10.4": "192.168.10.2"}),
            json.dumps({TARGET: DEST, "other@192.168.10.2": DEST}),
            json.dumps({"-proxy@192.168.10.4": DEST}),
            json.dumps({f"test@10.10.1.{i}": f"10.10.2.{i}" for i in range(1, 34)}),
        ):
            with self.subTest(bad=bad[:60]), self.assertRaises(ValueError):
                self.route(bad)
                compute_nodes.ssh_target(self.home, TARGET)

    def test_private_regular_file_required(self):
        self.route()
        for mode in (0o640, 0o606, 0o777, 0o4600):
            self.path.chmod(mode)
            with self.assertRaises(ValueError):
                compute_nodes.ssh_target(self.home, TARGET)
        self.path.chmod(0o600)
        real = self.home / "real"
        self.path.rename(real)
        for link in (os.symlink, os.link):
            link(real, self.path)
            with self.assertRaises(ValueError):
                compute_nodes.ssh_target(self.home, TARGET)
            self.path.unlink()
        self.path.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            compute_nodes.ssh_target(self.home, TARGET)

    def test_all_runtime_paths_use_the_same_pinned_host_and_no_replay(self):
        self.route()
        pc = compute_nodes._load(self.root, "cedar")[0]
        agent = dict(id="birch", target=TARGET, enabled=True, expires=time.time() + 100)
        stop = threading.Event()
        calls = [
            lambda: agent_nodes.exchange(
                self.home / "agents.d", agent, {"type": "health"}, stop, 5
            ),
            lambda: compute_nodes.exchange(self.root, pc, {"type": "telemetry"}, stop, 5),
            lambda: compute_pool_stream.stream(self.root, pc, {"action": "check"}, None, None),
        ]
        commands = [utility_runner._remote_command(self.home / "utilities", pc)]
        for run in calls:
            with patch("subprocess.Popen", side_effect=OSError("simulated")) as launch:
                with self.assertRaises(OSError):
                    run()
                launch.assert_called_once()
                commands.append(launch.call_args.args[0])
        for command in commands:
            self.assertEqual(command[-3:], ROUTED)
            self.assertIn("-oStrictHostKeyChecking=yes", command)
            self.assertIn("-oUpdateHostKeys=no", command)
            self.assertIn("-oIdentitiesOnly=yes", command)
            self.assertIn("-oIdentityAgent=none", command)
            self.assertIn("-oClearAllForwardings=yes", command)

    def test_invalid_route_never_dispatches(self):
        self.route("bad")
        pc = compute_nodes._load(self.root, "cedar")[0]
        with patch("subprocess.Popen") as launch:
            with self.assertRaises(ValueError):
                compute_nodes.exchange(self.root, pc, {"type": "telemetry"}, threading.Event(), 5)
            launch.assert_not_called()
