"""Local coordinator, private browser API and alert semantics. All sensors are fixtures."""

import json
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_cloud_team

from jarvis import defense_evidence, defense_link, defense_peers, defense_posture, protection

HOST = dict(
    apparmor_enabled=True,
    ufw_active=True,
    reboot_required=False,
    apt_lists_age_days=7,
    failed_units=0,
    root_used_pct=89,
)
LINK = dict(
    default_route=True,
    link_type="wifi",
    wifi_security="sae",
    link_changed=False,
    rx_bps=100,
    tx_bps=100,
    errors=0,
    drops=24,
    interval_s=60,
)
PC = dict(
    id="synthetic", label="PRIVATE_NAME", revision="b" * 64, state="enabled", expires_at="synthetic"
)
CSV = "Name,MAC Address,IP\nPRIVATE_DEVICE,02:11:22:33:44:55,192.0.2.8\n"
BASE = "/api/defense/"


def event(t, outcome="accepted", source="session-tag"):
    return dict(time=t, source=source, outcome=outcome)


class Sensors:
    def fake_sensors(self):
        self.enterContext(
            patch.object(subprocess, "Popen", side_effect=AssertionError("No shell or SSH"))
        )
        self.host = self.enterContext(patch.object(defense_posture, "collect", return_value=HOST))
        self.link = self.enterContext(patch.object(defense_link.Link, "sample", return_value=LINK))
        self.ssh = self.enterContext(patch.object(defense_evidence, "collect", return_value=[]))
        self.peer = self.enterContext(patch.object(defense_peers, "check", return_value=HOST))
        self.roster = self.enterContext(patch.object(defense_peers, "snapshot", return_value=[PC]))
        # A module-local clock keeps the server, locks and events on real time.
        self.clock = SimpleNamespace(
            monotonic=Mock(return_value=100.0), time=Mock(return_value=1000)
        )
        self.enterContext(patch.object(protection, "time", self.clock))

    def advance(self, seconds=60):
        self.clock.monotonic.return_value += seconds
        self.clock.time.return_value += seconds


