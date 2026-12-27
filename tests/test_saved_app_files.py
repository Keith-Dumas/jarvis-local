import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import test_ai_apps

from jarvis.workspace import Workspace


class WorkspaceRegressionTests(unittest.TestCase):
    def setUp(self):
        self.t = test_ai_apps.AppTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_saved_app_stays_listed_and_openable_beside_newer_files(self):
        self.t.save(self.t.plan())
        row = json.loads(self.t.f.request("/api/builds")[1])["builds"][0]
        root = Path(self.t.f.workspace)
        app = root / "apps/review.jarvis.json"
        before = app.read_bytes()
        base = time.time() + 1000
        for count in range(102):
            if count:
                probe = root / ("probe%03d.py" % count)
                probe.write_text("x = %d\n" % count)
                os.utime(probe, (base + count, base + count))
            if count in (0, 99, 100, 101):
                with self.subTest(count=count):
                    builds = json.loads(self.t.f.request("/api/builds")[1])["builds"]
                    self.assertTrue(any(str(row["id"]) == str(b.get("id")) for b in builds))
                    code, raw, _ = self.t.f.request("/api/apps/open", {"id": row["id"]})
                    self.assertEqual(code, 200, json.loads(raw).get("error"))
                    self.assertEqual(app.read_bytes(), before)

    def test_overwrite_keeps_executable_bit_only_for_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            target = Path(tmp) / "launcher.py"
            for prior, expected in ((0o600, 0o600), (0o611, 0o600), (0o700, 0o700), (0o755, 0o700)):
                with self.subTest(prior=oct(prior)):
                    target.write_text("old")
                    os.chmod(target, prior)
                    want = ws.write_target("launcher.py", True)[0]
                    ws.write("launcher.py", "new", True, expected=want)
                    self.assertEqual(os.stat(target).st_mode & 0o777, expected)
                    self.assertEqual(target.read_text(), "new")


if __name__ == "__main__":
    unittest.main()
