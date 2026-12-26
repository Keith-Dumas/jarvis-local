"""Private sockets and synthetic public text. The tests never contact the internet."""

import importlib.util
import json
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "deploy" / "doc_index" / "doc_index.py"
SPEC = importlib.util.spec_from_file_location("manuals", SOURCE)
manuals = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manuals)
QUERY = "Python 3.14 pathlib Path.read_text documentation"
ROWS = [
    ["Overview", "A short description."],
    ["Example", "Return a value."],
    ["Path.read_text()", "Return the decoded file content."],
]
HTML = (
    b"<h1>Python 3.14.0 site</h1><div role='main'><h1>Title</h1>"
    b"<p>Source code: ignored</p><script>ignored</script><p>A &amp; B</p>"
    b"<pre>ignored</pre><dt>Path.read_text()</dt><p>Return the decoded text.</p>"
    b"</div><p>ignored</p>"
)


def fixture():
    return {
        "created": int(time.time()),
        "version": manuals.VERSION,
        "manuals": {name: ROWS for name in manuals.MODULES},
    }


class SearchTests(unittest.TestCase):
    def test_narrow_route(self):
        for query in (
            QUERY,
            "Python documentation for json and pathlib",
            "Python 3.14 json.dumps reference",
            "Python 3 standard library os.path.join",
            "Python docs concurrent.futures and urllib.parse",
        ):
            self.assertTrue(manuals.eligible(query), query)
        for query in (
            None,
            4,
            "Python pathlib",
            "pathlib docs",
            "python docs",
            "python docs django",
            "Python 3.13 pathlib documentation",
            "Python 3.15 pathlib documentation",
            "Python 2 docs json",
            "Python 3.14.9 documentation json",
            "Python docs for concurrent.futures and urllib.request",
            "Python docs pathlib json collections io",
            "Python docs for pathlib\ntext",
            "Python docs for pathlib " + "a" * 768,
            "Python docs for json https://docs.python.org",
            "Python docs for json and www.example.org",
            "Python docs for json /home/fixture/demo",
            "latest Python documentation for json",
            "Python 2025 docs for json",
            "Python docs changeLog for json",
            "Python docs pathlib versus json",
        ):
            self.assertFalse(manuals.eligible(query), query)

    def test_api_symbol_outweighs_order(self):
        index = manuals.Index(fixture())
        (row,) = index.search(QUERY)
        self.assertEqual(row["url"], "https://docs.python.org/3.14/library/pathlib.html")
        self.assertTrue(row["read"])
        self.assertTrue(row["excerpt"].startswith("Path.read_text()"))
        self.assertLessEqual(len(row["excerpt"]), manuals.MAX_EXCERPT)

    def test_scope_coverage_and_order(self):
        index = manuals.Index(fixture())
        rows = index.search("Python docs json and pathlib and json")
        self.assertEqual([r["url"] for r in rows], [manuals.url("json"), manuals.url("pathlib")])
        self.assertEqual(index.search(QUERY + " and another_unknown_manual"), [])
        self.assertEqual(index.search("Python docs pathlib.Path.nonexistent"), [])
        self.assertEqual(index.search("Python latest documentation pathlib"), [])

    def test_snapshot_expires_while_service_is_running(self):
        data = fixture()
        index = manuals.Index(data)
        now = data["created"]
        for value in (now + manuals.LIFETIME, now - 301):
            with patch.object(manuals.time, "time", return_value=value):
                self.assertEqual(index.search(QUERY), [])
                with self.assertRaises(ValueError):
                    manuals.Index(data)

    def test_never_follows_links_or_extracts_script_and_code_blocks(self):
        self.assertEqual(
            manuals._extract(HTML),
            [
                ["Title", "A & B"],
                ["Path.read_text()", "Return the decoded text."],
            ],
        )
        with patch("http.client.HTTPSConnection") as connect:
            with self.assertRaises(ValueError):
                manuals._download("https://example.org")
            connect.assert_not_called()
            response = connect.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(ValueError):
                manuals._download("json")
            response.read.assert_not_called()
            connect.assert_called_once_with("docs.python.org", timeout=8)
            self.assertEqual(
                connect.return_value.request.call_args.args, ("GET", "/3.14/library/json.html")
            )

    def test_oversize_and_attachment_rejections(self):
        with patch("http.client.HTTPSConnection") as connect:
            reply = connect.return_value.getresponse.return_value
            reply.status = 200
            reply.headers.get_content_type.return_value = "text/html"
            reply.getheader.side_effect = lambda key, default=None: default
            reply.length = manuals.LIMIT + 1
            with self.assertRaises(ValueError):
                manuals._download("os")
            reply.length = 12
            reply.getheader.side_effect = lambda key, default=None: (
                "attachment" if key == "Content-Disposition" else default
            )
            with self.assertRaises(ValueError):
                manuals._download("os")
            reply.read.assert_not_called()
            reply.getheader.side_effect = lambda key, default=None: default
            reply.length = None
            reply.read.return_value = HTML + b" " * manuals.LIMIT
            with self.assertRaises(ValueError):
                manuals._download("os")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "manuals.json"
        with patch.object(manuals, "_download", return_value=ROWS):
            self.data = manuals._build(self.path)

    def test_shape_and_checksums(self):
        self.assertEqual(self.data, manuals._load(self.path))
        self.path.write_bytes(self.path.read_bytes().replace(b"decoded", b"corrupt"))
        with self.assertRaises(ValueError):
            manuals._load(self.path)
        with self.assertRaises(ValueError):
            manuals._validate(dict(self.data, version=3))
        with self.assertRaises(ValueError):
            manuals._validate(dict(self.data, created=True))
        for key, value in [
            ("unknown", ROWS),
            ("pathlib", [["<script>", "text"]] * 3),
            ("io", ["a", "b", "c"]),
            ("time", []),
            ("os", [[]] * 2001),
        ]:
            pages = dict(self.data["manuals"])
            pages[key] = value
            with self.assertRaises(ValueError):
                manuals._validate(dict(self.data, manuals=pages))

    def test_untrusted_files_and_replacement(self):
        alias = self.root / "alias"
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            manuals._load(alias)
        self.path.chmod(0o666)
        with self.assertRaises(ValueError):
            manuals._load(self.path)
        original = self.path.read_bytes()
        with (
            patch.object(manuals, "_download", return_value=ROWS),
            self.assertRaises(FileExistsError),
        ):
            manuals._build(self.path)
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(set(self.root.iterdir()), {alias, self.path})

    def test_lookup_without_service_and_invalid_runtime_dir(self):
        path = self.root / "nonexistent"
        self.assertEqual(manuals.lookup(QUERY, path), [])
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            manuals.serve(manuals.Index(self.data), path)
        self.assertFalse(path.exists())

    def test_live_roundtrip_no_query_files_or_logging(self):
        path = self.root / "index.sock"
        source = (
            "import runpy,sys,pathlib; m=runpy.run_path(sys.argv[1]); "
            "m['serve'](m['Index'](m['_load'](pathlib.Path(sys.argv[2]))), pathlib.Path(sys.argv[3]))"
        )
        child = subprocess.Popen(
            [sys.executable, "-ISB", "-c", source, str(SOURCE), str(self.path), str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            for _ in range(150):
                if manuals.lookup(QUERY, path):
                    break
                time.sleep(0.01)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o660)
            self.assertEqual(manuals.lookup(QUERY, path), manuals.Index(self.data).search(QUERY))
            self.assertEqual(manuals.lookup(QUERY + " omitted", path), [])
            for bad in (b"\xff", b"x" * 3500):
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(2)
                    client.connect(str(path))
                    client.sendall(bad)
                    client.shutdown(socket.SHUT_WR)
                    try:
                        self.assertEqual(client.recv(1), b"")
                    except ConnectionResetError:
                        # Linux may reset a socket with unread surplus bytes.
                        self.assertGreater(len(bad), 4 * manuals.MAX_QUERY)
            self.assertTrue(manuals.lookup(QUERY, path))
        finally:
            child.terminate()
            out, err = child.communicate(timeout=3)
        self.assertEqual((out, err), (b"", b""))
        self.assertEqual(set(self.root.iterdir()), {self.path, path})

    def _reply(self, data, delay=0):
        path = self.root / "peer.sock"
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path))
            server.listen(1)
            server.settimeout(1)

            def fake():
                conn, _ = server.accept()
                with conn:
                    conn.recv(4096)
                    if delay:
                        time.sleep(delay)
                    else:
                        conn.sendall(data)

            thread = threading.Thread(target=fake)
            thread.start()
            t = time.monotonic()
            result = manuals.lookup(QUERY, path)
            duration = time.monotonic() - t
            thread.join(timeout=2)
            path.unlink()
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [])
        return duration

    def test_refuses_untrusted_socket_results(self):
        (row,) = manuals.Index(self.data).search(QUERY)
        for fields in (
            {"url": "https://example.org/"},
            {"url": manuals.url("json")},
            {"read": 1},
            {"title": "attribution changed"},
            {"excerpt": "<script>"},
            {"excerpt": "A" * 2201},
            {"extra": True},
        ):
            self._reply(json.dumps([dict(row, **fields)]).encode())
        for raw in (b"null", b"x", b"[" * 2000, b"x" * (manuals.MAX_REPLY + 1)):
            self._reply(raw)

    def test_timeout(self):
        self.assertLess(self._reply(b"", delay=0.75), 0.65)


if __name__ == "__main__":
    unittest.main()