class LocalMonitor(Sensors, unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fake_sensors()
        self.app = SimpleNamespace(
            agent=SimpleNamespace(settings=SimpleNamespace(home=home)), team=object()
        )
        self.guard = protection.Protection(self.app)
        self.addCleanup(self.guard.stop)
        self.file = home / "security" / "protection.json"

    def watch(self, enabled=True):
        # Most tests drive one sample per tick explicitly.
        with patch.object(self.guard, "start"):
            self.guard.manual("watch", {"enabled": enabled})

    def tick(self, rows):
        self.advance()
        self.ssh.return_value = rows
        return self.guard.status()

    def test_unknown_is_not_good_or_bad_and_thresholds_are_inclusive(self):
        self.assertEqual(protection.concerns(dict.fromkeys(HOST)), [])
        self.assertEqual(protection.evaluate(protection.summarize([]), LINK, HOST, None), [])
        host = dict(
            apparmor_enabled=False,
            ufw_active=False,
            reboot_required=True,
            apt_lists_age_days=8,
            failed_units=1,
            root_used_pct=90,
        )
        link = dict(LINK, wifi_security="open-or-wep", link_changed=True, errors=1, drops=25)
        rows = [event(i, "failed") for i in range(5)] + [event(6)]
        self.assertCountEqual(
            protection.evaluate(protection.summarize(rows), link, host, None),
            [
                "ufw_off",
                "apparmor_off",
                "restart",
                "old_cache",
                "disk",
                "units",
                "weak_wifi",
                "link_change",
                "link_errors",
                "link_drops",
                "ssh_burst",
                "ssh_follow",
            ],
        )

    def test_followed_requires_order_and_nonempty_same_origin(self):
        rows = [
            event(1),
            event(2, "failed"),
            event(3, source="second"),
            event(4, "failed", None),
            event(5, source=None),
        ]
        summary = protection.summarize(rows)
        self.assertEqual((summary["accepted"], summary["failed"], summary["followed"]), (3, 2, 0))
        self.assertEqual(protection.evaluate(summary, LINK, HOST, None), ["ssh_join"])
        again = protection.summarize([*rows, event(6)])
        self.assertEqual(again["followed"], 1)
        self.assertTrue(again["groups"][0]["followed"])

    def test_no_watch_collects_only_on_demand_and_concurrent_reads_share_work(self):
        self.guard.start()
        self.assertIsNone(self.guard.thread)
        self.guard.sample(background=True)
        self.host.assert_not_called()
        self.host.return_value = dict(HOST, ufw_active=False)
        with ThreadPoolExecutor(6) as pool:
            rows = list(pool.map(lambda _: self.guard.status(), range(12)))
        self.assertTrue(all(row["active"] == ["ufw_off"] and row["seq"] == 0 for row in rows))
        self.advance(7)
        self.guard.status()
        for call in (self.host, self.link, self.ssh):
            self.assertEqual(call.call_count, 1)
        self.advance(1)
        self.guard.status()
        self.assertEqual(self.host.call_count, 2)
        self.assertFalse(self.file.exists())
        self.peer.assert_not_called()
        self.roster.assert_not_called()

    def test_watch_persists_only_transition_codes_blind_spells_and_recurrences(self):
        self.watch()
        self.assertEqual(self.tick(None)["seq"], 0)
        self.assertEqual(self.tick([])["seq"], 0)
        self.assertEqual(self.tick(None)["seq"], 1)
        self.assertEqual(self.tick(None)["seq"], 1)
        self.assertEqual(self.tick([])["active"], [])
        self.assertEqual(self.tick(None)["seq"], 2)
        rows = [event(10)]
        self.assertEqual(self.tick(rows)["seq"], 3)
        self.assertEqual(self.tick(rows)["seq"], 3)
        report = self.tick([*rows, event(11)])
        self.assertEqual(report["seq"], 4)
        self.assertEqual(
            [e["code"] for e in report["events"]], ["ssh_join"] * 2 + ["ssh_blind"] * 2
        )
        self.assertTrue(all(set(e) == {"id", "code", "time"} for e in report["events"]))
        saved = self.file.read_text()
        for private in (
            "session-tag",
            "rx_bps",
            "failed_units",
            "PRIVATE_NAME",
            self.guard.key.hex(),
        ):
            self.assertNotIn(private, saved)
        self.assertEqual(self.guard.manual("seen", dict(through=3))["unread"], 1)
        self.assertEqual(self.guard.manual("seen", dict(through=1))["unread"], 1)
        restored = protection.Protection(self.app)
        self.addCleanup(restored.stop)
        self.assertTrue(restored.store.data["watch"])
        self.assertEqual(restored.store.data["seen"], 3)
        self.assertIsNone(restored.last)
        self.assertNotEqual(restored.key, self.guard.key)

    def test_rolling_expiration_of_failed_row_does_not_reannounce_old_login(self):
        self.watch()
        login = event(10)
        report = self.tick([event(1, "failed"), login])
        self.assertEqual([e["code"] for e in report["events"]], ["ssh_follow"])
        self.assertEqual(self.tick([login])["seq"], 1)
        self.assertEqual(self.tick([login, event(15)])["seq"], 2)

    def test_observation_gap_does_not_reannounce_old_logins(self):
        self.watch()
        old = [event(1, "failed"), event(2)]
        self.assertEqual(self.tick(old)["seq"], 1)
        self.assertEqual(self.tick(None)["active"], ["ssh_blind"])
        self.assertEqual(self.tick(old)["seq"], 2)
        self.tick(None)
        report = self.tick([*old, event(3, source="second")])
        self.assertEqual(report["seq"], 4)
        self.assertEqual(report["events"][0]["code"], "ssh_join")
        self.assertNotIn("session-tag", self.file.read_text())

    def test_restart_reports_newer_sign_in_even_if_prior_alert_was_still_active(self):
        with patch.object(protection.store, "time", self.clock):
            self.watch()
            self.assertEqual(self.tick([event(999)])["seq"], 1)
            self.advance()
            same = protection.Protection(self.app)
            self.addCleanup(same.stop)
            self.assertEqual(same.status()["seq"], 1)
            self.ssh.return_value = [event(999), event(1100)]
            restarted = protection.Protection(self.app)
            self.addCleanup(restarted.stop)
            result = restarted.status()
            self.assertEqual(result["seq"], 2)
            self.assertEqual(result["events"][0]["code"], "ssh_join")
            self.assertNotIn("session-tag", self.file.read_text())

    def test_unrelated_login_stays_visible_during_follow_up_alert(self):
        self.watch()
        report = self.tick([event(8, "failed"), event(10), event(15, source="other")])
        self.assertCountEqual(report["active"], ["ssh_follow", "ssh_join"])
        self.assertCountEqual([e["code"] for e in report["events"]], report["active"])

    def test_rapid_reenable_uses_fresh_observation_without_a_minute_wait(self):
        entered, resume, fresh = threading.Event(), threading.Event(), threading.Event()

        def host():
            if not entered.is_set():
                entered.set()
                if not resume.wait(3):
                    raise AssertionError("Monitor blocked")
                return dict(HOST, root_used_pct=99)
            fresh.set()
            return HOST

        self.host.side_effect = host
        self.guard.manual("watch", dict(enabled=True))
        try:
            self.assertTrue(entered.wait(2))
            self.guard.manual("watch", dict(enabled=False))
            self.guard.manual("watch", dict(enabled=True))
        finally:
            resume.set()
        self.assertTrue(fresh.wait(2))
        result = self.guard.status()
        self.assertEqual(result["seq"], 0)
        self.assertEqual(result["host"], HOST)
        self.assertEqual(self.host.call_count, 2)

    def test_monitor_faults_persist_once_per_outage_and_recover(self):
        self.watch()
        self.host.return_value = dict(HOST, root_used_pct=95)
        prior = self.tick([])
        self.assertEqual(prior["active"], ["disk"])
        self.ssh.side_effect = OSError("PRIVATE_DIAGNOSTIC")
        for _ in range(3):
            stale = self.tick([])
            self.assertTrue(stale["fault"])
            self.assertEqual(stale["last"], prior["last"])
            self.assertEqual(stale["active"], ["sample_error"])
            self.assertEqual(stale["seq"], 2)
        self.ssh.side_effect = None
        self.assertEqual(self.tick([])["seq"], 2)
        self.assertFalse(self.guard.summary()["fault"])
        self.ssh.side_effect = ValueError("ANOTHER_PRIVATE_DIAGNOSTIC")
        report = self.tick([])
        self.assertEqual([e["code"] for e in report["events"]], ["sample_error"] * 2 + ["disk"])
        self.assertNotIn("PRIVATE", self.file.read_text() + json.dumps(report))
        self.assertTrue(all(set(e) == {"id", "time", "code"} for e in report["events"]))

    def test_missing_readings_are_distinct_from_ready_and_no_events(self):
        self.watch()
        self.host.return_value = dict.fromkeys(HOST)
        self.link.return_value = dict.fromkeys(LINK)
        self.assertFalse(self.tick([])["fault"])
        self.assertEqual(self.guard.summary()["unavailable"], ["host", "network"])
        report = self.tick(None)
        self.assertTrue(report["fault"])
        self.assertEqual(report["unavailable"], ["host", "network", "ssh"])
        self.assertEqual(report["events"][0]["code"], "sample_error")
        with self.assertRaises(ValueError):
            self.guard.tool_read("security_alerts")
        self.link.return_value = dict(LINK, default_route=False)
        self.host.return_value = dict(HOST, ufw_active=None)
        report = self.tick(None)
        self.assertFalse(report["fault"])
        self.assertEqual(report["unavailable"], ["ssh"])
        self.assertEqual(self.guard.tool_read("security_alerts")["unavailable"], ["ssh"])
        self.assertEqual(self.guard.advice("alerts")["unavailable"], ["ssh"])
        self.assertEqual(self.tick([])["unavailable"], [])

    def test_overdue_checks_alert_without_polling_sensors_and_resume_skips_cache(self):
        self.watch()
        self.tick([])
        self.advance(89)
        self.assertFalse(self.guard.summary()["fault"])
        self.advance(2)
        self.assertTrue(self.guard.summary()["fault"])
        self.host.assert_called_once()
        self.assertFalse(self.guard.status()["fault"])
        # CLOCK_MONOTONIC can stand still while a laptop is suspended.
        self.clock.time.return_value += 900
        self.assertTrue(self.guard.summary()["fault"])
        self.assertFalse(self.guard.status()["fault"])
        self.assertEqual(self.host.call_count, 3)

    def test_sleep_cannot_extend_router_consent_or_pc_and_rejection_signals(self):
        self.watch()
        self.guard.peer(PC["id"], PC["revision"])
        ticket = self.guard.prepare(CSV)["ticket"]
        for _ in range(5):
            self.guard.rejected()
        self.assertIn("jarvis_denied", self.guard.status()["active"])
        self.clock.time.return_value += 1000
        self.assertNotIn("jarvis_denied", self.guard.status()["active"])
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [])
        with self.assertRaises(ValueError):
            self.guard.manual("save", dict(ticket=ticket, confirmed=True))
        self.assertEqual(self.guard.inventory()["devices"], [])

    def test_failed_refresh_cannot_invalidate_newer_pc_check(self):
        self.guard.peer(PC["id"], PC["revision"])
        updated = dict(HOST, ufw_active=False)

        def newer(*args):
            self.peer.side_effect = None
            self.peer.return_value = updated
            self.guard.peer(PC["id"], PC["revision"])
            raise ValueError("first request failed")

        self.peer.side_effect = newer
        with self.assertRaises(ValueError):
            self.guard.peer(PC["id"], PC["revision"])
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [updated])

    def test_slow_monitor_poll_preserves_start_to_start_cadence(self):
        self.watch()
        waits = []

        def wait(condition, timeout=None):
            if timeout is None:
                return condition()
            waits.append(timeout)
            self.guard.closed = True

        def work(background):
            self.assertTrue(background)
            self.advance(6)

        with (
            patch.object(self.guard.condition, "wait_for", side_effect=wait),
            patch.object(self.guard, "sample", side_effect=work),
        ):
            self.guard._run()
        self.assertEqual(waits, [54])

    def test_64_entries_max_even_across_recurring_faults(self):
        self.watch()
        for _ in range(65):
            self.link.side_effect = ValueError("PRIVATE_ERROR")
            self.tick([])
            self.link.side_effect = None
            self.tick([])
        entries = json.loads(self.file.read_text())["events"]
        self.assertEqual(len(entries), 64)
        self.assertTrue(all(row["code"] == "sample_error" for row in entries))
        self.assertEqual(self.guard.summary()["unread"], 64)
        self.assertNotIn("PRIVATE_ERROR", self.file.read_text())

    def test_storage_faults_are_unknown_to_ai_even_with_cached_inventory(self):
        self.guard.status()
        self.guard.store.error = True
        with self.assertRaises(ValueError):
            self.guard.advice("devices")
        self.assertIsNone(self.guard.advice("network")["operator_router_checks"])
        self.assertIsNone(self.guard.advice("alerts")["unrecognized_entries"])

    def test_failed_pc_recheck_invalidates_only_matching_measurement(self):
        self.guard.peer(PC["id"], PC["revision"])
        self.peer.side_effect = ValueError("Unavailable")
        with self.assertRaises(ValueError):
            self.guard.peer(PC["id"], "z" * 64)
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [HOST])
        with self.assertRaises(ValueError):
            self.guard.peer(PC["id"], PC["revision"])
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [])

    def test_monitor_toggles_discard_a_previous_run_even_after_reenable(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                self.watch()
                self.advance()

                def switch():
                    self.watch(False)
                    self.watch(True)
                    if fail:
                        raise ValueError("Old failure")
                    return dict(HOST, root_used_pct=95)

                self.host.side_effect = switch
                self.guard.sample(background=True)
                self.assertFalse(self.guard.summary()["fault"])
                self.assertEqual(self.guard.store.data["seq"], 0)
                self.assertIsNone(self.guard.last)
                self.assertIsNone(self.guard.at)

    def test_disabling_during_collection_discards_the_in_flight_observation(self):
        started, release, completed = threading.Event(), threading.Event(), threading.Event()
        original = self.guard.sample

        def local():
            started.set()
            if not release.wait(3):
                raise AssertionError("The monitoring toggle blocked on a sensor")
            return dict(HOST, ufw_active=False)

        def finish(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            finally:
                completed.set()

        self.host.side_effect = local
        with patch.object(self.guard, "sample", side_effect=finish):
            self.guard.manual("watch", dict(enabled=True))
            try:
                self.assertTrue(started.wait(2))
                worker = self.guard.thread
                self.guard.start()
                self.assertIs(self.guard.thread, worker)
                self.guard.manual("watch", dict(enabled=False))
            finally:
                release.set()
            self.assertTrue(completed.wait(2))
            self.guard.stop()
        self.assertFalse(worker.is_alive())
        self.assertIsNone(self.guard.last)
        self.assertEqual(self.guard.store.data["seq"], 0)
        self.peer.assert_not_called()

    def test_privacy_of_model_advice_and_expiry_of_explicit_pc_checks(self):
        preview = self.guard.prepare(CSV)
        self.guard.manual("save", dict(confirmed=True, ticket=preview["ticket"]))
        self.ssh.return_value = [event(2)]
        self.guard.peer(PC["id"], PC["revision"])
        devices = self.guard.advice("devices")
        self.assertEqual(devices["unrecognized"], 1)
        self.assertEqual(devices["recent_PC_checks"], [HOST])
        evidence = json.dumps([devices, self.guard.advice("network"), self.guard.advice("host")])
        for token in (
            "session-tag",
            PC["label"],
            PC["revision"],
            "PRIVATE_DEVICE",
            "44:55",
            preview["ticket"],
            self.guard.store.data["secret"],
        ):
            self.assertNotIn(token, evidence)
        self.roster.return_value = [dict(PC, revision="e" * 64)]
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [])
        self.roster.return_value = [PC]
        self.advance(300)
        self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [])
        self.peer.assert_called_once()

    def test_advice_excludes_held_or_expired_pcs(self):
        self.guard.peer(PC["id"], PC["revision"])
        for state in ("remote_paused", "paused", "dedicated", "expired"):
            with self.subTest(state=state):
                self.roster.return_value = [dict(PC, state=state)]
                self.assertEqual(self.guard.advice("devices")["recent_PC_checks"], [])

    def test_failed_refresh_does_not_leak_paths_or_lose_prior_reading(self):
        previous = self.guard.status()
        self.advance()
        self.host.side_effect = ValueError("PRIVATE_FAILURE_PATH")
        failed = self.guard.status()
        self.assertTrue(failed["fault"])
        self.assertEqual(failed["last"], previous["last"])
        self.assertEqual(failed["host"], previous["host"])
        self.assertNotIn("PRIVATE_FAILURE_PATH", json.dumps(failed))
        self.host.side_effect = None
        self.advance()
        self.assertFalse(self.guard.status()["fault"])

    def test_multiple_events_in_same_second_and_mixed_origins(self):
        self.watch()
        attempt = event(1, "failed")
        login = event(2)
        self.tick([attempt, login])
        mixed = [attempt, login, event(2), event(2, source="other")]
        report = self.tick(mixed)
        self.assertCountEqual(
            [e["code"] for e in report["events"]], ["ssh_follow"] * 2 + ["ssh_join"]
        )
        self.assertEqual(self.tick(mixed)["seq"], 3)

    def test_private_storage_changed_elsewhere_suspends_watch_without_overwrite(self):
        self.watch()
        other = protection.Protection(self.app)
        self.addCleanup(other.stop)
        other.manual("checklist", dict(item="admin", checked=True))
        saved = self.file.read_bytes()
        report = self.tick([event(1)])
        self.assertTrue(report["storage_error"])
        self.assertFalse(report["watch"])
        self.assertEqual(self.file.read_bytes(), saved)
        with self.assertRaises(ValueError):
            self.guard.prepare(CSV)
        self.guard.start()
        self.assertIsNone(self.guard.thread)


