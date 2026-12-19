"""Synthetic local installs and revocation only. No binary execution."""

import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import compute_spare as spare

SPEC = importlib.util.spec_from_file_location(
    "spare_setup", Path(__file__).resolve().parents[1] / "scripts/compute_spare_setup.py"
)
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = tmp / "compute"
        self.folder = self.root / "spare"
        self.cpu = tmp / "cpu"
        self.cpu.write_bytes(b"cpu")
        self.enterContext(patch.object(setup.os, "geteuid", return_value=1000))
        self.enterContext(
            patch.dict(
                spare.BINARIES,
                {
                    k: (3, hashlib.sha256(v).hexdigest())
                    for k, v in [("xmrig", b"cpu"), ("wildrig-ng", b"gpu")]
                },
            )
        )

        def prepare(_, target):
            (target / "wildrig-ng").write_bytes(b"gpu")
            (target / "wildrig-ng").chmod(0o500)

        self.gpu = self.enterContext(
            patch.object(setup.gpu, "prepare_wildrig", side_effect=prepare)
        )

    def test_off_by_default_and_preserve_files(self):
        setup.setup(self.root, self.cpu)
        self.assertTrue((self.folder / "xmrig").exists())
        installed = self.folder / "xmrig"
        inode = installed.stat().st_ino
        setup.setup(self.root, self.cpu, Path("fake"))
        self.assertEqual(inode, installed.stat().st_ino)
        self.assertEqual((self.folder / "wildrig-ng").stat().st_mode & 0o777, 0o500)
        other = self.root / "pool-completed.json"
        other.write_bytes(b"unchanged")
        setup.setup(self.root)
        self.assertFalse(self.folder.exists())
        self.assertEqual(other.read_bytes(), b"unchanged")
        self.assertEqual(self.cpu.read_bytes(), b"cpu")

    def test_bad_hash_no_install(self):
        self.cpu.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            setup.setup(self.root, self.cpu, Path("fake"))
        self.assertFalse(self.folder.exists())

    def test_revoke_refuses_changed_or_unexpected_files(self):
        setup.setup(self.root, self.cpu)
        unknown = self.folder / "other"
        unknown.write_bytes(b"preserve")
        with self.assertRaises(ValueError):
            setup.setup(self.root)
        self.assertEqual(unknown.read_bytes(), b"preserve")
        self.assertTrue((self.folder / "xmrig").exists())

    def test_source_symlinks_and_privileged_install_rejected(self):
        alias = self.cpu.parent / "link"
        alias.symlink_to(self.cpu)
        with self.assertRaises(ValueError):
            setup.setup(self.root, alias)
        with patch.object(setup.os, "geteuid", return_value=0), self.assertRaises(ValueError):
            setup.setup(self.root, self.cpu)
