"""Qwen 4 pilot length checks with synthetic text only."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis import qwen4, qwen4_trial
from jarvis import qwen4_lengths as lengths


def pair(question="Hi", answer="hello"):
    return {"question": question, "answer": answer}


class PilotLengthsTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shard = root / "fixture.gguf"
        self.shard.write_bytes(b"unverified metadata")
        self.assets = (Path(__file__), self.shard)
        self.enterContext(patch.object(lengths, "_cache", lengths.OrderedDict()))
        self.enterContext(patch.object(lengths, "_local_assets", return_value=self.assets))

    def test_separate_encoding_includes_chat_template_and_end_token(self):
        tokenizer = Mock()
        tokenizer.encode.side_effect = [Mock(ids=[1, 2, 3]), Mock(ids=[4, 5])]
        self.assertEqual(lengths._count(tokenizer, "  hello\n", "ok"), 5)
        prompt, answer = tokenizer.encode.call_args_list
        self.assertEqual(
            prompt.args[0],
            "<|im_start|>system\nReasoning effort is set to off.<|im_end|>\n"
            "<|im_start|>user\n  hello\n<|im_end|>\n<|im_start|>assistant\n<think></think>",
        )
        self.assertEqual(answer.args[0], "ok<|im_end|>")
        self.assertEqual(prompt.kwargs, {"add_special_tokens": False})
        self.assertEqual(answer.kwargs, prompt.kwargs)

    def test_deduplicate_and_reassemble_without_retaining_text(self):
        first, second = pair("private question A"), pair("private question B")
        with patch.object(lengths, "_measure", return_value=[64, 65]) as measure:
            result = lengths.preflight(qwen4.MODEL, [first, second, second, first])
            self.assertEqual(result, [64, 65, 65, 64])
            self.assertEqual(lengths.preflight(qwen4.MODEL, [second, first]), [65, 64])
            measure.assert_called_once()
            self.assertEqual(len(measure.call_args.args[-1]), 2)
            self.assertTrue(all(isinstance(k, bytes) and len(k) == 32 for k in lengths._cache))
            self.assertEqual(list(lengths._cache.values()), [65, 64])
            self.assertNotIn("private question", repr(lengths._cache))

    def test_cache_bound_model_and_replacement(self):
        with (
            patch.object(lengths, "_CACHE_LIMIT", 2),
            patch.object(lengths, "_measure", side_effect=[[44], [45], [46], [47]]),
        ):
            self.assertEqual(lengths.preflight(qwen4.MODEL, [pair()]), [44])
            self.assertEqual(lengths.preflight(qwen4.ABLITERATED_MODEL, [pair()]), [45])
            self.shard.write_bytes(b"a different tokenizer fixture")
            self.assertEqual(lengths.preflight(qwen4.MODEL, [pair()]), [46])
            self.assertEqual(lengths.preflight(qwen4.MODEL, [pair(answer="changed")]), [47])
            self.assertEqual(list(lengths._cache.values()), [46, 47])

    def test_missing_assets_or_malformed_examples_never_launch(self):
        with patch.object(lengths, "_measure") as measure:
            for rows in [
                None,
                {},
                [None],
                [{}],
                [pair(answer=1)],
                [pair("")],
                [pair("x" * 1001)],
                [pair(answer="x" * 801)],
                [pair("\ud800")],
                [pair()] * 65,
            ]:
                self.assertIsNone(lengths.preflight(qwen4.MODEL, rows))
            self.assertEqual(lengths.preflight(qwen4.MODEL, []), [])
            with patch.object(lengths, "_local_assets", return_value=None):
                self.assertIsNone(lengths.preflight(qwen4.MODEL, [pair()]))
            measure.assert_not_called()

    def test_bad_worker_responses_are_not_cached(self):
        for result in [None, [], [1, 2], [0], [-5], [9000], [True], ["64"], {"count": 2}]:
            with patch.object(lengths, "_measure", return_value=result):
                self.assertIsNone(lengths.preflight(qwen4.MODEL, [pair()]))
                self.assertFalse(lengths._cache)
        for exc in [OSError(), subprocess.TimeoutExpired("preflight", 8), ValueError()]:
            with patch.object(lengths, "_measure", side_effect=exc):
                self.assertIsNone(lengths.preflight(qwen4.MODEL, [pair()]))
                self.assertFalse(lengths._cache)

    def test_unrecognized_or_symlinked_metadata_is_rejected(self):
        with self.assertRaises(ValueError):
            lengths._metadata(self.shard)
        link = self.shard.with_name("symlink.gguf")
        link.symlink_to(self.shard)
        with self.assertRaises(OSError):
            lengths._metadata(link)

    def test_worker_uses_an_isolated_pipe(self):
        text = "synthetic private input"
        with patch.object(subprocess, "run", return_value=Mock(stdout=b"[41]")) as run:
            self.assertEqual(lengths.preflight(qwen4.MODEL, [pair(text)]), [41])
        args = run.call_args.args[0]
        kwargs = run.call_args.kwargs
        self.assertNotIn(text, str(args))
        self.assertNotIn(text, str(kwargs["env"]))
        self.assertIn("-IB", args)
        self.assertEqual(json.loads(kwargs["input"]), [[text, "hello"]])
        self.assertEqual(kwargs["env"]["CUDA_VISIBLE_DEVICES"], "")
        self.assertEqual(kwargs["env"]["HF_HUB_OFFLINE"], "1")
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertGreater(kwargs["timeout"], 0)


class InstalledTokenizerTests(unittest.TestCase):
    def test_installed_tokenizer_template_boundaries(self):
        # From the pinned Transformers + Qwen4 split, as used by encode_example.
        # Reads only local tokenizer metadata when this laptop's lab is present.
        models = [m for m in qwen4.CHECKPOINTS if qwen4_trial.installed(m)]
        if not models:
            self.skipTest("No local Qwen 4 training tokenizer installed")
        rows = [
            pair("hello?", "hi"),
            pair("  Ало? 😀\r\n𝄞  ", "Добрый день!"),
            pair("Source excerpt:\nI prefer red.\n\nQuestion: What color?", "Red."),
            *[pair(answer=" word" * n) for n in (38, 39, 40)],
        ]
        for model in models:
            with self.subTest(model=model):
                self.assertEqual(lengths.preflight(model, rows), [27, 39, 40, 63, 64, 65])
