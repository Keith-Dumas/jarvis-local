"""Exercise the actual CLI on tiny synthetic shards. No model process or network."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from jarvis import qwen4

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/install_qwen4_abliterated.py"
SPEC = importlib.util.spec_from_file_location("fixture_qwen_installer", SCRIPT)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)
SHARDS = (b"synthetic variant", b"synthetic shared table")


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, JARVIS_QWEN4_HOME=str(self.home)))
        self.runner = self.home / "runtime/llama-server"
        self.runner.parent.mkdir()
        self.runner.touch(mode=0o700)
        self.profile = replace(
            installer.CHECKPOINT,
            shards=tuple((len(s), hashlib.sha256(s).hexdigest()) for s in SHARDS),
        )
        self.enterContext(patch.object(installer, "CHECKPOINT", self.profile))
        self.enterContext(patch.dict(qwen4.CHECKPOINTS, {qwen4.ABLITERATED_MODEL: self.profile}))
        self.enterContext(patch.object(installer.shutil, "which", return_value="/usr/bin/curl"))
        self.run_cmd = self.enterContext(patch.object(installer.subprocess, "run"))
        self.run_cmd.side_effect = self.transfer
        self.requests = []
        self.models = self.home / "models"
        self.destination = self.models / self.profile.folder
        self.staging = self.models / installer.STAGING_PREFIX
        self.stock = (
            self.models / installer.STOCK.folder / (installer.STOCK.stem + "-00002-of-00002.gguf")
        )

    def transfer(self, args, **opts):
        if args[0] == "cp":
            self.assertIn("--reflink=always", args)
            return subprocess.CompletedProcess(args, 1)  # Exercise the link fallback.
        self.assertEqual(args[:2], ["curl", "--disable"])
        self.assertTrue(opts["check"])
        for flag in ("--proto", "--proto-redir"):
            self.assertEqual(args[args.index(flag) + 1], "=https")
        path = Path(args[args.index("--output") + 1])
        i = [installer.shard_name(j) for j in (1, 2)].index(path.name)
        self.assertEqual(path.parent, self.staging)
        self.assertEqual(
            args[-1],
            f"https://huggingface.co/{self.profile.source}/resolve/"
            f"{self.profile.revision}/{qwen4.QUANT}/{path.name}",
        )
        self.assertEqual(args[args.index("--max-filesize") + 1], str(len(SHARDS[i])))
        self.assertEqual(args[args.index("--continue-at") + 1], "-")
        self.requests.append(i + 1)
        with path.open("ab") as stream:
            stream.write(SHARDS[i][stream.tell() :])

    def invoke(self, *args, error=None):
        message = io.StringIO()
        with contextlib.redirect_stdout(message), contextlib.redirect_stderr(message):
            if error:
                with self.assertRaises(SystemExit) as exc:
                    installer.main(args)
                self.assertEqual(exc.exception.code, 1)
                self.assertIn(error, message.getvalue())
                self.assertNotIn("Traceback", message.getvalue())
            else:
                installer.main(args)
        return message.getvalue()

    def assert_ready(self):
        self.assertEqual(qwen4.installed_models(), [qwen4.ABLITERATED_MODEL])
        self.assertEqual(
            json.loads((self.destination / "provenance.json").read_text()), installer.provenance()
        )
        for index, blob in enumerate(SHARDS, 1):
            self.assertEqual((self.destination / installer.shard_name(index)).read_bytes(), blob)
        self.assertFalse(self.staging.exists())
        self.assertEqual(set(self.home.iterdir()), {self.models, self.runner.parent})

    def test_standalone_and_verified_repeat(self):
        self.invoke("--standalone")
        self.assert_ready()
        self.assertEqual(self.requests, [1, 2])
        self.run_cmd.reset_mock()
        for mode in ([], ["--offline"], ["--standalone"]):
            self.assertIn("already installed", self.invoke(*mode))
        self.run_cmd.assert_not_called()

    def test_stock_reuse_without_loading_or_replacing(self):
        self.stock.parent.mkdir(parents=True)
        self.stock.write_bytes(SHARDS[1])
        original = self.stock.stat()
        self.invoke()
        self.assertEqual(self.requests, [1])
        self.assertTrue(os.path.samestat(original, self.stock.stat()))
        self.assertEqual(self.stock.read_bytes(), SHARDS[1])
        self.assert_ready()

    def test_missing_stock_never_silently_downloads_both(self):
        self.invoke(error="--standalone")
        self.models.mkdir()
        self.invoke(error="--standalone")
        self.run_cmd.assert_not_called()

    def test_runner_is_required_before_any_fetch(self):
        self.runner.unlink()
        self.invoke("--standalone", error="llama-server")
        self.assertFalse(self.models.exists())
        self.run_cmd.assert_not_called()

    def test_interrupted_second_shard_can_resume(self):
        def fail_second(args, **opts):
            if args[-1].endswith(installer.shard_name(2)):
                (self.staging / installer.shard_name(2)).write_bytes(SHARDS[1][:5])
                raise subprocess.CalledProcessError(28, args)
            self.transfer(args, **opts)

        self.run_cmd.side_effect = fail_second
        self.invoke("--standalone", error="curl exit 28")
        self.assertFalse(self.destination.exists())
        self.assertFalse((self.staging / "provenance.json").exists())
        self.assertIsNone(qwen4.assets(qwen4.ABLITERATED_MODEL))
        self.run_cmd.side_effect = self.transfer
        self.invoke("--standalone")
        self.assertEqual(self.requests, [1, 2])
        self.assert_ready()

    def test_offline_never_calls_curl(self):
        self.staging.mkdir(parents=True, mode=0o700)
        for index, blob in enumerate(SHARDS, 1):
            self.invoke("--offline", error="Offline mode")
            (self.staging / installer.shard_name(index)).write_bytes(blob)
        self.invoke("--offline")
        self.run_cmd.assert_not_called()
        self.assert_ready()

    def test_bad_first_hash_stops_before_second_download(self):
        def tamper(args, **opts):
            self.transfer(args, **opts)
            (self.staging / installer.shard_name(1)).write_bytes(b"?" * len(SHARDS[0]))

        self.run_cmd.side_effect = tamper
        self.invoke("--standalone", error="Checksum verification failed")
        self.assertEqual(self.requests, [1])
        self.assertFalse(self.destination.exists())

    def test_wrong_stock_does_not_trigger_download(self):
        self.stock.parent.mkdir(parents=True)
        self.stock.write_bytes(b"?" * len(SHARDS[1]))
        self.invoke("--standalone", error="Checksum verification failed")
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.requests, [])

    def test_preserves_unrecognized_destination_and_staging_contents(self):
        self.destination.mkdir(parents=True)
        existing = self.destination / "keep.txt"
        existing.write_text("leave alone")
        self.invoke("--standalone", error="preserved")
        self.assertEqual(existing.read_text(), "leave alone")
        self.destination.rename(self.staging)
        self.staging.chmod(0o700)
        self.invoke("--standalone", error="Unexpected files")
        self.run_cmd.assert_not_called()

    def test_refuses_linked_partial_download(self):
        self.staging.mkdir(parents=True, mode=0o700)
        outside = self.home / "original"
        outside.write_bytes(b"keep")
        first = self.staging / installer.shard_name(1)
        first.symlink_to(outside)
        self.invoke("--standalone", error="Unexpected staged download")
        first.unlink()
        os.link(outside, first)
        self.invoke("--standalone", error="Cannot safely resume")
        self.assertEqual(outside.read_bytes(), b"keep")
        self.run_cmd.assert_not_called()

    def test_preflight_checks_disk_space(self):
        with patch.object(installer.shutil, "disk_usage") as usage:
            usage.return_value.free = 1
            self.invoke("--standalone", error="Not enough free space")
        self.run_cmd.assert_not_called()


if __name__ == "__main__":
    unittest.main()
