"""Exercise PC setup with synthetic private registrations and a simulated worker."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_release

from jarvis import agent_nodes

PATH = "/api/agents/inventory"


class InventoryTests(test_release.Fixture):
    request = test_release.WebTests.request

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

    def add_pc(self, name="worker", **overrides):
        item = dict(
            id=name,
            target="synthetic@192.168.1.2",
            label="Test PC",
            expires=int(time.time()) + 500,
            enabled=False,
            profile="nine",
        )
        item.update(overrides)
        path = self.folder / (name + ".key")
        path.write_text("synthetic-key-material")
        path.chmod(0o600)
        agent_nodes.save(self.folder, item)
        return item

    def health(self, root, item, payload, cancel, timeout):
        self.assertEqual(root, self.folder)
        self.assertEqual(payload, {"type": "health"})
        self.assertLessEqual(timeout, 6)
        return (
            dict(
                version=1,
                profile=item["profile"],
                model=agent_nodes.PROFILES[item["profile"]],
                expires=item["expires"],
                capabilities=["coding", "review"],
            ),
            1,
            1,
        )

    def api(self, body=None, status=200, **options):
        code, raw, _ = self.request(options.pop("path", PATH), body, **options)
        self.assertEqual(code, status, raw)
        for secret in ("synthetic", "192.168", str(self.root), "private-sample"):
            self.assertNotIn(secret.encode(), raw)
        return json.loads(raw)

    def command(self, action="enable"):
        pc = self.api()["pcs"][0]
        return dict(agent=pc["id"], revision=pc["revision"], action=action)

    def test_inventory_local_only_paused_enabled_expired_and_missing_folder(self):
        self.folder.rmdir()
        self.assertEqual(self.api(), dict(pcs=[], issues=[], limit=8))
        self.folder.mkdir(mode=0o700)
        self.add_pc("alpha")
        self.add_pc("beta", enabled=True, profile="cpu")
        self.add_pc("gamma", enabled=True, expires=1)
        data = self.api()
        self.assertFalse(data["issues"])
        self.assertEqual([pc["state"] for pc in data["pcs"]], ["paused", "enabled", "expired"])
        self.assertEqual(data["pcs"][1]["model"], agent_nodes.PROFILES["cpu"])
        self.assertEqual(data, self.api())
        pc = data["pcs"][2]
        self.api(dict(agent="gamma", revision=pc["revision"], action="enable"), 400)
        self.exchange.assert_not_called()

    def test_only_check_and_enable_connect_disable_is_local(self):
        original = self.add_pc()
        cmd = self.command("check")
        answer = self.api(cmd)
        self.assertTrue(answer["online"])
        self.assertFalse(answer["enabled"])
        self.assertEqual(answer["capabilities"], ["coding", "review"])
        self.assertEqual(self.registry._read("worker"), original)
        self.assertFalse(self.registry.cache)
        self.assertFalse(self.registry.describe()[0]["online"])
        self.assertEqual(self.exchange.call_count, 1)
        self.assertTrue(self.api(dict(cmd, action="enable"))["enabled"])
        self.assertEqual(self.registry._read("worker"), dict(original, enabled=True))
        self.api(cmd, 400)
        self.assertEqual(self.exchange.call_count, 2)
        self.assertTrue(self.api(self.command("check"))["online"])
        self.assertTrue(self.registry.describe()[0]["online"])
        self.assertFalse(self.api(self.command("disable"))["enabled"])
        self.assertEqual(self.exchange.call_count, 3)
        self.assertEqual(self.registry._read("worker"), original)
        self.assertFalse(self.registry.cache)

    def test_roster_revision_matches_inventory_and_changes_on_rotation(self):
        self.add_pc()
        cmd = self.command()
        self.assertEqual(self.registry.describe()[0]["revision"], cmd["revision"])
        self.add_pc()
        self.assertNotEqual(self.registry.describe()[0]["revision"], cmd["revision"])
        self.api(cmd, 400)
        self.exchange.assert_not_called()

    def test_old_browser_enable_still_requires_verification(self):
        original = self.add_pc()
        self.exchange.side_effect = OSError("offline")
        self.api(dict(agent="worker", enabled=True), 400, path="/api/agents/configure")
        self.assertEqual(self.registry._read("worker"), original)
        self.exchange.side_effect = self.health
        self.api(dict(agent="worker", enabled=True), path="/api/agents/configure")
        self.assertTrue(self.registry._read("worker")["enabled"])
        self.api(dict(agent="worker", enabled=False), path="/api/agents/configure")
        self.assertEqual(self.registry._read("worker"), original)
        self.assertEqual(self.exchange.call_count, 2)

    def test_registration_issues_are_safe_and_actionable(self):
        self.add_pc("missingkey")
        (self.folder / "missingkey.key").unlink()
        self.add_pc("missingjson")
        (self.folder / "missingjson.json").unlink()
        self.add_pc("public", target="synthetic@1.1.1.1")
        self.add_pc("invalid", profile=[])
        self.add_pc("untrusted")
        (self.folder / "untrusted.json").chmod(0o644)
        self.add_pc("link")
        key = self.folder / "link.key"
        key.unlink()
        key.symlink_to(self.folder / "invalid.key")
        data = self.api()
        self.assertFalse(data["pcs"])
        for reason in ("missing its key", "missing its registration", "invalid", "permissions"):
            self.assertIn(reason, " ".join(data["issues"]))
        self.folder.chmod(0o755)
        self.assertIn("permissions", self.api()["issues"][0])
        self.exchange.assert_not_called()

    def test_browser_only_exact_request_no_ssh_or_extra_fields(self):
        self.add_pc()
        cmd = self.command()
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Authorization": "Bearer " + self.app.companion_token},
            {"Origin": "https://example.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            for body in (None, cmd):
                self.api(body, 403, headers=headers)
        for body in (None, cmd):
            self.api(body, 400, path=PATH + "?agent=worker")
        for payload in (
            {},
            dict(cmd, target="synthetic@192.168.1.2"),
            dict(cmd, action="run"),
            dict(cmd, agent="../worker"),
            dict(cmd, agent="iphone"),
            dict(cmd, agent=[]),
            dict(cmd, revision=1),
            dict(cmd, revision="x" * 600),
            dict(cmd, action=[]),
        ):
            self.api(payload, 400)
        self.exchange.assert_not_called()
        self.assertFalse(self.registry._read("worker")["enabled"])

    def test_failed_worker_verification_never_enables(self):
        original = self.add_pc()
        cmd = self.command()
        for changes in (
            dict(version=True),
            dict(profile="cpu"),
            dict(model="private-sample"),
            dict(expires=1),
            dict(capabilities=["shell"]),
        ):
            self.exchange.side_effect = None
            response, _, _ = self.health(self.folder, original, {"type": "health"}, None, 6)
            self.exchange.return_value = dict(response, **changes), 1, 1
            self.api(cmd, 400)
        self.exchange.side_effect = OSError("private-sample")
        self.api(cmd, 400)
        self.assertEqual(self.registry._read("worker"), original)

    def test_stale_key_before_and_during_check(self):
        original = self.add_pc()
        cmd = self.command()
        self.add_pc()
        self.api(cmd, 400)
        self.exchange.assert_not_called()

        def rotate(*args):
            (self.folder / "worker.key").write_text("private-sample")
            return self.health(*args)

        self.exchange.side_effect = rotate
        self.api(self.command(), 400)
        self.assertEqual(self.exchange.call_count, 1)
        self.assertEqual(self.registry._read("worker"), original)

    def test_pause_can_interrupt_a_pending_verification(self):
        self.add_pc(enabled=True)
        cmd = self.command("check")
        started = threading.Event()
        finish = threading.Event()

        def slow_check(*args):
            started.set()
            self.assertTrue(finish.wait(2))
            return self.health(*args)

        self.exchange.side_effect = slow_check
        with ThreadPoolExecutor(max_workers=1) as pool:
            checking = pool.submit(self.api, cmd, 400)
            try:
                self.assertTrue(started.wait(1))
                self.api(cmd, 400)
                self.assertFalse(self.api(dict(cmd, action="disable"))["enabled"])
            finally:
                finish.set()
            checking.result(timeout=2)
        self.assertFalse(self.registry._read("worker")["enabled"])
        self.assertFalse(self.registry.cache)
        self.assertEqual(self.exchange.call_count, 1)

    def test_save_error_does_not_disclose_private_paths_or_claim_success(self):
        original = self.add_pc()
        with patch.object(agent_nodes, "save", side_effect=OSError("private-sample")):
            self.api(self.command(), 400)
        self.assertEqual(self.registry._read("worker"), original)
        self.assertFalse(self.registry.cache)

    def test_cap_and_job_race(self):
        self.add_pc("worker")
        cmd = self.command()
        for i in range(agent_nodes.MAX_WORKERS):
            self.add_pc(f"another{i}")
        result = self.api()
        self.assertEqual(
            [pc["id"] for pc in result["pcs"]], [p["id"] for p in self.registry.registrations()]
        )
        self.assertTrue(result["issues"])
        self.api(cmd, 400)
        self.exchange.assert_not_called()
        cmd = self.command()

        def busy(*args):
            self.app.team.running = {"id": "test"}
            return self.health(*args)

        self.exchange.side_effect = busy
        try:
            self.api(cmd, 400)
            self.api(cmd, 400)
            self.assertEqual(self.exchange.call_count, 1)
            self.assertFalse(self.registry._read(cmd["agent"])["enabled"])
        finally:
            self.app.team.running = None
