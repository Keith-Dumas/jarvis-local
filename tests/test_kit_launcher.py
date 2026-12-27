import base64
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from jarvis.quick_pc import archive

INVITE = {
    "name": "test",
    "client_key": "ck",
    "kind": "pair",
    "expires": "2099-01-01",
    "accept_until": "2099-01-02",
}


def _script(marker):
    return (
        "import sys, json\n"
        "from pathlib import Path\n"
        "assert sys.flags.isolated\n"
        "Path('jarvis-pair.json').write_text(json.dumps({'m': '%s'}))\n"
        "Path('n.txt').write_text('ok')\n"
    ) % marker


def _kit(kind="ai"):
    files = {
        "quick_ai.py": _script("ai"),
        "quick_pc.py": _script("compute"),
        "quick_docs.py": _script("docs"),
        "extras/example.txt": b"ready",
    }
    with patch.object(sys.modules["jarvis.quick_pc"], "fingerprint", return_value="fp"):
        return archive(dict(INVITE, kind=kind), files)


def _run(tmp, kit):
    tmp = Path(tmp)
    p = tmp / "k.zip"
    p.write_bytes(base64.b64decode(kit["zip_base64"]))
    return subprocess.run(
        [sys.executable, "-I", str(p)],
        cwd=str(tmp),
        capture_output=True,
        timeout=10,
    )


class TestKitLauncher(unittest.TestCase):
    def test_roles(self):
        for kind, marker in [("ai", "ai"), ("compute", "compute"), ("docs", "docs")]:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                kit = _kit(kind)
                r = _run(tmp, kit)
                self.assertEqual(r.returncode, 0, r.stderr.decode())

                setup_dirs = [d for d in os.listdir(tmp) if d.startswith("JARVIS-setup-")]
                self.assertEqual(len(setup_dirs), 1)
                setup = Path(tmp) / setup_dirs[0]

                # permission 0700
                mode = stat.S_IMODE(os.stat(str(setup)).st_mode)
                self.assertEqual(mode, 0o700)

                # no __main__.py inside setup dir
                self.assertNotIn("__main__.py", os.listdir(str(setup)))

                # receipt marker
                receipt = json.loads((setup / "jarvis-pair.json").read_text())
                self.assertEqual(receipt["m"], marker)

                # extras/example.txt inside setup dir
                self.assertEqual((setup / "extras" / "example.txt").read_bytes(), b"ready")

    def test_no_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _kit("ai")
            r1 = _run(tmp, kit)
            self.assertEqual(r1.returncode, 0, r1.stderr.decode())
            r2 = _run(tmp, kit)
            self.assertEqual(r2.returncode, 0, r2.stderr.decode())

            dirs = [d for d in os.listdir(tmp) if d.startswith("JARVIS-setup-")]
            self.assertEqual(len(dirs), 2)
            self.assertNotEqual(dirs[0], dirs[1])

    def test_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _kit("ai")
            p = Path(tmp) / "k.zip"
            p.write_bytes(base64.b64decode(kit["zip_base64"]))
            r = subprocess.run(
                [sys.executable, "-I", str(p), "--help"],
                cwd=str(tmp),
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(r.returncode, 0)
            self.assertFalse(any(d.startswith("JARVIS-setup-") for d in os.listdir(tmp)))
            r = subprocess.run(
                [sys.executable, "-I", str(p), "--remove"],
                cwd=str(tmp),
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(r.returncode, 2)
            self.assertFalse(any(d.startswith("JARVIS-setup-") for d in os.listdir(tmp)))

    def test_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _kit("ai")
            p = Path(tmp) / "k.zip"
            p.write_bytes(base64.b64decode(kit["zip_base64"]))
            with zipfile.ZipFile(str(p), "a") as z:
                z.writestr("extras/../sibling.txt", "x")
            r = subprocess.run(
                [sys.executable, "-I", str(p)],
                cwd=str(tmp),
                capture_output=True,
                timeout=10,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(any(d.startswith("JARVIS-setup-") for d in os.listdir(tmp)))


if __name__ == "__main__":
    unittest.main()
