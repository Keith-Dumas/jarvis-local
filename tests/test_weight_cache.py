"""Reclaimable weight caching never reads a database or a prompt."""

import importlib.util
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "warm", Path(__file__).resolve().parents[1] / "deploy/weight_cache/warm.py"
)
warm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(warm)


class CacheGuardTests(TestCase):
    def test_budget_is_bounded(self):
        args = dict(available=41000, primary=19600, swap=0, pressure=0)
        self.assertLessEqual(warm.capacity("laptop", **args), 11000)
        self.assertEqual(warm.capacity("worker1", **args), 2048)
        args["available"] = 24000
        self.assertEqual(warm.capacity("laptop", **args), 0)
        args.update(available=22200, primary=15860)
        self.assertEqual(warm.capacity("worker1", **args), 2048)
        args["swap"] = 1
        self.assertEqual(warm.capacity("worker1", **args), 0)
        args.update(swap=0, pressure=0.5)
        self.assertEqual(warm.capacity("worker1", **args), 0)

    def test_stopped_model_has_no_file_io(self):
        with (
            patch.object(warm, "running", return_value=None),
            patch.object(warm.os, "open") as opened,
        ):
            self.assertEqual(warm.warm("worker1"), 0)
            opened.assert_not_called()