class ProtectionAPI(Sensors, test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.fake_sensors()
        self.guard = self.app.protection
        self.file = self.root / "security" / "protection.json"
        self.serve()

    def tearDown(self):
        for call in (self.worker, self.phone, self.post, self.describe):
            call.assert_not_called()
        super().tearDown()

    def api(self, op, data=None, status=200):
        code, raw, _ = self.request(BASE + op, data)
        self.assertEqual(code, status, raw[:160])
        for private in (
            b"02:11:22:33:44:55",
            b"192.0.2.8",
            self.guard.store.data["secret"].encode(),
        ):
            self.assertNotIn(private, raw)
        return json.loads(raw)

    def preview(self):
        return self.api("preview", dict(csv=CSV))

    def save(self, ticket, status=200):
        return self.api("save", dict(ticket=ticket, confirmed=True), status)

    def test_all_endpoints_are_browser_only_exact_paths_before_dispatch(self):
        for op, body in (
            ("protection", None),
            ("devices", None),
            ("alerts", None),
            ("watch", dict(enabled=True)),
            ("seen", dict(through=0)),
            ("preview", dict(csv=CSV)),
            ("save", dict(ticket="invalid", confirmed=True)),
            ("checklist", dict(item="wifi", checked=True)),
            ("recognize", dict(key="abc", known=True, revision=1)),
            ("peer", dict(name=PC["id"], revision=PC["revision"])),
        ):
            for headers in (
                {"Authorization": ""},
                {"Authorization": "Bearer " + self.app.agent_token},
                {"Origin": "https://example.invalid"},
            ):
                self.assertEqual(self.request(BASE + op, body, headers)[0], 403, op)
            self.api(op + "?query=1", body, 403)
            self.api(op, {} if body is None else None, 400)
            if body is not None:
                self.api(op, {**body, "unexpected": "value"}, 400)
                self.api(op, {}, 400)
        for call in (self.host, self.link, self.ssh, self.peer, self.roster, self.submit):
            call.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_local_access_rejections_are_bounded_and_do_not_store_headers(self):
        def reject():
            self.assertEqual(
                self.request(
                    BASE + "alerts", None, {"Authorization": "Bearer synthetic-private-key"}
                )[0],
                403,
            )

        reject()
        self.assertFalse(self.guard.rejections)
        with patch.object(self.guard, "start"):
            self.api("watch", {"enabled": True})
        for _ in range(4):
            reject()
        self.assertEqual(self.api("protection")["active"], [])
        for _ in range(6):
            reject()
        self.advance()
        self.assertEqual(len(self.guard.rejections), 5)
        self.assertEqual(self.api("protection")["active"], ["jarvis_denied"])
        self.assertEqual(self.api("alerts")["unread"], 1)
        self.assertNotIn("synthetic-private-key", self.file.read_text())
        self.advance(840)
        self.assertEqual(self.api("protection")["active"], [])
        self.api("watch", {"enabled": False})
        self.assertFalse(self.guard.rejections)

    def test_strict_types_limits_and_router_checklist(self):
        for op, body in (
            ("watch", dict(enabled=1)),
            ("seen", dict(through=True)),
            ("seen", dict(through=-1)),
            ("seen", dict(through=1)),
            ("checklist", dict(item="wifi", checked=1)),
            ("checklist", dict(item=[], checked=True)),
            ("checklist", dict(item="other", checked=False)),
            ("preview", dict(csv=None)),
            ("preview", dict(csv="x" * 300000)),
            ("peer", dict(name="x" * 1100, revision=PC["revision"])),
        ):
            self.api(op, body, 400)
        self.peer.assert_not_called()
        self.assertFalse(self.file.exists())
        self.api("checklist", dict(item="wifi", checked=True))
        self.assertIn("wifi", self.api("protection")["checklist"])
        self.api("checklist", dict(item="wifi", checked=False))
        self.assertFalse(self.api("protection")["checklist"])

    def test_polling_metadata_does_not_sample_any_host_or_prompt_a_model(self):
        self.assertFalse(self.api("alerts")["watch"])
        self.roster.assert_not_called()
        self.assertEqual(self.api("devices")["peers"], [PC])
        self.roster.assert_called_once_with(self.team)
        for call in (self.host, self.ssh, self.link, self.peer, self.submit):
            call.assert_not_called()
        self.assertFalse(self.api("protection")["watch"])
        self.assertEqual(self.api("protection")["host"], HOST)
        for call in (self.host, self.ssh, self.link):
            call.assert_called_once()
        self.peer.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_preview_expires_is_one_use_and_requires_exact_confirmation(self):
        ticket = self.preview()["ticket"]
        self.assertFalse(self.file.exists())
        self.assertFalse(self.api("devices")["devices"])
        self.advance(180)
        self.save(ticket, 400)
        ticket = self.preview()["ticket"]
        self.api("save", dict(ticket=ticket, confirmed=1), 400)
        self.save(ticket, 400)
        ticket = self.preview()["ticket"]
        self.preview()
        self.save(ticket, 400)
        self.assertFalse(self.file.exists())
        ticket = self.preview()["ticket"]
        self.save(ticket)
        self.save(ticket, 400)
        self.assertNotIn(ticket, self.file.read_text())
        self.assertEqual(self.api("alerts")["unread"], 1)
        self.assertEqual(self.api("seen", dict(through=1))["unread"], 0)

    def test_stale_preview_and_recognition_cannot_revert_newer_device_choice(self):
        data = self.save(self.preview()["ticket"])
        row = data["devices"][0]
        self.assertFalse(row["known"])
        self.assertEqual(row["suffix"], "44:55")
        preview = self.preview()
        choose = dict(key=row["key"], revision=data["revision"], known=True)
        updated = self.api("recognize", choose)
        self.assertTrue(updated["devices"][0]["known"])
        self.api("recognize", dict(choose, known=False), 400)
        self.save(preview["ticket"], 400)
        self.assertTrue(self.api("devices")["devices"][0]["known"])
        self.assertEqual(self.api("protection")["unknown"], 0)
        self.peer.assert_not_called()

    def test_pc_check_only_when_requested_coalesces_alerts_and_keeps_prompt_private(self):
        self.save(self.preview()["ticket"])
        self.peer.return_value = dict(HOST, root_used_pct=92)
        args = dict(name=PC["id"], revision=PC["revision"])
        self.assertEqual(self.api("peer", args)["posture"], self.peer.return_value)
        self.peer.assert_called_once_with(self.team, PC["id"], PC["revision"])
        self.api("peer", args)
        report = self.api("protection")
        self.assertEqual([e["code"] for e in report["events"]], ["peer_attention", "new_devices"])
        self.assertNotIn(PC["revision"], self.file.read_text())
        self.assertNotIn(PC["label"], self.file.read_text())
        self.assertNotIn("PRIVATE_DEVICE", json.dumps(report))
        self.submit.assert_not_called()
        self.assertEqual(self.api("emergency", dict(scenario="devices"))["status"], "running")
        _, _, prompt, mode, peers, tools, _, guest_prompts = self.submit.call_args.args
        self.assertIsNone(guest_prompts)
        self.assertEqual((mode, peers, tools), ("solo", [], False))
        self.assertIn("recent_PC_checks", prompt)
        for secret in (PC["revision"], PC["label"], "PRIVATE_DEVICE", "44:55", "192.0.2.8"):
            self.assertNotIn(secret, prompt)
        self.assertEqual(self.peer.call_count, 2)

    def test_enabled_and_disabled_watch_survives_a_fresh_coordinator(self):
        with patch.object(self.guard, "start") as start:
            self.assertTrue(self.api("watch", dict(enabled=True))["watch"])
            start.assert_called_once()
            self.assertTrue(protection.Protection(self.app).store.data["watch"])
            self.assertFalse(self.api("watch", dict(enabled=False))["watch"])
        self.assertFalse(protection.Protection(self.app).store.data["watch"])
        self.peer.assert_not_called()

    def test_failed_initial_sensor_returns_no_invented_values_or_private_error(self):
        self.host.side_effect = OSError("PRIVATE_HOST_PATH")
        report = self.api("protection")
        self.assertTrue(report["fault"])
        self.assertIsNone(report["last"])
        self.assertIsNone(report["ssh"])
        self.assertFalse(report["host"])
        self.assertNotIn("PRIVATE_HOST_PATH", json.dumps(report))
        self.api("emergency", dict(scenario="pc"), 400)
        self.submit.assert_not_called()
        self.host.assert_called_once()
        self.host.side_effect = None
        self.advance()
        self.assertFalse(self.api("protection")["fault"])

    def test_simultaneous_save_attempts_can_consume_one_ticket_only_once(self):
        ticket = self.preview()["ticket"]

        def confirm(_):
            return self.request(BASE + "save", dict(ticket=ticket, confirmed=True))[0]

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(confirm, range(2)))
        self.assertCountEqual(results, [200, 400])
        self.assertEqual(self.api("devices")["revision"], 1)
        self.assertEqual(self.api("alerts")["seq"], 1)
        self.peer.assert_not_called()
