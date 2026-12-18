"""Exercise concurrent roster reads with disposable registrations and fake SSH only."""

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes as nodes


class StatusTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.registry = nodes.Registry(SimpleNamespace(home=Path(temp)))
        self.root = self.registry.root
        self.root.mkdir(mode=0o700)
        self.now = int(time.time())
        self.exchange = self.enterContext(patch.object(nodes, "exchange", side_effect=self.health))
        self.enterContext(
            patch.object(nodes.subprocess, "Popen", side_effect=AssertionError("No SSH"))
        )

    def add(self, name="peer"):
        item = dict(
            id=name,
            label=name,
            target="fixture@192.168.0.1",
            enabled=True,
            profile="nine",
            expires=self.now + 100,
        )
        (self.root / f"{name}.key").touch(mode=0o600)
        nodes.save(self.root, item)
        return item

    def health(self, root, item, request, cancel, timeout):
        self.assertEqual(request, {"type": "health"})
        return (
            dict(
                version=1,
                profile=item["profile"],
                model=nodes.PROFILES[item["profile"]],
                capabilities=["review"],
                expires=item["expires"],
            ),
            0,
            0,
        )

    def test_six_simultaneous_readers_share_four_parallel_checks(self):
        for name in ("zeta", "beta", "alpha", "delta"):
            self.add(name)
        # Every caller must have scheduled its entire roster before any check can
        # complete. Every peer must have started before any check can return.
        release = threading.Event()
        lock = threading.Lock()
        all_readers = threading.Event()
        all_workers = threading.Event()
        readers = 0
        probes = 0
        wait = nodes.wait

        def awaiting(results):
            nonlocal readers
            with lock:
                readers += 1
                if readers == 6:
                    all_readers.set()
            return wait(results)

        def delayed(*args):
            nonlocal probes
            with lock:
                probes += 1
                if probes == 4:
                    all_workers.set()
            self.assertTrue(release.wait(5))
            return self.health(*args)

        self.exchange.side_effect = delayed
        with patch.object(nodes, "wait", awaiting), ThreadPoolExecutor(max_workers=6) as callers:
            jobs = [callers.submit(self.registry.describe) for _ in range(6)]
            try:
                self.assertTrue(all_readers.wait(2))
                self.assertTrue(all_workers.wait(2))
                self.assertEqual(probes, 4)
            finally:
                release.set()
            results = [job.result(timeout=3) for job in jobs]
        self.assertEqual(self.exchange.call_count, 4)
        self.assertFalse(self.registry.pending)
        for rows in results:
            self.assertEqual([row["id"] for row in rows], ["alpha", "beta", "delta", "zeta"])
            self.assertTrue(all(row["online"] for row in rows))
        results[0][0]["busy"] = True
        results[0][0]["capabilities"].clear()
        with patch.object(
            nodes.ThreadPoolExecutor,
            "submit",
            side_effect=AssertionError("warm cache spawned a thread"),
        ):
            new = self.registry.describe()
        self.assertEqual(new, results[1])
        self.assertEqual(new[0]["capabilities"], ["review"])
        self.assertFalse(new[0]["busy"])

    def test_offline_backoff_is_bounded_and_resets_on_success(self):
        self.add()
        with patch.object(nodes, "time") as clock:
            clock.time.return_value = self.now
            tick = 0
            clock.monotonic.return_value = tick
            seen = self.registry.describe()[0]["last_success"]
            self.exchange.side_effect = OSError("disconnected")
            tick += 8
            for delay in (8, 16, 32, 60, 60):
                clock.monotonic.return_value = tick
                row = self.registry.describe()[0]
                self.assertFalse(row["online"])
                self.assertEqual(row["last_success"], seen)
                self.assertEqual(row["retry_seconds"], delay)
                attempts = self.exchange.call_count
                tick += delay
                clock.monotonic.return_value = tick - 0.1
                self.registry.describe()
                self.assertEqual(self.exchange.call_count, attempts)
            self.exchange.side_effect = self.health
            clock.monotonic.return_value = tick
            recovered = self.registry.describe()[0]
            self.assertTrue(recovered["online"])
            self.assertNotIn("retry_seconds", recovered)
            self.exchange.side_effect = OSError("disconnected")
            clock.monotonic.return_value = tick + 8
            self.assertEqual(self.registry.describe()[0]["retry_seconds"], 8)
            self.registry.configure("peer", False)
            self.assertNotIn("last_success", self.registry.describe()[0])

    def test_expiry_and_ttl_use_independent_clocks(self):
        item = self.add()
        with patch.object(nodes, "time") as clock:
            clock.time.return_value = self.now
            clock.monotonic.return_value = 100
            self.assertTrue(self.registry.describe()[0]["online"])
            clock.monotonic.return_value = 107.9
            self.assertTrue(self.registry.describe()[0]["online"])
            self.assertEqual(self.exchange.call_count, 1)
            clock.monotonic.return_value = 108
            self.assertTrue(self.registry.describe()[0]["online"])
            self.assertEqual(self.exchange.call_count, 2)
            clock.time.return_value = item["expires"]
            self.assertEqual(self.registry.describe()[0]["reason"], "Expired")
            self.assertEqual(self.exchange.call_count, 2)

    def test_cached_worker_disabled_while_slower_peer_replies(self):
        self.add("first")
        self.registry.describe()
        self.add("second")

        def change(*args):
            self.registry.configure("first", False)
            return self.health(*args)

        self.exchange.side_effect = change
        first, second = self.registry.describe()
        self.assertFalse(first["online"])
        self.assertFalse(first["enabled"])
        self.assertTrue(second["online"])
        self.assertEqual(self.exchange.call_count, 2)

    def test_delayed_health_cannot_authorize_a_task_after_changes(self):
        key = self.root / "peer.key"

        def pause_and_resume():
            self.registry.configure("peer", False)
            self.registry.configure("peer", True)

        def rotate_key():
            key.unlink()
            key.touch(mode=0o600)

        for change in (pause_and_resume, rotate_key, lambda: key.chmod(0o644), key.unlink):
            with self.subTest(change=change.__name__):
                key.unlink(missing_ok=True)
                self.add()

                def revoke(*args):
                    change()
                    return self.health(*args)

                self.exchange.reset_mock()
                self.exchange.side_effect = revoke
                with self.assertRaises(ValueError):
                    self.registry.ask("peer", "Private sample", threading.Event())
                self.assertEqual(self.exchange.call_count, 1)
                self.assertEqual(self.exchange.call_args.args[2], {"type": "health"})
                self.assertFalse(self.registry.pending)

    def test_key_replacement_and_reenrollment_bypass_hot_cache(self):
        original = self.add()
        self.assertTrue(self.registry.probe(original)["online"])
        key = self.root / "peer.key"
        key.unlink()
        key.touch(mode=0o600)
        self.exchange.side_effect = OSError("offline")
        self.assertFalse(self.registry.describe()[0]["online"])
        self.assertEqual(self.exchange.call_count, 2)
        changed = dict(original, target="user@192.168.0.2")
        nodes.save(self.root, changed)
        self.exchange.side_effect = self.health
        self.assertFalse(self.registry.probe(original, fresh=True)["online"])
        self.assertEqual(self.exchange.call_count, 2)
        self.assertTrue(self.registry.describe()[0]["online"])
        self.assertEqual(self.exchange.call_args.args[1], changed)

    def test_bound_is_per_registry_during_reconfiguration(self):
        items = [self.add(f"peer{i}") for i in range(nodes.MAX_WORKERS)]
        started = threading.Event()
        release = threading.Event()

        def delayed(*args):
            if self.exchange.call_count == nodes.MAX_WORKERS:
                started.set()
            self.assertTrue(release.wait(5))
            return self.health(*args)

        self.exchange.side_effect = delayed
        with ThreadPoolExecutor(max_workers=1) as callers:
            job = callers.submit(self.registry.describe)
            try:
                self.assertTrue(started.wait(2))
                new = dict(items[0], label="New worker")
                nodes.save(self.root, new)
                self.assertFalse(self.registry.probe(new)["online"])
                self.assertEqual(self.exchange.call_count, nodes.MAX_WORKERS)
            finally:
                release.set()
            self.assertFalse(job.result(timeout=2)[0]["online"])
        self.exchange.side_effect = self.health
        self.assertTrue(self.registry.probe(new)["online"])

    def test_malformed_numeric_capabilities_fail_closed(self):
        self.add()
        for extra in ({"version": True}, {"version": 1.0}, {"expires": float(self.now + 100)}):

            def malformed(*args):
                row, tx, rx = self.health(*args)
                return dict(row, **extra), tx, rx

            self.exchange.side_effect = malformed
            self.assertFalse(
                self.registry.probe(self.registry.registrations()[0], fresh=True)["online"]
            )
