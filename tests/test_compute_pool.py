"""Disposable browser + host checks. Never use the live provider, PC or a real wallet."""

import json
import threading
import time
import unittest
from unittest.mock import patch

import test_compute as fixture
import test_qwen_warm

from jarvis import compute_nodes as nodes
from jarvis import compute_pool as pool

POL = "0x" + "1a" * 20
SOL = "3" * 43 + "2"
REVIEW = dict(action="review", device="cedar", threads=4, minutes=15, coin="POL", address=POL)
END = dict(state="completed", reason="", accepted=1, rejected=0, hashes_per_second=3456.0)
PATH = "compute/pool"


def approval(ticket):
    return dict(action="start", ticket=ticket["ticket"], confirmed=True)


class NetworkTests(unittest.TestCase):
    def test_address_and_network(self):
        for coin, address in (("SOL", SOL), ("POL", POL)):
            pool.validate_address(coin, address)
            for bad in (
                None,
                address[:-4],
                address + "x",
                " " + address,
                False,
                {},
                SOL if coin == "POL" else POL,
            ):
                with self.assertRaises(ValueError):
                    pool.validate_address(coin, bad)
        for coin, value in (
            ("POL", "0x" + "0" * 36 + "dead"),
            ("SOL", "1" * 32),
            ("SOL", "2" * 32),
            ("SOL", "0" * 44),
            ("POL", "0x" + "f" * 40),
            ("ETH", POL),
        ):
            with self.assertRaises(ValueError):
                pool.validate_address(coin, value)

    def test_mixed_case(self):
        try:
            __import__("Cryptodome.Hash.keccak")
        except ImportError:
            self.skipTest("compute-payout optional extension")
        pool.validate_address("POL", "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed")
        with self.assertRaises(ValueError):
            pool.validate_address("POL", "0x5AAeb6053F3E94C9b9A09f33669435E7Ef1BeAed")

    def test_changed_or_unavailable_payout(self):
        for coin, (code, name, minimum) in pool.COINS.items():
            data = dict(
                symbol=code,
                network=code,
                payment_enabled=True,
                payment_threshold=float(minimum) if coin == "SOL" else 3,
            )
            native = dict(
                network=code, name=name, payment_threshold=minimum, is_default=True, enabled=True
            )
            data["chains"] = [native]
            with patch.object(
                pool.compute_market, "fetch", return_value=dict(success=True, data=data)
            ) as fetch:
                self.assertTrue(pool.terms(coin))
                fetch.assert_called_once_with(("api.unmineable.com", "/v4/coin/" + coin))
                for field in (
                    dict(enabled=False),
                    dict(network="BSC"),
                    dict(payment_threshold="9"),
                    dict(maintenance_message="Paused"),
                ):
                    data["chains"] = [dict(native, **field)]
                    self.assertFalse(pool.terms(coin))


class PoolWebTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.m = self.app.compute
        self.p = self.m.pool
        self.hub = self.m.home
        self.enterContext(
            patch.object(pool.compute_metrics, "snapshot", return_value=fixture.SAMPLE)
        )
        self.telemetry = self.enterContext(
            patch.object(nodes, "exchange", return_value=({"telemetry": fixture.SAMPLE}, 0, 0))
        )
        self.terms = self.enterContext(patch.object(pool, "terms", return_value=True))
        self.stream = self.enterContext(patch.object(pool, "stream", return_value=END))
        fixture.add_worker(self.hub, expires=int(time.time()) + 30000)
        item, stamp, base = nodes._load(self.hub, "cedar")
        self.permit = self.hub / "pool" / "cedar.json"
        self.permit.parent.mkdir(mode=0o700)
        self.permit.touch(mode=0o600)
        self.permit.write_text(
            json.dumps(
                dict(
                    expires=item["expires"],
                    token="9f" * 32,
                    binding=pool.binding(item, stamp, base),
                )
            )
        )

    def settle(self):
        self.p.thread.join(2)
        self.assertFalse(self.p.thread.is_alive())
        return self.p.snapshot()

    def test_dedicated_computer_role_scope_recheck_and_history(self):
        role = self.hub / "dedicated" / "cedar.json"
        role.parent.mkdir(mode=0o700)
        role.touch(mode=0o600)
        item, stamp, base = nodes._load(self.hub, "cedar")
        role.write_text(
            json.dumps(
                dict(
                    binding=pool.binding(item, stamp, base), expires=item["expires"], max_threads=12
                )
            )
        )
        policy = pool.compute_dedicated
        self.assertTrue(policy.reserved(self.hub.parent, item["target"]))
        self.assertFalse(policy.reserved(self.hub.parent, "other@192.168.0.15"))
        self.assertFalse(policy.allowed(self.hub, "cedar", 12, "compression"))
        status = self.api("compute")
        for group in ("trial", "pool"):
            self.assertEqual(status[group]["eligible"][0]["recommended_threads"], 12)
        args = dict(REVIEW, threads=12)
        ticket = approval(self.api(PATH, args))
        role.chmod(0o644)
        self.api(PATH, ticket, 400)
        self.api(PATH, args, 400)
        self.stream.assert_not_called()
        role.chmod(0o600)
        ticket = approval(self.api(PATH, args))
        self.api(PATH, ticket)
        self.assertEqual(self.settle()["state"], "completed")
        self.assertEqual(self.stream.call_args.args[2]["threads"], 12)
        self.assertEqual(pool.previous(self.hub)["threads"], 12)
        self.m.registry.enable("cedar", False)
        self.assertTrue(policy.reserved(self.hub.parent, item["target"]))
        self.m.registry.enable("cedar", True)
        self.assertTrue(policy.allowed(self.hub, "cedar", 12))
        path = self.hub / "devices/cedar/device.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), token="ba" * 32)))
        self.assertFalse(policy.reserved(self.hub.parent, item["target"]))
        self.assertFalse(policy.allowed(self.hub, "cedar", 12))

    def test_scope_and_strict_parameters(self):
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://example.invalid"},
        ):
            self.assertEqual(self.request("/api/" + PATH, REVIEW, headers)[0], 403)
        for change in (
            dict(threads=2.0),
            dict(minutes=20),
            dict(device="local"),
            dict(address=SOL),
            dict(coin="XMR"),
            dict(key="secret"),
            dict(coin=None),
            dict(action="launch"),
            dict(address="x" * 400),
        ):
            self.api(PATH, dict(REVIEW, **change), 400)
        self.api(PATH + "?query=1", REVIEW, 400)
        self.api(PATH, None, 400)
        self.stream.assert_not_called()
        self.terms.assert_not_called()

    def test_invalid_or_removed_permission(self):
        for fn in (lambda: self.permit.chmod(0o644), self.permit.unlink):
            fn()
            self.assertEqual(self.api("compute")["pool"]["eligible"], [])
            self.api(PATH, REVIEW, 400)
        self.stream.assert_not_called()

    def test_replacement_expiry_and_replay(self):
        first = approval(self.api(PATH, REVIEW))
        second = approval(self.api(PATH, REVIEW))
        self.api(PATH, first, 400)
        self.api(PATH, dict(second, confirmed=1), 400)
        self.api(PATH, dict(second, address=SOL), 400)
        self.p.pending["deadline"] = 0
        self.api(PATH, second, 400)
        self.assertIsNone(self.p.pending)
        self.telemetry.assert_not_called()
        self.terms.assert_not_called()
        self.stream.assert_not_called()
        third = approval(self.api(PATH, REVIEW))
        self.api(PATH, third)
        self.api(PATH, third, 400)
        self.assertEqual(self.settle()["state"], "completed")
        self.stream.assert_called_once()

    def test_status_private_and_exact_review(self):
        for args in (REVIEW, dict(REVIEW, coin="SOL", address=SOL, threads=6, minutes=360)):
            ticket = self.api(PATH, args)
            self.assertEqual(set(ticket), {"ticket", "expires"})
            self.assertEqual(len(ticket["ticket"]), 64)
            self.assertEqual(self.api("compute")["pool"]["eligible"][0]["id"], "cedar")
            start = self.api(PATH, approval(ticket))
            self.assertEqual(start["coin"], args["coin"])
            status = self.settle()
            self.assertEqual(status["state"], "completed")
            self.assertEqual(status["accepted"], 1)
            self.assertIsNone(self.p.pending)
            self.terms.assert_called_with(args["coin"])
            packet = self.stream.call_args.args[2]
            for key in ("coin", "address", "threads", "minutes"):
                self.assertEqual(packet[key], args[key])
            self.assertEqual(packet["token"], "9f" * 32)
            output = json.dumps([ticket, start, self.api("compute")])
            for secret in (args["address"], "9f" * 32, "ab" * 32):
                self.assertNotIn(secret, output)
                for path in self.hub.rglob("*"):
                    if path.is_file() and path.name not in ("device.json", "cedar.json"):
                        self.assertNotIn(secret.encode(), path.read_bytes())

    def test_completed_measurements_restored_without_credentials_or_restart(self):
        view = dict(
            REVIEW, state="completed", tag="hidden", accepted=5, rejected=0, hashes_per_second=2200
        )
        pool.remember_completion(self.hub, view)
        path = self.hub / "pool-completed.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("hidden", path.read_text())
        self.assertNotIn(POL, path.read_text())
        restored = pool.Pool(self.m.registry)
        self.assertIsNone(restored.active_device())
        self.assertEqual(restored.snapshot()["accepted"], 5)
        self.assertEqual(restored.snapshot()["tag"], "")
        pool.remember_completion(self.hub, dict(view, state="interrupted", accepted=1))
        self.assertEqual(pool.previous(self.hub)["accepted"], 5)
        path.write_text(json.dumps([dict(view, at=int(time.time()))]))
        self.assertEqual(pool.previous(self.hub)["state"], "idle")
        self.stream.assert_not_called()

    def test_pending_and_active_global_controls(self):
        for command, undo in ((fixture.PAUSE, fixture.RESUME), (fixture.STOP, fixture.RESET)):
            ticket = approval(self.api(PATH, REVIEW))
            self.api("compute", command)
            self.assertIsNone(self.p.pending)
            self.api(PATH, REVIEW, 400)
            self.api("compute", undo)
            self.api(PATH, ticket, 400)
        self.stream.assert_not_called()

    def test_new_permit_invalidates_review(self):
        ticket = approval(self.api(PATH, REVIEW))
        self.permit.write_bytes(self.permit.read_bytes())
        self.api(PATH, ticket, 400)
        self.stream.assert_not_called()

    def test_stop_interrupts_stream_and_blocks_offline_job(self):
        for command, undo in (
            ({"action": "stop"}, None),
            (fixture.PAUSE, fixture.RESUME),
            (fixture.STOP, fixture.RESET),
        ):
            entered = threading.Event()

            def wait(root, item, packet, allowed, progress):
                progress(dict(END, state="running"))
                entered.set()
                stop = time.monotonic() + 3
                while allowed() and time.monotonic() < stop:
                    time.sleep(0.01)
                return dict(END, state="stopped", reason="stop")

            self.stream.side_effect = wait
            self.api(PATH, approval(self.api(PATH, REVIEW)))
            self.assertTrue(entered.wait(1))
            status = self.api("compute")
            self.assertTrue(status["devices"][1]["busy"])
            self.assertEqual(status["pool"]["eligible"], [])
            self.assertEqual(status["pool"]["state"], "running")
            self.api(PATH, REVIEW, 400)
            self.api("compute", fixture.QUEUE, 400)
            self.api("compute" if undo else PATH, command)
            self.assertEqual(self.settle()["state"], "stopped")
            if undo:
                self.api("compute", undo)

    def test_offline_job_wins_between_review_and_start(self):
        ticket = approval(self.api(PATH, REVIEW))
        self.m.workers["cedar"] = self.m.trials
        with patch.object(self.m.trials, "active_device", return_value="cedar"):
            self.api(PATH, ticket, 400)
            self.api(PATH, REVIEW, 400)
        self.stream.assert_not_called()

    def test_uncertain_ack_no_retry(self):
        self.stream.side_effect = ConnectionError("sensitive data")
        self.api(PATH, approval(self.api(PATH, REVIEW)))
        status = self.settle()
        self.assertEqual(status["state"], "unconfirmed")
        self.assertNotIn("sensitive data", json.dumps(status))
        self.api(PATH, REVIEW, 400)
        with patch.object(pool, "now", return_value=pool.now() + 36):
            self.assertEqual(self.p.snapshot()["state"], "interrupted")
        self.stream.assert_called_once()

    def test_cold_preflight_failure(self):
        for change in (
            dict(cpu_c=60),
            dict(cpu_pct=25),
            dict(threads=4),
            dict(ram_available_mib=1000),
        ):
            self.telemetry.return_value = ({"telemetry": dict(fixture.SAMPLE, **change)}, 0, 0)
            self.api(PATH, approval(self.api(PATH, REVIEW)))
            self.assertEqual(self.settle()["state"], "failed")
        self.terms.assert_not_called()
        self.telemetry.return_value = ({"telemetry": fixture.SAMPLE}, 0, 0)
        self.terms.return_value = False
        self.api(PATH, approval(self.api(PATH, REVIEW)))
        self.assertEqual(self.settle()["state"], "failed")
        self.stream.assert_not_called()
