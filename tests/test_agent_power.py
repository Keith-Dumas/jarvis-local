"""Only an explicitly managed worker can start or stop a service."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_agent_inventory
import test_release

from jarvis import agent_nodes, agent_power


class Power(test_release.Fixture):
    request = test_agent_inventory.InventoryTests.request
    health = test_agent_inventory.InventoryTests.health
    add_pc = test_agent_inventory.InventoryTests.add_pc
    command = test_agent_inventory.InventoryTests.command
    api = test_agent_inventory.InventoryTests.api

    def setUp(self):
        super().setUp()
        self.app = test_release.WebApp(self.agent, "synthetic-browser-" * 3)
        self.registry = self.app.team.registry
        self.folder = self.registry.root
        self.folder.mkdir(mode=0o700)
        self.exchange = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.health)
        )
        self.enterContext(patch.object(agent_nodes.subprocess, "Popen", side_effect=AssertionError))
        with (
            patch.object(self.app.watcher, "start"),
            patch.object(self.app.learning, "start"),
            patch.object(self.app.background, "start"),
        ):
            self.server = test_release.LocalServer(("127.0.0.1", 0), self.app)
        thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def managed(self):
        self.record = self.add_pc()
        directory = self.folder.parent / "agent-power"
        directory.mkdir(mode=0o700)
        self.control = directory / "worker"
        self.control.mkdir(mode=0o700)
        self.key = self.control / "control.key"
        self.key.write_text("separate synthetic control key")
        self.key.chmod(0o600)
        binding = self.control / "binding"
        binding.write_text(agent_power.binding(self.folder, self.record))
        binding.chmod(0o600)

    def test_verify_lifecycle_and_avoid_implicit_service_starts(self):
        self.managed()
        with patch.object(agent_power, "send") as send:
            before = self.api()["pcs"][0]
            self.assertEqual(before["power"], "managed")
            self.api(self.command("check"))
            self.assertFalse(send.called)
            start = self.command()
            self.assertTrue(self.api(start)["enabled"])
            self.api(start, 400)
            self.assertFalse(self.api(self.command("disable"))["enabled"])
            self.assertEqual([c.args[2] for c in send.call_args_list], ["start", "stop"])
            self.assertFalse(self.api()["pcs"][0]["stop_pending"])

    def test_failed_power_call_pauses_dispatch_and_allows_retry(self):
        self.managed()
        with patch.object(agent_power, "send") as send:
            self.api(self.command())
            send.side_effect = ValueError("unconfirmed")
            self.api(self.command("disable"), 400)
            state = self.api()["pcs"][0]
            self.assertEqual(state["state"], "paused")
            self.assertTrue(state["stop_pending"])
            send.side_effect = None
            self.api(self.command("disable"))
            self.assertFalse(self.api()["pcs"][0]["stop_pending"])

    def test_invalid_binding_and_rotated_key_block_power(self):
        self.managed()
        self.key.write_text("different key")
        with patch.object(agent_power, "send") as send:
            self.assertEqual(self.api()["pcs"][0]["power"], "unavailable")
            self.api(self.command(), 400)
            self.assertFalse(send.called)

    def test_cannot_start_if_a_different_pc_is_registered_midflight(self):
        self.managed()

        def change(*args):
            agent_nodes.save(self.folder, dict(self.record, target="other@192.168.1.3"))

        with patch.object(agent_power, "send", side_effect=change):
            self.api(self.command(), 400)
            self.assertFalse(self.exchange.called)
            self.assertEqual(self.api()["pcs"][0]["state"], "paused")

    def test_stop_does_not_confirm_an_identical_replacement_registration(self):
        self.managed()

        def replace(root, item, action):
            self.assertEqual(action, "stop")
            self.assertEqual(self.app.team.inventory.powering, "worker")
            agent_nodes.save(root, item)

        with patch.object(agent_power, "send") as send:
            self.api(self.command())
            send.side_effect = replace
            self.api(self.command("disable"), 400)
            self.assertTrue(self.api()["pcs"][0]["stop_pending"])
            self.assertIsNone(self.app.team.inventory.powering)
            send.side_effect = None
            self.api(self.command("disable"))
            self.assertFalse(self.api()["pcs"][0]["stop_pending"])

    def test_replaced_binding_or_pending_marker_is_not_acknowledged(self):
        self.managed()
        for name in ("binding", "control.key", "unconfirmed"):
            with self.subTest(name=name), patch.object(agent_power, "send") as send:
                path = self.control / name

                def replace(*args):
                    content = path.read_bytes()
                    temp = self.control / "new"
                    temp.touch(mode=0o600)
                    temp.write_bytes(content)
                    temp.replace(path)

                send.side_effect = replace
                self.api(self.command(), 400)
                self.exchange.assert_not_called()
                self.assertTrue(self.api()["pcs"][0]["stop_pending"])
                self.assertFalse(self.registry._read("worker")["enabled"])

    def test_unconfirmed_start_never_enables_the_worker_if_marker_cannot_clear(self):
        self.managed()
        with (
            patch.object(agent_power, "send"),
            patch.object(agent_power.Path, "unlink", side_effect=OSError),
        ):
            self.api(self.command(), 400)
        self.assertTrue(self.api()["pcs"][0]["stop_pending"])
        self.assertFalse(self.registry._read("worker")["enabled"])

    def test_invalid_pending_file_pauses_locally_without_contacting_a_pc(self):
        self.managed()
        with patch.object(agent_power, "send") as send:
            self.api(self.command())
            marker = self.control / "unconfirmed"
            marker.symlink_to(self.key)
            self.assertEqual(self.api()["pcs"][0]["power"], "unavailable")
            self.api(self.command("disable"), 400)
            self.assertEqual(send.call_count, 1)
            self.assertFalse(self.registry._read("worker")["enabled"])
            self.assertTrue(marker.is_symlink())

    def test_revoking_and_resuming_access_cannot_confirm_an_earlier_stop(self):
        self.managed()

        def revoke(*args):
            self.app.team.pause_remote(True)
            self.app.team.pause_remote(False)

        with patch.object(agent_power, "send") as send:
            self.api(self.command())
            send.side_effect = revoke
            self.api(self.command("disable"), 403)
            self.assertTrue(self.api()["pcs"][0]["stop_pending"])
            self.assertFalse(self.registry._read("worker")["enabled"])

    def test_role_change_prevents_service_transition_but_allows_health_check(self):
        self.managed()
        with (
            patch.object(self.app.compute, "switching", "desktop"),
            patch.object(agent_power, "send") as send,
        ):
            self.api(self.command(), 400)
            self.assertFalse(self.api()["pcs"][0]["stop_pending"])
            self.assertTrue(self.api(self.command("check"))["online"])
            send.assert_not_called()

    def test_concurrent_starts_cannot_contact_a_worker_twice(self):
        self.managed()
        begin = threading.Event()
        unblock = threading.Event()

        def hold(*args):
            begin.set()
            unblock.wait(6)

        with (
            patch.object(agent_power, "send", side_effect=hold) as send,
            ThreadPoolExecutor(1) as pool,
        ):
            start = self.command()
            call = pool.submit(self.api, start)
            try:
                self.assertTrue(begin.wait(3))
                self.api(start, 400)
            finally:
                unblock.set()
            self.assertTrue(call.result()["enabled"])
            self.assertEqual(send.call_count, 1)

    def test_pausing_security_revokes_lease_without_worker_calls(self):
        self.managed()
        with patch.object(agent_power, "send") as send:
            self.api(self.command())
            self.app.team._remote_stop.set()
            self.api(self.command("disable"), 403)
            self.assertEqual(send.call_count, 1)
            self.assertTrue(self.api()["remote_paused"])
            self.assertEqual(self.api()["pcs"][0]["state"], "paused")

    def test_arbitrary_actions_and_key_links_are_refused(self):
        self.managed()
        with self.assertRaises(ValueError):
            agent_power.send(self.folder, self.record, "reload")
        self.key.unlink()
        self.key.symlink_to(self.folder / "worker.key")
        self.api(self.command(), 400)

    def test_only_fixed_control_identity_can_be_used(self):
        self.managed()
        with patch.object(agent_power.subprocess, "Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.returncode = 0
            proc.stdout.read.return_value = b"started\n"
            agent_power.send(self.folder, self.record, "start")
            cmd = popen.call_args.args[0]
            self.assertEqual(cmd[-2:], ["jarvis-power@192.168.1.2", "start"])
            self.assertIn("-oStrictHostKeyChecking=yes", cmd)
            self.assertIn(str(self.key), cmd)
            with self.assertRaises(ValueError):
                agent_power.send(self.folder, self.record, "stop")
