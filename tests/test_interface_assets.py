"""Public UI caching must never make authenticated data reusable."""

import gzip
import hashlib
import re
from pathlib import Path
from unittest.mock import patch

import test_release

from jarvis import web


class AssetTests(test_release.Fixture):
    request = test_release.WebTests.request

    def setUp(self):
        test_release.Fixture.setUp(self)
        self.app = web.WebApp(self.agent, "t" * 40)
        self.server = web.LocalServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.server.server_close)
        thread = web.threading.Thread(target=self.server.serve_forever, args=(0.025,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def test_public_files_revalidate_by_encoding_and_reject_unlisted_names(self):
        accepted = {"Accept-Encoding": "br, gzip"}
        for asset in sorted(web._ASSETS):
            status, raw, head = self.request("/" + asset, headers=accepted)
            self.assertEqual(status, 200)
            self.assertEqual(head["Content-Encoding"], "gzip")
            self.assertEqual(gzip.decompress(raw), (web._STATIC / asset).read_bytes())
            self.assertEqual(head["Vary"], "Accept-Encoding")
            self.assertEqual(head["Cache-Control"], "private, no-cache, must-revalidate")
            tag = head["ETag"]
            request = {**accepted, "If-None-Match": '"old", W/' + tag}
            status, empty, cached = self.request("/" + asset, headers=request)
            self.assertEqual((status, empty), (304, b""))
            self.assertEqual(cached["ETag"], tag)
            self.assertEqual(cached["Vary"], "Accept-Encoding")
            plain = {"If-None-Match": tag, "Accept-Encoding": "gzip;q=0"}
            status, identity, headers = self.request("/" + asset, headers=plain)
            self.assertEqual((status, identity), (200, gzip.decompress(raw)))
            self.assertNotEqual(tag, headers["ETag"])
            self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(self.request("/secrets.js", headers=accepted)[0], 404)
        self.assertEqual(self.request("/../web.py", headers=accepted)[0], 404)
        cross = {**request, "Origin": "https://invalid.example"}
        self.assertEqual(self.request("/style.css", headers=cross)[0], 403)

    def test_live_edits_even_same_length_replace_cached_content(self):
        original = self.root / "app.js"
        original.write_text("first")
        with patch.object(web, "_STATIC", self.root):
            headers = {"Accept-Encoding": "gzip"}
            tag = self.request("/app.js", headers=headers)[2]["ETag"]
            replacement = Path(self.root, "new.js")
            replacement.write_text("other")
            replacement.replace(original)
            status, raw, result = self.request("/app.js", headers={**headers, "If-None-Match": tag})
            self.assertEqual((status, gzip.decompress(raw)), (200, b"other"))
            self.assertNotEqual(tag, result["ETag"])

    def test_one_complete_launch_stays_hot_during_revalidation(self):
        web._packed_asset.cache_clear()
        self.addCleanup(web._packed_asset.cache_clear)
        paths = ["/"] + ["/" + name for name in sorted(web._ASSETS)]
        for _ in range(2):
            for path in paths:
                status, _, _ = self.request(path, headers={"Accept-Encoding": "gzip"})
                self.assertEqual(status, 200)
        info = web._packed_asset.cache_info()
        self.assertEqual(info.misses, len(paths))
        self.assertEqual(info.hits, len(paths))

    def test_launch_only_versions_the_expected_eager_static_assets(self):
        status, html, headers = self.request("/")
        self.assertEqual((status, headers["Cache-Control"]), (200, "no-store"))
        _, packed, _ = self.request("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(gzip.decompress(packed), html)
        paths = re.findall(rb'(?:href|src)="(/[^"]+\.(?:css|js)[^"]*)"', html)
        names = set()
        for path in paths:
            name, _, digest = path[1:].decode().partition("?v=")
            self.assertIn(name, web._ASSETS)
            self.assertNotIn(name, names)
            names.add(name)
            if name.startswith("compute_"):
                self.assertFalse(digest)
                continue
            self.assertEqual(digest, hashlib.sha256((web._STATIC / name).read_bytes()).hexdigest())
        self.assertTrue({"style.css", "app.js", "shell.js", "model_chat.js"} <= names)

    def test_only_the_exact_current_version_can_skip_revalidation(self):
        page = self.root / "index.html"
        page.write_text('<script src="/app.js" defer></script><script src="/unknown.js"></script>')
        script = self.root / "app.js"
        script.write_bytes(b"first")
        rev = "/app.js?v=" + hashlib.sha256(b"first").hexdigest()
        with patch.object(web, "_STATIC", self.root):
            _, html, headers = self.request("/")
            self.assertIn(rev.encode(), html)
            self.assertIn(b'"/unknown.js"', html)
            self.assertNotIn("ETag", headers)
            for encoding in ("gzip", "identity"):
                accept = {"Accept-Encoding": encoding}
                status, body, head = self.request(rev, headers=accept)
                self.assertEqual(status, 200)
                self.assertEqual(gzip.decompress(body) if encoding == "gzip" else body, b"first")
                self.assertEqual(head["Cache-Control"], "private, max-age=86400, immutable")
                conditional = {**accept, "If-None-Match": head["ETag"]}
                code, empty, unchanged = self.request(rev, headers=conditional)
                self.assertEqual((code, empty), (304, b""))
                self.assertEqual(unchanged["Cache-Control"], head["Cache-Control"])
            for path in ("/app.js", rev[:-1], rev + "&v=extra", rev + "&other=field"):
                self.assertEqual(
                    self.request(path)[2]["Cache-Control"], "private, no-cache, must-revalidate"
                )
            self.assertEqual(self.request(rev, headers={"Origin": "https://example.org"})[0], 403)
            # Same-name, same-length live edits change the link in both launch representations.
            for content in (b"other", b"again"):
                replacement = self.root / "replacement"
                replacement.write_bytes(content)
                replacement.replace(script)
                current = "/app.js?v=" + hashlib.sha256(content).hexdigest()
                self.assertIn(current.encode(), self.request("/")[1])
                compressed = self.request("/", headers={"Accept-Encoding": "gzip"})[1]
                self.assertIn(current.encode(), gzip.decompress(compressed))
                status, raw, head = self.request(rev, headers={"Accept-Encoding": "gzip"})
                self.assertEqual((status, gzip.decompress(raw)), (200, content))
                self.assertNotIn("immutable", head["Cache-Control"])
                rev = current
            script.unlink()
            self.assertIn(b'"/app.js"', self.request("/")[1])

    def test_root_and_private_data_never_revalidate(self):
        for path in ("/", "/api/tools", "/api/conversations", "/api/status"):
            status, _, headers = self.request(
                path, headers={"Accept-Encoding": "gzip", "If-None-Match": "*"}
            )
            self.assertEqual(status, 200)
            self.assertNotIn("ETag", headers)
            self.assertEqual(headers["Cache-Control"], "no-store")
            if path != "/":
                self.assertNotIn("Content-Encoding", headers)
                self.assertEqual(
                    self.request(path, headers={"Authorization": "", "If-None-Match": "*"})[0], 403
                )
