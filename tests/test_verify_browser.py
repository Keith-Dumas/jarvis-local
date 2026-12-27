"""Check the browser runner without a browser, personal settings or a real model."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = Path("scripts/verify_browser.py")
DEFAULTS = (
    "tests/browser_new_chat.py",
    "tests/browser_chat_races.py",
    "tests/browser_chat_delete.py",
    "scripts/verify_chat_paging_ui.py",
)
# This synthetic project exercises the runner protocol only.
OK = """import os, sys
from pathlib import Path
sys.modules['playwright.sync_api'] = object()
assert os.environ['PYTHONPATH'] == str(Path.cwd() / 'src')
assert os.environ['PLAYWRIGHT_BROWSERS_PATH'] == '/fixture/browser'
assert not {'JARVIS_HOME', 'JARVIS_QWEN4_HOME', 'TEST_SECRET'} & os.environ.keys()
assert Path.home() == Path(os.environ['TMPDIR'])
assert not (Path.home() / 'reused').exists()
(Path.home() / 'reused').touch()
assert not Path('dist/private.txt').exists()
Path('dist/artifact').write_text('disposable')
"""


class VerifyBrowserTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.report = self.root / "report.json"
        for folder in ("scripts", "tests", "dist", "src/jarvis"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "dist/private.txt").write_text("do not stage")
        (self.root / "src/jarvis/__init__.py").touch()
        (self.root / "install.py").write_text(
            "import shutil\ndef _stage(root, target):\n"
            "    shutil.copytree(root / 'src', target / 'src')\n"
        )
        shutil.copyfile(ROOT / RUNNER, self.root / RUNNER)
        for suite in DEFAULTS:
            (self.root / suite).write_text(OK)

    def check_run(self, *args, expected=0, optimize=False):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                *(["-O"] if optimize else []),
                str(RUNNER),
                "--report",
                str(self.report),
                *args,
            ],
            cwd=self.root,
            env={
                "PATH": os.defpath,
                "HOME": str(self.root),
                "JARVIS_HOME": "old",
                "JARVIS_QWEN4_HOME": "old",
                "TEST_SECRET": "hidden",
                "PLAYWRIGHT_BROWSERS_PATH": "/fixture/browser",
                "PYTHONNOUSERSITE": "1",
            },
            capture_output=True,
            timeout=20,
            text=True,
        )
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        if expected == 2:
            return
        report = json.loads(self.report.read_text())
        self.assertEqual(report["passed"], expected == 0)
        self.assertEqual(len(report["results"]), report["selected"])
        self.assertNotIn("hidden", self.report.read_text())
        self.assertFalse((self.root / "dist/artifact").exists())
        return report

    def test_default_all_and_isolation(self):
        extra = ["tests/browser_future.py", "scripts/verify_future_ui.py"]
        for name in extra:
            (self.root / name).write_text(OK)
        (self.root / "scripts/verify_live.py").write_text("raise RuntimeError")
        report = self.check_run()
        self.assertEqual({r["suite"] for r in report["results"]}, set(DEFAULTS))
        report = self.check_run("--all", "--jobs", "3")
        self.assertEqual({r["suite"] for r in report["results"]}, set(DEFAULTS + tuple(extra)))
        self.assertEqual(report["discovered"], len(DEFAULTS) + 2)

    def test_failures_include_skips_early_exit_and_timeout(self):
        cases = [
            ("print('Skipping check')", "skipped"),
            ("raise SystemExit(0)", "failed"),
            ("assert False", "failed"),
            ("import time\ntime.sleep(5)", "timeout"),
        ]
        for name, (code, _) in zip(DEFAULTS, cases, strict=True):
            (self.root / name).write_text(OK + code)
        report = self.check_run("--all", "--jobs", "4", "--timeout", "1", expected=1)
        self.assertEqual(
            {r["suite"]: r["status"] for r in report["results"]},
            {name: status for name, (_, status) in zip(DEFAULTS, cases, strict=True)},
        )

    def test_modified_source_invalidates_run(self):
        (self.root / DEFAULTS[0]).write_text(OK + "Path(__file__).write_text('changed')")
        report = self.check_run("--suite", DEFAULTS[0], expected=1)
        self.assertFalse(report["source_unchanged"])
        self.assertTrue((self.root / DEFAULTS[0]).read_text().startswith(OK))

    def test_invalid_invocations(self):
        self.check_run(expected=2, optimize=True)
        self.check_run("--jobs", "5", expected=2)
        self.check_run("--suite", "../other.py", expected=2)
        (self.root / DEFAULTS[0]).unlink()
        self.check_run("--all", expected=2)

    def test_network_guard_and_showcase_helpers(self):
        # Emit audit events directly. No actual DNS or remote connection attempt.
        suite = "scripts/verify_example_ui.py"
        (self.root / "scripts/showcase.py").write_text("import showcase_architecture")
        (self.root / "scripts/showcase_architecture.py").touch()
        helpers = self.root / "deploy/build_check"
        helpers.mkdir(parents=True)
        for name in ("client.py", "worker.py", "private.txt"):
            (helpers / name).touch()
        (self.root / suite).write_text(
            OK
            + """
import socket, showcase
assert {f.name for f in Path("deploy/build_check").iterdir()} == {"client.py", "worker.py"}
for host in ("localhost", "127.0.0.2", "::1", "::ffff:127.0.0.1"):
    sys.audit("socket.getaddrinfo", host, 80, 0, 0, 0)
with socket.socket(socket.AF_UNIX) as local:
    sys.audit("socket.connect", local, "/fixture.sock")
with socket.socket() as client:
    for event, args in [
        ("socket.connect", (client, ("192.0.2.1", 80))),
        ("socket.bind", (client, ("0.0.0.0", 0))),
        ("socket.sendto", (client, ("2001:db8::1", 80))),
        ("socket.getaddrinfo", ("remote.invalid", 80, 0, 0, 0)),
        ("socket.getnameinfo", (("192.0.2.1", 80),)),
        ("subprocess.Popen", ("python", ["python", "-I", "src/jarvis/web_search.py"])),
        ("subprocess.Popen", ("python", ["python", "-I", "src/jarvis/page_read.py"])),
    ]:
        try:
            sys.audit(event, *args)
        except PermissionError:
            continue
        raise AssertionError(event)
"""
        )
        self.check_run("--suite", suite)
