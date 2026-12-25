"""Exercise the AI/Compute boundary with synthetic, private registrations and no SSH."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_inventory, agent_nodes

REASON = "Mining only. Disable dedicated Compute mode first."
TARGET = "fixture@192.168.20.7"
OTHER = "fixture@192.168.20.8"


class DedicatedAgentTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = agent_nodes.Registry(SimpleNamespace(home=self.home))
        self.registry.root.mkdir(mode=0o700)
        team = SimpleNamespace(
            registry=self.registry, lock=threading.Lock(), closed=False, running=None
        )
        self.inventory = agent_inventory.Inventory(team)
        self.blocked = set()
        self.reserved = self.enterContext(
            patch.object(agent_nodes.compute_dedicated, "reserved", side_effect=self.is_reserved)
        )
        self.launch = self.enterContext(
            patch.object(agent_nodes.subprocess, "Popen", side_effect=AssertionError("No SSH"))
        )
        self.dispatch = agent_nodes.exchange
        self.exchange = self.enterContext(
            patch.object(agent_nodes, "exchange", side_effect=self.reply)
        )

    def is_reserved(self, home, target):
        self.assertEqual(home, self.home)
        return target in self.blocked

    def register(self, name="miner", target=TARGET, enabled=True):
        item = dict(
            id=name,
            label="Test " + name,
            target=target,
            profile="nine",
            expires=int(time.time()) + 600,
            enabled=enabled,
        )
        (self.registry.root / (name + ".key")).touch(mode=0o600)
        agent_nodes.save(self.registry.root, item)
        return item

    def reply(self, root, item, request, cancel, timeout):
        self.assertNotIn(item["target"], self.blocked)
        if request["type"] == "ask":
            return {"answer": "Synthetic answer."}, 10, 20
        self.assertEqual(request, {"type": "health"})
        return (
            dict(
                version=1,
                profile=item["profile"],
                model=agent_nodes.PROFILES[item["profile"]],
                capabilities=["coding"],
                expires=item["expires"],
            ),
            10,
            20,
        )

    def test_reservation_overrides_cached_health_without_changing_registration(self):
        item = self.register()
        original = self.registry.describe()[0]
        self.assertTrue(original["online"])
        self.blocked.add(TARGET)
        blocked = self.registry.describe()[0]
        self.assertEqual(blocked["reason"], REASON)
        self.assertFalse(blocked["online"])
        self.assertFalse(blocked["enabled"])
        self.assertFalse(blocked["capabilities"])
        self.assertEqual(blocked["revision"], original["revision"])
        self.assertEqual(self.registry.registrations(), [item])
        self.assertFalse(self.registry.cache)
        with self.assertRaisesRegex(ValueError, "Mining only"):
            self.registry.describe(["miner"])
        with self.assertRaisesRegex(ValueError, "Mining only"):
            self.registry.ask("miner", "example", threading.Event())
        self.assertEqual(self.exchange.call_count, 1)
        self.blocked.clear()
        self.assertTrue(self.registry.describe()[0]["online"])
        self.assertEqual(self.exchange.call_count, 2)

    def test_inventory_check_and_enable_refused_for_paused_or_active_registration(self):
        for enabled in (True, False):
            self.blocked.clear()
            item = self.register(enabled=enabled)
            self.blocked.add(TARGET)
            revision = self.inventory.snapshot()["pcs"][0]["revision"]
            for action in ("check", "enable"):
                with self.subTest(enabled=enabled, action=action):
                    with self.assertRaises(ValueError) as exc:
                        self.inventory.update(dict(agent="miner", action=action, revision=revision))
                    self.assertEqual(str(exc.exception), REASON)
                    self.assertEqual(self.registry.registrations(), [item])
            self.inventory.update(dict(agent="miner", action="disable", revision=revision))
            self.assertFalse(self.registry.registrations()[0]["enabled"])
        self.exchange.assert_not_called()
        self.launch.assert_not_called()

    def test_inventory_and_roster_share_reservation_but_keep_the_saved_pause(self):
        self.register()
        original = self.inventory.snapshot()["pcs"][0]
        self.blocked.add(TARGET)
        with patch.object(agent_nodes.compute_dedicated, "reservation_id", return_value="cedar"):
            for enabled in (True, False):
                pc = self.inventory.snapshot()["pcs"][0]
                row = self.registry.describe()[0]
                self.assertEqual(pc["state"], "dedicated")
                self.assertEqual(pc["revision"], row["revision"])
                self.assertFalse(row["enabled"] or row["online"])
                for record in (pc, row):
                    self.assertTrue(record["dedicated"])
                    self.assertIs(record["saved_enabled"], enabled)
                    self.assertEqual(record["compute_id"], "cedar")
                    self.assertNotIn(TARGET, str(record))
                if enabled:
                    self.assertEqual(pc["revision"], original["revision"])
                    self.inventory.update(
                        dict(agent="miner", action="disable", revision=pc["revision"])
                    )
        self.blocked.clear()
        pc = self.inventory.snapshot()["pcs"][0]
        self.assertEqual(pc["state"], "paused")
        self.assertFalse({"compute_id", "dedicated", "saved_enabled"}.intersection(pc))
        self.exchange.assert_not_called()

    def test_missing_role_label_does_not_reenable_worker_or_hide_expiry(self):
        item = self.register()
        self.blocked.add(TARGET)
        with patch.object(agent_nodes.compute_dedicated, "reservation_id", return_value=None):
            for expired, now in ((False, item["expires"] - 1), (True, item["expires"])):
                with patch.object(agent_nodes.time, "time", return_value=now):
                    pc = self.inventory.snapshot()["pcs"][0]
                    row = self.registry.describe()[0]
                self.assertTrue(pc["dedicated"] and row["dedicated"])
                self.assertFalse(pc.get("compute_id") or row.get("compute_id"))
                self.assertFalse(row["enabled"] or row["online"])
                self.assertEqual(pc["state"], "expired" if expired else "dedicated")
                self.assertEqual(row["reason"], "Expired" if expired else REASON)
        self.exchange.assert_not_called()

    def test_inventory_invalidates_cached_health_even_if_role_already_released(self):
        self.register()
        self.assertTrue(self.registry.describe()[0]["online"])
        self.blocked.add(TARGET)
        self.inventory.snapshot()
        self.blocked.clear()
        self.assertFalse(self.registry.cache)
        self.registry.describe()
        self.assertEqual(self.exchange.call_count, 2)

    def test_health_crossing_a_reservation_cannot_repopulate_cache(self):
        self.register()

        def switch_roles(*args):
            reply = self.reply(*args)
            self.blocked.add(TARGET)
            self.inventory.snapshot()
            self.blocked.clear()
            return reply

        self.exchange.side_effect = switch_roles
        self.assertFalse(self.registry.describe()[0]["online"])
        self.assertFalse(self.registry.cache)
        self.assertFalse(self.registry.pending)
        self.exchange.side_effect = self.reply
        self.assertTrue(self.registry.describe()[0]["online"])
        self.assertEqual(self.exchange.call_count, 2)

    def test_reservation_after_probe_blocks_check_and_already_enabled_update(self):
        self.register()
        pc = self.inventory.snapshot()["pcs"][0]
        probe = self.registry.probe

        def switch_after_probe(*args, **kwargs):
            row = probe(*args, **kwargs)
            self.blocked.add(TARGET)
            return row

        with patch.object(self.registry, "probe", side_effect=switch_after_probe):
            for action in ("check", "enable"):
                self.blocked.clear()
                with self.assertRaisesRegex(ValueError, "Mining only"):
                    self.inventory.update(
                        dict(agent="miner", action=action, revision=pc["revision"])
                    )
                self.assertFalse(self.registry.cache)
        self.assertEqual(self.exchange.call_count, 2)

    def test_no_direct_enable_or_ssh_bypass(self):
        item = self.register(enabled=False)
        self.blocked.add(TARGET)
        active = dict(item, enabled=True)
        with self.assertRaisesRegex(ValueError, "Mining only"):
            self.registry.configure("miner", True)
        with self.assertRaisesRegex(ValueError, "Mining only"):
            agent_nodes.save(self.registry.root, active)
        for kind in ("health", "ask"):
            with self.assertRaisesRegex(ValueError, "Mining only"):
                self.dispatch(self.registry.root, active, {"type": kind}, threading.Event(), 1)
        self.registry.configure("miner", False)
        self.assertEqual(self.registry.registrations(), [item])
        self.exchange.assert_not_called()
        self.launch.assert_not_called()
        self.blocked.clear()
        self.registry.configure("miner", True)
        self.assertTrue(self.registry.describe()[0]["online"])

    def test_duplicate_registration_and_unrelated_pc(self):
        self.register("miner")
        self.register("duplicate")
        self.register("other", OTHER)
        self.blocked.add(TARGET)
        rows = self.registry.describe()
        self.assertEqual([row["id"] for row in rows if row["online"]], ["other"])
        self.assertEqual(self.exchange.call_count, 1)
        self.reserved.reset_mock()
        self.assertTrue(self.registry.describe(["other"])[0]["online"])
        self.reserved.assert_called_once_with(self.home, OTHER)
        self.assertEqual(
            self.registry.ask("other", "example", threading.Event())["answer"], "Synthetic answer."
        )
        self.assertEqual(self.exchange.call_count, 2)

    def test_reservation_while_waiting_for_another_pc(self):
        self.register()
        self.assertTrue(self.registry.describe()[0]["online"])
        self.register("slow", OTHER)

        def reserve_during_check(*args):
            self.blocked.add(TARGET)
            return self.reply(*args)

        self.exchange.side_effect = reserve_during_check
        miner, slow = self.registry.describe()
        self.assertFalse(miner["online"])
        self.assertEqual(miner["reason"], REASON)
        self.assertTrue(slow["online"])
        self.assertNotIn("miner", self.registry.cache)

    def test_check_queued_before_reservation_cannot_connect(self):
        self.register()
        self.reserved.side_effect = [False, True]
        self.assertEqual(self.registry.describe()[0]["reason"], REASON)
        self.assertFalse(self.registry.pending)
        self.exchange.assert_not_called()

    def test_reservation_during_paused_pc_check_refuses_enable(self):
        item = self.register(enabled=False)
        revision = self.inventory.snapshot()["pcs"][0]["revision"]

        def reserve_during_check(*args):
            reply = self.reply(*args)
            self.blocked.add(TARGET)
            return reply

        self.exchange.side_effect = reserve_during_check
        with self.assertRaisesRegex(ValueError, "Mining only"):
            self.inventory.update(dict(agent="miner", action="enable", revision=revision))
        self.assertEqual(self.registry.registrations(), [item])
        self.exchange.assert_called_once()

    def test_reservation_during_generation_drops_late_answer(self):
        self.register()

        def reserve_after_answer(*args):
            reply = self.reply(*args)
            if args[2]["type"] == "ask":
                self.blocked.add(TARGET)
            return reply

        self.exchange.side_effect = reserve_after_answer
        with self.assertRaisesRegex(ValueError, "Mining only"):
            self.registry.ask("miner", "example", threading.Event())
        self.assertEqual(self.exchange.call_count, 2)
        self.assertFalse(self.registry.cache)
        self.assertEqual(self.registry.describe()[0]["reason"], REASON)
