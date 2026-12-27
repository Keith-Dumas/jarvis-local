"""Exercise the real browser routes with private fake registrations, never SSH."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_compute
import test_qwen_warm

from jarvis import agent_nodes, compute_dedicated, compute_metrics, compute_nodes, compute_roles


class SwitchTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.m = self.app.compute
        self.hub = self.m.home
        self.agents = self.app.team.registry
        self.agents.root.mkdir(mode=0o700, exist_ok=True)
        self.pc = test_compute.add_worker(self.hub)
        self.ai = dict(
            id="birch",
            label="AI test",
            profile="nine",
            expires=self.pc["expires"] + 100,
            target=self.pc["target"],
            enabled=False,
        )
        self.key = self.agents.root / "birch.key"
        self.key.touch(mode=0o600)
        agent_nodes.save(self.agents.root, self.ai)
        self.grant = self.hub / "roles/cedar.json"
        self.state = self.hub / "roles/cedar.state"
        self.marker = self.hub / "dedicated/cedar.json"
        item, stamp, base = compute_nodes._load(self.hub, "cedar")
        binding = compute_dedicated.binding(item, stamp, base)
        self.token = "cd" * 32
        for path, doc in (
            (self.marker, dict(binding=binding, expires=item["expires"], max_threads=12)),
            (
                self.grant,
                dict(
                    token=self.token,
                    binding=binding,
                    agent="birch",
                    profile="nine",
                    expires=item["expires"],
                    agent_expires=self.ai["expires"],
                    agent_key=list(agent_nodes.private(self.key)),
                ),
            ),
        ):
            path.parent.mkdir(mode=0o700)
            path.touch(mode=0o600)
            path.write_text(json.dumps(doc))
        self.enterContext(
            patch.object(compute_metrics, "snapshot", return_value=test_compute.SAMPLE)
        )
        self.calls = []
        self.exchange = self.enterContext(
            patch.object(compute_nodes, "exchange", side_effect=self.remote)
        )
        self.health = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.verify)
        )

    def remote(self, root, item, body, cancel, timeout):
        if body["type"] == "ai_telemetry":
            self.assertEqual(body, {"type": "ai_telemetry", "token": self.token})
            self.assertFalse(item["enabled"])
            return {"telemetry": test_compute.SAMPLE}, 0, 0
        if body == {"type": "telemetry"}:
            return {"telemetry": test_compute.SAMPLE}, 0, 0
        self.assertEqual(set(body), {"type", "role", "issued", "token", "nonce"})
        self.assertEqual(body["type"], "role_switch")
        self.assertEqual(body["token"], self.token)
        self.assertFalse(item["enabled"])
        self.assertTrue(compute_dedicated.reserved(self.root, item["target"]))
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.calls.append(body["role"])
        return dict(role=body["role"], nonce=body["nonce"]), 0, 0

    def verify(self, root, item, body, cancel, timeout):
        self.assertEqual(body, {"type": "health"})
        self.assertFalse(self.m.registry._read("cedar")["enabled"])
        self.assertFalse(self.agents._read("birch")["enabled"])
        return (
            dict(
                version=1,
                capabilities=["coding"],
                expires=item["expires"],
                profile="nine",
                model=agent_nodes.PROFILES["nine"],
            ),
            0,
            0,
        )

    def action(self, role="ai"):
        data = self.m.snapshot(refresh=False)
        self.assertNotIn(self.token, json.dumps(data))
        view = data["devices"][1]["switch_role"]
        self.assertEqual(view["agent"], "birch")
        return dict(role=role, device="cedar", confirmed=True, revision=view["revision"])

    def test_service_power_change_excludes_role_switch_until_acknowledged(self):
        action = self.action()
        with patch.object(self.app.team.inventory, "powering", "birch"):
            self.api("compute/role", action, 400)
            self.assertFalse(self.calls)
            self.assertFalse(self.state.exists())
        self.api("compute/role", action)
        self.assertEqual(self.calls, ["ai"])

    def test_remote_pause_blocks_load_and_retry_but_allows_explicit_unload(self):
        team = self.app.team
        first = self.action()
        team.pause_remote(True)
        self.api("compute/role", first, 403)
        self.assertFalse(self.state.exists())
        self.exchange.assert_not_called()
        team.pause_remote(False)
        self.api("compute/role", first)
        team.pause_remote(True)
        self.api("compute/role", self.action(), 403)
        self.assertTrue(self.agents._read("birch")["enabled"])
        self.api("compute/role", self.action("compute"))
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.assertEqual(self.calls, ["ai", "compute"])
        self.assertEqual(self.health.call_count, 1)

    def test_revoke_during_load_does_not_publish_even_after_resuming(self):
        team = self.app.team

        def revoke(root, item, body, cancel, timeout):
            self.assertFalse(cancel.is_set())
            result = self.remote(root, item, body, cancel, timeout)
            team.pause_remote(True)
            team.pause_remote(False)
            self.assertTrue(cancel.is_set())
            return result

        self.exchange.side_effect = revoke
        self.api("compute/role", self.action(), 403)
        self.health.assert_not_called()
        self.assertIsNone(self.m.switching)
        self.assertEqual(compute_roles._pair(self.hub, "cedar").mode, "pending")
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.assertFalse(self.m.registry._read("cedar")["enabled"])
        self.exchange.side_effect = self.remote
        self.api("compute/role", self.action())
        self.assertTrue(self.agents._read("birch")["enabled"])

    def test_revocation_during_model_verification_prevents_publication_or_retry(self):
        team = self.app.team
        for healthy in (True, False):
            with self.subTest(healthy=healthy):

                def revoke(*args):
                    team.pause_remote(True)
                    if healthy:
                        return self.verify(*args)
                    raise ValueError("offline")

                self.health.reset_mock()
                self.health.side_effect = revoke
                self.api("compute/role", self.action(), 403)
                self.assertFalse(self.agents._read("birch")["enabled"])
                self.assertFalse(self.m.registry._read("cedar")["enabled"])
                self.assertIsNone(self.m.switching)
                self.api("compute/role", self.action(), 403)
                self.health.assert_called_once()
                team.pause_remote(False)

    def test_switch_while_stopped_verifies_model_and_preserves_permissions(self):
        marker = self.marker.read_bytes()
        self.api("compute", test_compute.STOP)
        req = self.action()
        status = self.api("compute/role", req)
        self.assertTrue(status["stopped"])
        row = status["devices"][1]
        self.assertEqual(row["switch_role"]["mode"], "ai")
        self.assertTrue(row["switch_role"]["ready"])
        self.assertFalse(row["dedicated"])
        self.assertFalse(status["trial"]["eligible"])
        self.assertEqual(self.health.call_count, 1)
        self.assertEqual(self.app.team.inventory.snapshot()["pcs"][0]["state"], "enabled")
        self.api("compute/role", req, 400)
        self.api("compute", test_compute.RESUME, 400)
        self.api("compute", test_compute.RESET)
        self.api("compute", test_compute.QUEUE, 400)
        self.assertEqual(self.api("compute")["devices"][1]["state"], "disabled")
        self.api("compute", test_compute.STOP)
        status = self.api("compute/role", self.action("compute"))
        self.assertTrue(status["stopped"])
        self.assertTrue(status["devices"][1]["dedicated"])
        self.assertTrue(self.m.registry._read("cedar")["enabled"])
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.assertEqual(self.marker.read_bytes(), marker)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.calls, ["ai", "compute"])
        self.assertIsNone(self.m.trials.thread)
        self.assertIsNone(self.m.pool.active_device())

    def test_read_only_ai_sample_never_unlocks_compute_or_crosses_pause(self):
        self.api("compute/role", self.action())
        self.exchange.reset_mock()
        data = self.api("compute")
        row = data["devices"][1]
        self.assertEqual(row["state"], "disabled")
        self.assertIsNotNone(row["telemetry"])
        self.assertNotIn(self.token, json.dumps(data))
        self.assertFalse(data["trial"]["eligible"])
        self.assertEqual(self.exchange.call_args.args[2]["type"], "ai_telemetry")
        self.api("compute", test_compute.QUEUE, 400)
        self.app.team.pause_remote(True)
        self.assertIsNone(self.api("compute")["devices"][1]["telemetry"])
        self.exchange.assert_called_once()
        self.app.team.pause_remote(False)
        self.assertIsNotNone(self.api("compute")["devices"][1]["telemetry"])
        self.assertEqual(self.exchange.call_count, 2)
        self.grant.unlink()
        self.assertIsNone(self.api("compute")["devices"][1]["telemetry"])
        self.assertEqual(self.exchange.call_count, 2)

    def test_paused_compute_role_does_not_resume_after_round_trip(self):
        self.api("compute", test_compute.PAUSE)
        self.api("compute/role", self.action())
        self.api("compute/role", self.action("compute"))
        self.assertFalse(self.m.registry._read("cedar")["enabled"])

    def test_settings_power_shortcuts_require_current_paired_registration(self):
        def settings():
            row = self.api("agents/inventory")["pcs"][0]
            for private in (self.ai["target"], self.token, self.pc["token"]):
                self.assertNotIn(private, json.dumps(row))
            self.assertNotIn("kind", row)
            return row

        restricted = {"Authorization": "Bearer " + self.app.agent_token}
        self.assertEqual(self.request("/api/agents/inventory", None, restricted)[0], 403)
        pc = settings()
        self.assertEqual((pc["state"], pc["compute_id"]), ("dedicated", "cedar"))
        self.assertEqual(pc["switch_expires"], self.pc["expires"])
        for path in ("team-chat/devices", "prompt-studio/devices"):
            candidate = self.api(path, {})["devices"][0]
            self.assertEqual(candidate["compute_id"], "cedar")
            self.assertEqual(candidate["switch_expires"], self.pc["expires"])
            self.assertEqual(candidate["revision"], pc["revision"])
        self.exchange.assert_not_called()
        self.health.assert_not_called()
        self.api("compute/role", self.action())
        self.exchange.reset_mock()
        self.health.reset_mock()
        pc = settings()
        self.assertEqual((pc["state"], pc["compute_id"]), ("enabled", "cedar"))
        self.assertEqual(pc["switch_expires"], self.pc["expires"])
        self.key.write_bytes(b"rotated")
        self.assertNotIn("switch_expires", settings())
        self.exchange.assert_not_called()
        self.health.assert_not_called()

    def test_offline_recovery_is_private_and_uses_the_earlier_expiry(self):
        status = self.api("compute/role", self.action())
        self.assertEqual(status["devices"][1]["switch_role"]["expires"], self.pc["expires"])
        self.health.side_effect = OSError("offline")
        self.exchange.reset_mock()
        self.health.reset_mock()

        def peer(client=False):
            rows = self.app.team.status(client=client)["agents"]
            return next(row for row in rows if row["id"] == "birch")

        owner = peer()
        self.assertFalse(owner["online"])
        self.assertTrue(owner["enabled"])
        self.assertEqual(owner["compute_id"], "cedar")
        self.assertEqual(owner["switch_expires"], self.pc["expires"])
        self.assertLess(owner["switch_expires"], self.ai["expires"])
        for private in (self.ai["target"], self.token, self.pc["token"]):
            self.assertNotIn(private, json.dumps(owner))
        self.assertNotIn("switch_expires", peer(client=True))
        self.assertNotIn("compute_id", peer(client=True))
        self.exchange.assert_not_called()
        self.health.assert_called_once()
        self.assertEqual(self.calls, ["ai"])

    def test_recovery_metadata_ignores_stale_roster_and_rotated_grant(self):
        self.api("compute/role", self.action())
        self.health.side_effect = OSError("offline")
        row = self.agents.describe()[0]
        stale = dict(row, revision="0" * 64)
        compute_roles.annotate_agents(self.m, [stale])
        self.assertNotIn("switch_expires", stale)
        self.key.write_bytes(b"rotated")
        compute_roles.annotate_agents(self.m, [row])
        self.assertNotIn("compute_id", row)
        self.assertNotIn("switch_expires", row)

    def test_owner_and_exact_confirmation_required(self):
        req = self.action()
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://other.invalid"},
        ):
            self.assertEqual(self.request("/api/compute/role", req, headers)[0], 403)
        cached = self.api("compute/role")
        self.assertEqual(set(cached), {"remote_paused", "devices"})
        self.assertNotIn(self.token, str(cached))
        self.assertEqual(
            self.request(
                "/api/compute/role", None, {"Authorization": "Bearer " + self.app.agent_token}
            )[0],
            403,
        )
        for bad in (
            dict(req, role="start"),
            dict(req, device="../cedar"),
            dict(req, device="local"),
            dict(req, confirmed=1),
            dict(req, confirmed=False),
            dict(req, revision="0" * 64),
            dict(req, command="invalid"),
            dict(req, token=self.token),
            {},
            self.action("compute"),
        ):
            self.api("compute/role", bad, 400)
        self.api("compute/role?x", req, 400)
        self.exchange.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_busy_compute_or_ai_rejected_before_transition(self):
        req = self.action()
        with patch.object(self.m.pool, "active_device", return_value="cedar"):
            self.api("compute/role", req, 400)
        with patch.object(self.app.team, "running", {"id": "test"}):
            self.api("compute/role", req, 400)
        with (
            patch.dict(self.m.workers, cedar=self.m.trials),
            patch.object(self.m.trials, "active_device", return_value="cedar"),
        ):
            self.api("compute/role", req, 400)
        self.exchange.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_lost_confirmation_blocks_both_roles_until_acknowledged(self):
        req = self.action()
        self.exchange.side_effect = OSError
        self.api("compute/role", req, 400)
        self.assertTrue(compute_dedicated.reserved(self.root, self.pc["target"]))
        self.assertFalse(self.m.registry._read("cedar")["enabled"])
        self.assertEqual(
            self.m.snapshot(refresh=False)["devices"][1]["switch_role"]["mode"], "pending"
        )
        self.api("compute/role", req, 400)
        self.exchange.side_effect = self.remote
        self.api("compute/role", self.action())
        self.exchange.side_effect = lambda *a: ({"role": "compute", "nonce": "wrong"}, 0, 0)
        self.api("compute/role", self.action("compute"), 400)
        self.assertTrue(self.state.exists())
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.exchange.side_effect = self.remote
        self.api("compute/role", self.action("compute"))
        self.assertFalse(self.state.exists())

    def test_service_acknowledgment_without_healthy_model_stays_paused(self):
        self.health.side_effect = ValueError("offline")
        with (
            patch.object(self.m.closed, "wait", return_value=True),
            patch.object(compute_roles, "time", wraps=compute_roles.time) as clock,
        ):
            clock.monotonic.side_effect = [0, 0, 46]
            self.api("compute/role", self.action(), 400)
        self.health.assert_called_once()
        self.assertFalse(self.agents._read("birch")["enabled"])
        self.assertFalse(self.m.registry._read("cedar")["enabled"])
        self.health.side_effect = self.verify
        self.api("compute/role", self.action())
        self.assertTrue(self.agents._read("birch")["enabled"])

    def test_key_rotation_or_new_alias_never_inherits_role_permission(self):
        req = self.action()
        self.api("compute/role", req)
        self.assertFalse(compute_dedicated.reserved(self.root, self.pc["target"]))
        self.assertTrue(
            compute_dedicated.reserved(self.root, self.pc["target"].replace("fixture", "other"))
        )
        self.key.write_bytes(b"rotated")
        self.assertTrue(compute_dedicated.reserved(self.root, self.pc["target"]))
        self.assertFalse(self.m.registry._read("cedar")["enabled"])
        row = self.m.snapshot(refresh=False)["devices"][1]
        self.assertNotIn("switch_role", row)
        self.assertIn("role_error", row)

    def test_no_ssh_on_ambiguous_alias_damaged_or_expired_grant(self):
        req = self.action()
        alias = dict(self.ai, id="other")
        (self.agents.root / "other.key").touch(mode=0o600)
        agent_nodes.save(self.agents.root, alias)
        self.api("compute/role", req, 400)
        (self.agents.root / "other.json").unlink()
        grant = json.loads(self.grant.read_text())
        for changes in (
            dict(expires=1),
            dict(agent_key=[]),
            dict(binding="00" * 32),
            dict(token=self.pc["token"]),
        ):
            self.grant.write_text(json.dumps(dict(grant, **changes)))
            self.api("compute/role", req, 400)
            self.assertNotIn("switch_role", self.m.snapshot(refresh=False)["devices"][1])
        os.chmod(self.grant, 0o644)
        self.api("compute/role", req, 400)
        self.exchange.assert_not_called()

    def test_block_second_switch_while_stop_remains_responsive(self):
        req = self.action()
        started, release = threading.Event(), threading.Event()

        def wait(*args):
            started.set()
            self.assertTrue(release.wait(4))
            return self.remote(*args)

        self.exchange.side_effect = wait
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(self.api, "compute/role", req)
            try:
                self.assertTrue(started.wait(2))
                self.api("compute/role", self.action(), 400)
                self.assertTrue(self.api("compute", test_compute.STOP)["stopped"])
                self.api("compute", test_compute.RESUME, 400)
            finally:
                release.set()
            self.assertTrue(future.result(timeout=4)["stopped"])
