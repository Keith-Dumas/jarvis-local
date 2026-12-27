"""Disposable permissions, in-memory telemetry and mock pool streams only."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_compute as fixture

from jarvis import compute, compute_dual, compute_metrics, compute_nodes
from jarvis import compute_pool as pool
from jarvis import compute_pool_stream as transport

CPU_KEY = "ab" * 32
POOL_KEY = "cd" * 32
GPU_KEY = "ef" * 32
ADDRESS = "0x" + "1a" * 20
REVIEW = dict(device="cedar", coin="POL", address=ADDRESS, minutes=15, threads=4)
CARD = dict(
    name="NVIDIA GeForce GTX 1060 6GB",
    vram_total_mib=6144,
    vram_used_mib=5200,
    vram_free_mib=640,
    gpu_c=47,
    gpu_pct=19,
    watts=35.0,
    compute_cap="6.1",
)
SAMPLE = dict(fixture.SAMPLE, gpus=[CARD])
TRIAL = "22" * 16
DONE = dict(
    trial=TRIAL, state="completed", accepted=7, rejected=1, reason="", hashes_per_second=4000.0
)
GPU = dict(
    state="completed", accepted=3, rejected=2, reason="", hashes_per_second=3.2e7, temp_c=62.0
)
RESULT = dict(DONE, gpu=GPU)


class DualTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = compute_nodes.Registry(SimpleNamespace(home=self.home))
        self.root = self.registry.root
        self.device = dict(id="cedar", state="online", busy=False, kind="pc", telemetry=SAMPLE)
        self.enroll()
        self.p = pool.Pool(self.registry)
        self.addCleanup(self.p.close)
        self.telemetry = self.enterContext(
            patch.object(compute_nodes, "exchange", return_value=({"telemetry": SAMPLE}, 0, 0))
        )
        self.terms = self.enterContext(patch.object(pool, "terms", return_value=True))
        self.stream = self.enterContext(patch.object(pool, "stream", return_value=RESULT))
        self.enterContext(
            patch.object(transport.subprocess, "Popen", side_effect=AssertionError("No SSH"))
        )
        self.enterContext(
            patch.object(pool.compute_market, "fetch", side_effect=AssertionError("No web"))
        )

    def enroll(self, name="cedar", gpu=True):
        profiles = ["compression", "randomx"]
        if gpu:
            profiles.append("gpu-copy")
        fixture.add_worker(self.root, id=name, profiles=profiles, token=CPU_KEY)
        item, stamp, base = compute_nodes._load(self.root, name)
        bound = dict(binding=pool.binding(item, stamp, base), expires=item["expires"])
        self.grant = dict(bound, token=GPU_KEY, pool=hashlib.sha256(POOL_KEY.encode()).hexdigest())
        for folder, doc in (
            ("pool", dict(bound, token=POOL_KEY)),
            ("dedicated", dict(bound, max_threads=12)),
            ("dual", self.grant),
        ):
            path = self.root / folder / (name + ".json")
            path.parent.mkdir(mode=0o700, exist_ok=True)
            path.touch(mode=0o600)
            path.write_text(json.dumps(doc))
        self.dual = self.root / "dual" / (name + ".json")

    def review(self, **changes):
        return self.p.review(set(), **{**REVIEW, "gpu": True, **changes})

    def run_plan(self, ticket):
        self.p.start(set(), ticket=ticket["ticket"], confirmed=True)
        self.p.thread.join(3)
        self.assertFalse(self.p.thread.is_alive())
        return self.p.snapshot()

    def test_route_accepts_only_explicit_true_in_review(self):
        handler = Mock(path="/api/compute/pool")
        monitor = handler.server.app.compute
        valid = dict(REVIEW, action="review", gpu=True)
        for body in (
            *(dict(valid, gpu=v) for v in (False, 1, None, "true", [])),
            dict(valid, gpu_token=GPU_KEY),
            dict(action="start", confirmed=True, ticket="abc", gpu=True),
            dict(action="stop", gpu=True),
        ):
            handler._body.return_value = body
            with self.assertRaises(ValueError):
                compute.route(handler, "POST", handler.path)
        monitor.pool_control.assert_not_called()
        handler._body.return_value = valid
        self.assertTrue(compute.route(handler, "POST", handler.path))
        monitor.pool_control.assert_called_once_with(**valid)

    def test_only_explicit_pol_short_trial(self):
        for change in (
            {"gpu": False},
            {"gpu": None},
            {"gpu": 1},
            {"minutes": 60},
            {"minutes": 360},
            {"coin": "SOL", "address": "3" * 43 + "2"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.review(**change)
        self.telemetry.assert_not_called()
        self.stream.assert_not_called()
        self.assertIsNone(self.p.pending)

    def test_eligibility_is_private_and_per_device(self):
        self.enroll("other", gpu=False)
        rows = self.p.snapshot([self.device, dict(self.device, id="other")])["eligible"]
        self.assertTrue(rows[0]["gpu"] and rows[0]["gpu_ready"] and rows[0]["dedicated"])
        self.assertNotIn("gpu", rows[1])
        self.assertEqual(set(rows[1]), {"id", "label", "expires"})
        with self.assertRaises(ValueError):
            self.review(device="other")
        for secret in (CPU_KEY, POOL_KEY, GPU_KEY, self.grant["binding"], "192.168"):
            self.assertNotIn(secret, json.dumps(rows))
        self.telemetry.assert_not_called()

    def test_bad_grants_preserve_cpu_eligibility(self):
        for change in (
            {"token": CPU_KEY},
            {"token": POOL_KEY},
            {"token": "A" * 64},
            {"token": "z" * 64},
            {"token": ""},
            {"token": "aa" * 31},
            {"expires": self.grant["expires"] - 1},
            {"expires": True},
            {"binding": "wrong"},
            {"pool": "different"},
            {"extra": True},
        ):
            self.dual.write_text(json.dumps(dict(self.grant, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.review()
            self.assertNotIn("gpu", self.p.snapshot([self.device])["eligible"][0])
        self.dual.write_text(json.dumps(self.grant).replace("{", '{"token":"ignored",', 1))
        with self.assertRaises(ValueError):
            self.review()
        self.dual.write_text(json.dumps(self.grant))
        for mode in (0o644, 0o400, 0o700):
            self.dual.chmod(mode)
            with self.assertRaises(ValueError):
                self.review()
        self.dual.unlink()
        self.dual.symlink_to(self.root / "pool/cedar.json")
        with self.assertRaises(ValueError):
            self.review()
        self.p.review(set(), **REVIEW)
        self.stream.assert_not_called()

    def test_review_binds_files_and_single_use(self):
        for path in (self.dual, self.root / "dedicated/cedar.json", self.root / "pool/cedar.json"):
            ticket = self.review()
            contents = path.read_bytes()
            path.unlink()
            path.touch(mode=0o600)
            path.write_bytes(contents)
            with self.assertRaises(ValueError):
                self.p.start(set(), ticket=ticket["ticket"], confirmed=True)
            self.assertIsNone(self.p.pending)
        self.stream.assert_not_called()
        (self.root / "dedicated/cedar.json").unlink()
        with self.assertRaises(ValueError):
            self.review(threads=2)

    def test_cached_gpu_never_replaces_fresh_preflight(self):
        self.assertTrue(self.p.snapshot([self.device])["eligible"][0]["gpu_ready"])
        for change in (
            dict(name=None),
            dict(name="NVIDIA GTX 1070"),
            dict(name="GTX 1060"),
            dict(vram_total_mib=6143),
            dict(compute_cap="8.9"),
            dict(compute_cap=None),
            dict(gpu_c=48),
            dict(gpu_c=None),
            dict(gpu_c=0),
            dict(gpu_pct=20),
            dict(gpu_pct=None),
            dict(vram_free_mib=639),
            dict(vram_free_mib=None),
        ):
            sample = dict(SAMPLE, gpus=[dict(CARD, **change)])
            self.telemetry.return_value = ({"telemetry": sample}, 0, 0)
            option = self.p.snapshot([dict(self.device, telemetry=sample)])["eligible"][0]
            with self.subTest(change=change):
                self.assertFalse(option["gpu_ready"])
                self.assertTrue(option["gpu_detail"])
                self.assertEqual(self.run_plan(self.review())["state"], "failed")
        for cards in ([], [CARD, CARD]):
            self.telemetry.return_value = ({"telemetry": dict(SAMPLE, gpus=cards)}, 0, 0)
            self.assertEqual(self.run_plan(self.review())["state"], "failed")
        self.terms.assert_not_called()
        self.stream.assert_not_called()

    def test_display_adapter_does_not_affect_cuda_readiness(self):
        intel = dict(vendor="Intel", kind="integrated", gpu_pct=None, idle_pct=100)
        self.assertTrue(compute_dual.readiness(dict(SAMPLE, gpus=[intel, CARD]))[0])
        for cards in ([intel], [CARD, CARD, intel], [dict(CARD, vendor="AMD")]):
            self.assertFalse(compute_dual.readiness(dict(SAMPLE, gpus=cards))[0])

    def test_cpu_and_gpu_packet_completion_and_next_cpu_only_review(self):
        ticket = self.review()
        self.assertEqual(set(ticket), {"ticket", "expires"})
        self.assertNotIn("gpu_token", self.p.pending["packet"])
        status = self.run_plan(ticket)
        self.assertEqual(status["state"], "completed")
        self.assertEqual(status["gpu_state"], "completed")
        self.assertEqual(status["gpu_accepted"], 3)
        self.assertEqual(status["gpu_rejected"], 2)
        self.assertEqual(status["gpu_hashes_per_second"], GPU["hashes_per_second"])
        self.assertEqual(status["gpu_temp_c"], GPU["temp_c"])
        self.assertEqual(status["accepted"], 7)
        packet = self.stream.call_args.args[2]
        self.assertEqual(
            packet,
            dict(
                action="start",
                coin="POL",
                minutes=15,
                threads=4,
                address=ADDRESS,
                token=POOL_KEY,
                gpu_token=GPU_KEY,
            ),
        )
        restored = pool.previous(self.root)
        self.assertEqual(restored["gpu_accepted"], 3)
        self.assertEqual(restored["gpu_state"], "completed")
        saved = (self.root / "pool-completed.json").read_text()
        for secret in (ADDRESS, POOL_KEY, GPU_KEY, CPU_KEY, ticket["ticket"], TRIAL):
            self.assertNotIn(secret, json.dumps([status, restored, saved]))
        self.stream.return_value = DONE
        cpu = self.run_plan(self.p.review(set(), **REVIEW))
        self.assertNotIn("gpu", cpu)
        self.assertNotIn("gpu_token", self.stream.call_args.args[2])
        self.assertNotIn("gpu", pool.previous(self.root))

    def test_gpu_failure_does_not_force_cpu_failure(self):
        def stream(root, item, packet, allowed, progress):
            self.assertTrue(allowed())
            failed = dict(GPU, state="failed", reason="login", hashes_per_second=None)
            progress(dict(DONE, state="running", gpu=failed))
            self.assertEqual(self.p.snapshot()["state"], "running")
            self.assertEqual(self.p.snapshot()["gpu_state"], "failed")
            self.assertTrue(allowed())
            return dict(DONE, gpu=failed)

        self.stream.side_effect = stream
        status = self.run_plan(self.review())
        self.assertEqual(status["state"], "completed")
        self.assertIn("login", status["gpu_detail"])
        self.assertEqual(pool.previous(self.root)["gpu_state"], "failed")
        path = self.root / "pool-completed.json"
        doc = json.loads(path.read_text())[0]
        for invalid in (
            dict(gpu_detail=ADDRESS),
            dict(gpu_state="running"),
            dict(gpu_accepted=True),
            dict(gpu_token=GPU_KEY),
        ):
            path.write_text(json.dumps([{**doc, **invalid}]))
            self.assertEqual(pool.previous(self.root)["state"], "idle")

    def test_dual_revocation_interrupts_heartbeat(self):
        def stream(root, item, packet, allowed, progress):
            self.assertTrue(allowed())
            self.dual.unlink()
            self.assertFalse(allowed())
            return dict(
                DONE, state="stopped", reason="stop", gpu=dict(GPU, state="stopped", reason="stop")
            )

        self.stream.side_effect = stream
        self.assertEqual(self.run_plan(self.review())["state"], "stopped")
        self.stream.assert_called_once()
        self.assertFalse((self.root / "pool-completed.json").exists())

    def test_decline_unsafe_gpu_and_mixed_wire_frames(self):
        def decode(row, gpu=True, check=False):
            return transport.decode(json.dumps(row).encode(), TRIAL, check, gpu=gpu)

        self.assertEqual(decode(RESULT), RESULT)
        self.assertEqual(decode(DONE, False), DONE)
        for payload, enabled in ((DONE, True), (RESULT, False)):
            with self.assertRaises(ValueError):
                decode(payload, enabled)
        with self.assertRaises(ValueError):
            decode(RESULT, check=True)
        for fields in (
            dict(state="unknown"),
            dict(state="running"),
            dict(state="failed"),
            dict(reason="login"),
            dict(reason="user text"),
            dict(accepted=True),
            dict(rejected=-1),
            dict(wallet=ADDRESS),
            dict(temp_c=True),
            dict(temp_c=float("nan")),
            dict(hashes_per_second=float("inf")),
            dict(hashes_per_second=-2),
            dict(hashes_per_second=True),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                decode(dict(DONE, gpu=dict(GPU, **fields)))
        self.assertTrue(compute_dual.readiness(compute_metrics.normalize(SAMPLE))[0])
