"""Offline checks of the Qwen worker guard using synthetic scalar losses."""

import io
import json
import math
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from jarvis import qwen4_worker as worker


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock(training=True)
        self.model.train.side_effect = lambda state=True: setattr(self.model, "training", state)
        self.model.eval.side_effect = lambda: self.model.train(False)
        self.torch = Mock()
        self.torch.no_grad.side_effect = nullcontext
        self.heldout = [("alpha", [3]), ("beta", [5])]

    def measure(self, values):
        queue = iter(values)

        def loss(model, example, torch):
            self.assertFalse(model.training)
            return Mock(item=Mock(return_value=next(queue)))

        with patch.object(worker, "example_loss", side_effect=loss):
            return worker.checked_baseline(self.model, self.heldout, self.torch)

    def test_small_variation_keeps_original_measurements_and_restores_mode(self):
        before, check = self.measure([2.0, 3.0, 2.0005, 3.0])
        self.assertEqual(before, {"alpha": 2.0, "beta": 3.0})
        self.assertTrue(self.model.training)
        self.assertEqual(self.torch.no_grad.call_count, 2)
        self.assertAlmostEqual(check["max_abs_delta"], 0.0005)
        self.assertEqual(check["tolerance"], 0.001)
        self.assertEqual((check["passes"], check["examples"], check["seed"]), (2, 2, 17))
        self.assertNotIn("alpha", json.dumps(check))
        self.model.training = False
        self.measure([1.0] * 4)
        self.assertFalse(self.model.training)

    def test_equal_means_cannot_hide_opposing_changes(self):
        with self.assertRaisesRegex(RuntimeError, "before any training"):
            self.measure([2.0, 3.0, 2.1, 2.9])
        self.assertTrue(self.model.training)

    def test_nonfinite_or_missing_baselines_fail_closed(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "not finite"):
                self.measure([1.0, 2.0, 1.0, value])
            self.assertTrue(self.model.training)
        for rows in ([], self.heldout * 2):
            with self.assertRaisesRegex(ValueError, "uniquely labeled"):
                worker.checked_baseline(self.model, rows, self.torch)

    def test_same_mean_without_the_same_examples_is_not_a_valid_repeat(self):
        with (
            patch.object(
                worker, "evaluate", side_effect=[{"alpha": 1.0, "beta": 1.0}, {"alpha": 1.0}]
            ),
            self.assertRaisesRegex(RuntimeError, "same held-out examples"),
        ):
            worker.checked_baseline(self.model, self.heldout, self.torch)

    def test_model_that_stays_in_training_mode_is_rejected(self):
        self.model.eval.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "training mode"):
            self.measure([1.0] * 4)
        self.assertTrue(self.model.training)

    def fake_worker(self, second_loss):
        # Exercise the report and optimizer boundary without importing either
        # a model runtime or a CUDA library, or opening checkpoint files.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "memory.peak").write_text("123")
        self.output = root / "trial"
        self.addCleanup(os.umask, os.umask(0o077))
        self.enterContext(patch.dict(os.environ))
        self.enterContext(redirect_stdout(io.StringIO()))
        calls = Mock()
        unsloth = SimpleNamespace(__version__="2026.12.5", FastLanguageModel=calls.loader)
        transformers = SimpleNamespace(__version__="5.18.0", set_seed=calls.seed)
        packed = SimpleNamespace(gguf_packed_supported=lambda: None)
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    "unsloth": unsloth,
                    "unsloth.models": SimpleNamespace(gguf_packed=packed),
                    "transformers": transformers,
                    "torch": self.torch,
                },
            )
        )
        calls.loader.from_pretrained.return_value = self.model, None
        calls.loader.get_peft_model.return_value = self.model
        self.model.config.to_json_string.return_value = "{}"
        self.model.save_pretrained.side_effect = lambda folder, **_: (
            folder / "adapter_model.safetensors"
        ).touch()
        parameter = Mock(requires_grad=True)
        parameter.grad.detach.return_value.abs.return_value.max.return_value.item.return_value = 1.0
        parameter.numel.return_value = 1
        self.model.parameters.return_value = [parameter]
        self.torch.cuda.max_memory_reserved.return_value = 0
        for name, value in (
            ("require_memory_scope", root),
            ("_release_setup_memory", {}),
            ("conversion_config", {}),
            ("encode_local", ([[1]], [("1", [2])], [0, 1], [])),
        ):
            self.enterContext(patch.object(worker, name, return_value=value))
        losses = [Mock(item=Mock(return_value=value)) for value in (2.0, second_loss, 1.0, 1.9)]
        self.enterContext(patch.object(worker, "example_loss", side_effect=losses))
        worker.train(root / "fixture", self.output, dataset=[{}, {}])
        self.assertEqual(calls.mock_calls[0], call.seed(17))
        loader = calls.loader.get_peft_model.call_args.kwargs
        self.assertEqual((loader["random_state"], loader["lora_dropout"]), (17, 0))

    def test_drift_stops_before_optimizer_and_output_creation(self):
        with self.assertRaisesRegex(RuntimeError, "baseline changed"):
            self.fake_worker(2.5)
        self.torch.optim.SGD.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_stable_mock_run_records_repeat_without_changing_before_after(self):
        self.fake_worker(2.0)
        self.torch.optim.SGD.return_value.step.assert_called_once()
        report = json.loads((self.output / "trial.json").read_text())
        self.assertEqual(report["baseline_repeat"]["max_abs_delta"], 0.0)
        self.assertEqual(report["holdout_loss_before"], {"1": 2.0})
        self.assertEqual(report["holdout_loss_after"], {"1": 1.9})
