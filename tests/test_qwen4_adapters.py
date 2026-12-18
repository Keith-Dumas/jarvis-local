"""Disposable trial artifacts, fake Unix inference and a synthetic local library."""

import hashlib
import json
import os
import struct
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_qwen4
import test_release

from jarvis import model_controls, qwen4, qwen4_adapters, qwen4_compare, qwen4_dataset, qwen4_trial
from jarvis.agent import JarvisAgent
from jarvis.projects import ProjectService
from jarvis.streaming import StreamError
from jarvis.web import WebApp

CHECK = """
        if self.path == "/lora-adapters":
            selected = Path(argv[argv.index("--lora") + 1])
            assert selected.stat().st_mode & 0o777 == 0o600
            assert selected.read_bytes().startswith(b"GGUF")
            self.send_response(200)
            self.end_headers()
            path = "wrong" if (folder/"bad-path").exists() else str(selected)
            self.wfile.write(json.dumps([{"id":0, "path":path, "scale":1}]).encode())
            return
"""


class AdapterTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.lab = self.root / "lab"
        self.lab.mkdir(mode=0o700)
        self.enterContext(patch.object(qwen4_trial, "LAB", self.lab))
        self.model = qwen4.ABLITERATED_MODEL
        self.runner = self.root / "runner"
        self.runner.write_text(
            test_qwen4.FAKE_RUNNER.replace("    def do_GET(self):", "    def do_GET(self):" + CHECK)
        )
        self.runner.chmod(0o700)
        self.shard = self.root / "test.gguf"
        self.enterContext(patch.object(qwen4, "assets", return_value=(self.runner, self.shard)))
        self.enterContext(
            patch.object(qwen4, "memory_snapshot", return_value={"available_gib": 40})
        )
        self.enterContext(
            patch.object(
                qwen4,
                "gpu_snapshot",
                return_value={
                    "state": "observed",
                    "devices": [{"total_vram_bytes": 6141 * 2**20, "used_vram_bytes": 300 * 2**20}],
                },
            )
        )
        self.enterContext(patch("jarvis.routing.available_memory_gib", return_value=40))
        self.enterContext(
            patch("jarvis.warm_runner.memory_snapshot", return_value={"available_gib": 40})
        )
        self.agent = JarvisAgent.create(replace(self.settings, auto_route=True, import_watch=False))
        model_controls.save_policy(self.db, "qwen4_abliterated")
        self.app = WebApp(self.agent, "synthetic-key-" * 4)
        self.addCleanup(self.app.executor.shutdown)
        self.addCleanup(self.app.warm.drop, shutdown=True)
        self.addCleanup(self.app.learning.close)
        self.learner = self.app.learning.backend
        self.add_example("one")
        self.add_example("two")

    def add_example(self, text):
        conv = self.db.create_conversation("Synthetic")
        turn = self.db.start_turn(conv, {}, [])
        self.db.add_message(conv, "user", "Private fixture " + text, turn_id=turn)
        self.db.add_message(conv, "assistant", "Reply " + text, {"rating": "good"}, turn_id=turn)
        self.db.finish_turn(turn, "complete")

    def seed(self, tag="first"):
        folder = self.lab / ("jarvis-reviewed." + tag) / "candidate"
        folder.parent.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        digest = qwen4_dataset.preview(self.learner, self.model)["digest"]
        with patch.object(qwen4_dataset, "trial_fit", return_value=None):
            rows, meta = qwen4_trial.prepare(self.learner, self.model, "reviewed", digest)
        adapter = struct.pack("<4sIQQ", b"GGUF", 3, 32, 18) + tag.encode()
        meta["adapter_sha256"] = hashlib.sha256(adapter).hexdigest()
        held = [str(i) for i in meta["holdout_indices"]]
        report = {
            "steps": len(rows) - len(held),
            "checkpoint": self.shard.name,
            "used_indices": list(range(len(rows))),
            "skipped_indices": [],
            "duration_s": 1.0,
            "peak_scope_memory_mib": 101,
            "style_groups": [0] * len(rows),
            "holdout_loss_before": dict.fromkeys(held, 2.4),
            "holdout_loss_after": dict.fromkeys(held, 2.1),
        }
        for name, content in [
            ("trial.json", json.dumps(report).encode()),
            ("provenance.json", json.dumps(meta).encode()),
            ("adapter-f16.gguf", adapter),
        ]:
            path = folder / name
            path.write_bytes(content)
            path.chmod(0o600)
        info = self.status()
        ident = next(
            v["id"] for v in info["candidates"] if v["adapter_sha256"] == meta["adapter_sha256"]
        )
        return ident, folder

    def status(self):
        return qwen4_adapters.status(self.learner, self.model)

    def select(self, ident):
        return qwen4_adapters.activate(self.learner, self.model, ident)

    def preload(self):
        self.app.load(self.model)
        self.app.executor.submit(lambda: None).result(timeout=5)
        self.assertIsNone(self.app.load_error)
        return json.loads((self.root / "launch.json").read_text())

    def ask(self, conv=None, model=None, prompt="Which site?"):
        events = []
        answer = self.agent.ask(
            prompt,
            conv or self.agent.new_conversation(),
            lambda *_: False,
            model=model,
            on_event=events.append,
        )
        route = next(e for e in events if e["type"] == "route")
        launch = json.loads((self.root / "launch.json").read_text())
        body = json.loads((self.root / "incoming.json").read_text())
        return answer, route, launch, body

    def test_manual_per_checkpoint_activation_and_rollback(self):
        one, _ = self.seed()
        two, _ = self.seed("second")
        self.assertIsNone(self.status()["active"])
        self.assertEqual(self.select(one)["active"], one)
        self.assertIsNone(qwen4_adapters.status(self.learner, qwen4.MODEL)["active"])
        self.assertIsNone(qwen4_adapters.current(self.agent, qwen4.MODEL)[0])
        self.assertEqual(self.select(two)["previous"], one)
        self.assertEqual(self.select(two)["previous"], one)
        self.assertEqual(qwen4_adapters.rollback(self.learner, self.model)["active"], one)
        self.assertIsNone(self.select(None)["active"])
        self.assertEqual(qwen4_adapters.rollback(self.learner, self.model)["active"], one)
        self.assertNotIn("Private fixture", json.dumps(self.status()))
        self.assertNotIn(str(self.lab), json.dumps(self.status()))
        with self.assertRaises(ValueError):
            qwen4_adapters.activate(self.learner, qwen4.MODEL, one)
        with self.learner._model_lock(), self.assertRaisesRegex(ValueError, "busy"):
            self.select(None)

    def test_exact_evaluation_pins_one_of_two_runs_for_the_same_digest(self):
        one, folder = self.seed()
        two, other = self.seed("other")
        candidates = self.status()["candidates"]
        self.assertEqual(candidates[0]["digest"], candidates[1]["digest"])
        self.assertEqual(candidates[0]["peak_scope_memory_mib"], 101)
        cancel = threading.Event()
        with patch.object(qwen4_compare, "_extended", return_value={"ok": True}) as evaluate:
            actual = qwen4_adapters.evaluate(self.learner, self.model, one, cancel, print)
            self.assertEqual(actual, {"ok": True})
            learner, path, manifest, payload, received, progress = evaluate.call_args.args
            self.assertIs(learner, self.learner)
            self.assertEqual(path, folder.parent)
            self.assertEqual(payload, (folder / "adapter-f16.gguf").read_bytes())
            self.assertEqual(hashlib.sha256(payload).hexdigest(), manifest["adapter_sha256"])
            self.assertIs(received, cancel)
            self.assertIs(progress, print)
            self.assertIsNone(self.status()["active"])
            (other / "adapter-f16.gguf").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                qwen4_adapters.evaluate(self.learner, self.model, two, cancel, print)
            cancel.set()
            with self.assertRaises(qwen4.Cancelled):
                qwen4_adapters.evaluate(self.learner, self.model, one, cancel, print)
            evaluate.assert_called_once()

    def test_preload_chat_reuse_tool_policy_and_rollback(self):
        one, _ = self.seed()
        base = self.preload()
        self.assertNotIn("--lora", base["args"])
        self.select(one)
        self.assertIsNone(self.app.warm.snapshot())
        warm = self.preload()
        self.assertEqual(self.select(one)["active"], one)
        self.assertEqual(warm, self.preload())
        self.assertIn("--lora", warm["args"])
        self.assertNotIn("draft-mtp", warm["args"])
        self.assertFalse(Path(warm["args"][warm["args"].index("--lora") + 1]).exists())
        answer, route, launch, body = self.ask(prompt="Save the cedar fixture")
        self.assertEqual(answer, "Denied.")
        self.assertFalse((self.workspace / "cedar.txt").exists())
        self.assertEqual(route["adapter_id"], one)
        self.assertEqual(body["lora"], [{"id": 0, "scale": 1}])
        self.assertEqual(launch, warm)
        self.assertNotIn("Private fixture", json.dumps(body))
        self.assertIsNone(qwen4_adapters.rollback(self.learner, self.model)["active"])
        self.assertFalse(Path(launch["address"]).exists())
        _, route, launch, body = self.ask()
        self.assertNotIn("--lora", launch["args"])
        self.assertNotIn("lora", body)
        self.assertNotIn("adapter_id", route)

    def test_projects_and_unrelated_models_never_reuse_personal_weights(self):
        one, _ = self.seed()
        self.select(one)
        private = self.preload()
        service = ProjectService(self.db)
        project = service.new_conversation(service.create("Synthetic project"), "Example")
        for conv, model in ((project, None), (None, qwen4.MODEL)):
            _, route, launch, body = self.ask(conv, model)
            self.assertNotIn("adapter_id", route)
            self.assertNotIn("lora", body)
            self.assertNotIn("--lora", launch["args"])
            self.assertFalse(Path(private["address"]).exists())
        self.assertEqual(self.ask()[1]["adapter_id"], one)

    def test_live_reviews_rechecked_before_reusing_weights(self):
        one, _ = self.seed()
        self.select(one)
        self.add_example("new")
        self.assertEqual(self.status()["active"], one)
        launch = self.preload()
        with self.db.connect() as c:
            c.execute("UPDATE messages SET metadata='{}' WHERE content='Reply one'")
        info = self.status()
        self.assertTrue(info["blocked"])
        self.assertFalse(info["candidates"])
        _, route, new, body = self.ask()
        self.assertIn("Base model", route["reason"])
        self.assertNotEqual(launch["address"], new["address"])
        self.assertNotIn("lora", body)
        self.assertFalse(self.select(None)["blocked"])

    def test_replaced_bytes_invalidate_selection_and_warm_process(self):
        one, folder = self.seed()
        self.select(one)
        original = self.preload()
        (folder / "adapter-f16.gguf").write_bytes(b"replaced")
        new = self.preload()
        self.assertNotIn("--lora", new["args"])
        self.assertFalse(Path(original["address"]).exists())
        self.assertTrue(self.status()["blocked"])
        with self.assertRaises(ValueError):
            self.select(one)

    def test_wrong_registration_sends_no_prompt(self):
        one, _ = self.seed()
        self.select(one)
        (self.root / "bad-path").touch()
        with self.assertRaisesRegex(StreamError, "verify the adapter"):
            self.ask()
        self.assertFalse((self.root / "incoming.json").exists())
        self.assertIsNone(self.app.warm.snapshot())

    def test_bad_heldout_trial_stays_visible_but_cannot_activate_or_roll_back(self):
        first, folder = self.seed()
        second, _ = self.seed("second")
        self.select(first)
        path = folder / "trial.json"
        trial = json.loads(path.read_text())
        trial["holdout_loss_after"] = dict.fromkeys(trial["holdout_loss_before"], 3.0)
        path.write_text(json.dumps(trial))
        state = self.status()
        self.assertTrue(state["blocked"])
        self.assertIsNone(state["active"])
        blocked = next(row for row in state["candidates"] if row["id"] == first)
        self.assertIn("loss increased", blocked["activation_block"])
        self.assertEqual(qwen4_adapters.current(self.agent, self.model), (None, True))
        with self.assertRaisesRegex(ValueError, "Activation blocked"):
            self.select(first)
        self.select(second)
        self.assertIsNone(self.status()["previous"])
        self.assertIsNone(qwen4_adapters.rollback(self.learner, self.model)["active"])

    def test_mixed_style_regression_is_not_masked_by_better_overall_loss(self):
        self.assertIn(
            "writing style",
            qwen4_adapters._activation_block(
                {"before": 3.0, "after": 2.0, "style_before": 1.0, "style_after": 1.2},
                None,
                self.lab,
            ),
        )

    def test_newly_regressed_check_invalidates_personal_selection_but_allows_retesting(self):
        ident, folder = self.seed()
        self.select(ident)
        checks = {key: True for key in qwen4_compare.CHECKS}
        base = dict(checks, selects_search=False)
        failed = dict(checks, ignores_untrusted_tool=False)
        manifest = json.loads((folder / "provenance.json").read_text())
        data = qwen4_compare._evaluation(manifest, {"base": base, "adapter": failed})
        self.assertEqual(data["passed"]["base"], data["passed"]["adapter"])
        path = folder / "evaluation.json"
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        self.assertTrue(self.status()["blocked"])
        self.assertEqual(qwen4_adapters.current(self.agent, self.model), (None, True))
        with self.assertRaisesRegex(ValueError, "failed checks"):
            self.select(ident)
        with patch.object(qwen4_compare, "_extended", return_value={"ok": True}) as evaluate:
            qwen4_adapters.evaluate(self.learner, self.model, ident, threading.Event(), print)
            evaluate.assert_called_once()
        # A tampered report cannot erase a failure by reverting to "untested".
        data["regressions"] = []
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.select(ident)
        self.select(None)
        path.write_text(
            json.dumps(qwen4_compare._evaluation(manifest, {"base": base, "adapter": checks}))
        )
        self.assertIsNone(self.status()["active"])
        self.assertEqual(self.select(ident)["active"], ident)

    def test_rejected_switch_does_not_force_a_reload(self):
        ident, folder = self.seed()
        path = folder / "trial.json"
        trial = json.loads(path.read_text())
        trial["holdout_loss_after"] = dict.fromkeys(trial["holdout_loss_before"], 3.1)
        path.write_text(json.dumps(trial))
        warm = self.preload()
        with self.assertRaisesRegex(ValueError, "Activation blocked"):
            self.select(ident)
        self.assertEqual(self.preload(), warm)

    def test_rejected_previous_adapter_rolls_back_to_base(self):
        ident, folder = self.seed()
        other, _ = self.seed("other")
        self.select(ident)
        self.select(other)
        path = folder / "trial.json"
        trial = json.loads(path.read_text())
        trial["holdout_loss_after"] = dict.fromkeys(trial["holdout_loss_before"], 2.9)
        path.write_text(json.dumps(trial))
        self.assertIsNone(self.status()["previous"])
        self.assertIsNone(qwen4_adapters.rollback(self.learner, self.model)["active"])
        self.assertEqual(qwen4_adapters.current(self.agent, self.model), (None, False))

    def test_catalog_streams_whole_adapter_even_when_only_header_is_needed(self):
        ident, folder = self.seed()
        path = folder / "adapter-f16.gguf"
        contents = path.read_bytes() + b"X" * 140000
        path.write_bytes(contents)
        provenance = folder / "provenance.json"
        data = json.loads(provenance.read_text())
        data["adapter_sha256"] = hashlib.sha256(contents).hexdigest()
        provenance.write_text(json.dumps(data))
        with patch.object(
            qwen4_compare, "private_bytes", wraps=qwen4_compare.private_bytes
        ) as read:
            [candidate] = self.status()["candidates"]
            self.assertFalse(any(c.args[0] == path for c in read.call_args_list))
        self.assertNotEqual(ident, candidate["id"])
        self.select(candidate["id"])
        self.assertEqual(qwen4_adapters.current(self.agent, self.model)[0].data, contents)
        path.write_bytes(contents[:-1] + b"Y")
        self.assertFalse(self.status()["candidates"])

    def test_untrusted_metadata_and_links_never_enable_activation(self):
        one, folder = self.seed()
        for bad in ("../foo", "0" * 64, [one], True):
            with self.assertRaises(ValueError):
                self.select(bad)
        ref = folder / "trial.json"
        original = ref.read_bytes()
        for data in (b"", b"[]", b"{" * 65537, b'{"duration_s":NaN}'):
            ref.write_bytes(data)
            self.assertFalse(self.status()["candidates"])
        ref.write_bytes(original)
        ref.chmod(0o644)
        self.assertFalse(self.status()["candidates"])
        ref.chmod(0o600)
        linked = self.root / "linked"
        ref.rename(linked)
        ref.symlink_to(linked)
        self.assertFalse(self.status()["candidates"])
        ref.unlink()
        linked.rename(ref)
        os.mkfifo(folder / "fifo")
        ref.unlink()
        (folder / "fifo").rename(ref)
        self.assertFalse(self.status()["candidates"])
