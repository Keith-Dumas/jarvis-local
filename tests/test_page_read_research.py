"""Offline public research fixtures. No request ever reaches a real resolver or host."""

import gzip
import importlib.util
import socket
import subprocess
import threading
import unittest
from unittest.mock import patch

import test_page_read
from test_page_read import PUBLIC, answer, response

from jarvis import page_read as pages

URL = "https://docs.python.org/3/library/time.html?view=practical&lang=en"


def redirect(target):
    return response(
        status=b"302 Found",
        headers=b"Location: " + target.encode("ascii") + b"\r\nSet-Cookie: token=secret\r\n",
    )


class ResearchPage(unittest.TestCase):
    def setUp(self):
        test_page_read.PageReader.setUp(self)
        self.launch = self.enterContext(patch.object(pages.subprocess, "Popen"))
        self.child = self.launch.return_value.__enter__.return_value
        self.child.returncode = 0
        self.child.poll.return_value = 0
        self.child.communicate.return_value = (b"Example", None)

    def test_reserved_names_literals_traversal_or_secrets_do_not_launch(self):
        for target in (
            None,
            "",
            "file:///tmp/report",
            "http://docs.python.org/",
            "https://localhost",
            "https://host.local/",
            "https://private.lan",
            "https://metadata.google.internal/",
            "https://93.184.216.34/",
            "https://10.0.0.7/",
            "https://[2606:4700:4700::1111]/",
            "https://[::1]/",
            "https://127.0.0.1.nip.io/",
            "https://localhost.python.org/",
            "https://docs.example.net/",
            "https://example.org/",
            "https://host.test/",
            "https://xn--p1ai.python.org/",
            "https://docs.python.org:8443/",
            "https://" + "dummy:fixture@example.org/",
            "https://docs.python.org/%0aHeader",
            "https://docs.python.org//peer",
            "https://docs.python.org/%2e%2e/private",
            "https://docs.python.org/%252e%252e",
            "https://docs.python.org/%zz",
            "https://docs.python.org/%ff",
            "https://docs.python.org/%5cfoo",
            URL + "&api_key=secret",
            URL + "&x-api-key=secret",
            URL + "&session_id=secret",
            URL + "&oauth_token=secret",
            URL + "&access%5Ftoken=abcdef",
            URL + "&%70assword=secret",
            URL + "&client_secret=secret",
            URL + "#token=secret",
            URL + "&q=Bearer+secret",
            URL + "&q=ghp_abcdef123456789",
            URL + "&q=" + "a" * 43,
            "https://docs.python.org/" + "a" * 43,
            "https://docs.python.org/path/AaaABC12345-E3D44Fhij_1PFd7chU6heGk.html",
            URL + "&url=https%3A%2F%2Flocalhost",
            "https://docs.python.org/secret/abc",
            URL + "&q=mail%40domain.org",
            URL + "#" + "a" * 2048,
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                pages.read_research_page(target)
        self.launch.assert_not_called()
        self.resolve.assert_not_called()

    def test_long_public_article_names_are_not_opaque_keys(self):
        for target in (
            "https://en.wikipedia.org/wiki/Comparison_of_neural_network_simulators",
            "https://docs.python.org/An-introduction-to-building-your-first-library.html",
            "https://www.python.org/2026/Some_useful_API_reference_articles_about_dates",
        ):
            with self.subTest(target=target):
                self.assertEqual(pages._research_url(target + "#section"), target)
        self.resolve.assert_not_called()

    def test_pinned_article_with_query_no_embedded_load_or_notice(self):
        html = (
            b"<head><title>Chrome</title></head><div>sidebar</div><main>"
            b"<nav>Menubar</nav><h1>Time &amp; clocks</h1><img src='/track'>"
            b"<div hidden><div>hidden</div>internal</div><p>Real <b>content</b>.</p>"
            b"<script>fetch('/ping')</script><style>body{}</style><aside>ad</aside>"
            b"<span aria-hidden=true>secret</span><span style='display: none;'>fake</span>"
            b"<p>End&#x202e;.</p></main><footer>Footer</footer>"
        )
        self.wire.makefile.return_value = response(html, "text/html; charset=utf-8")
        self.assertEqual(
            pages._read_research(URL + "&q=greeting+world#here"),
            "Time & clocks\nReal content.\nEnd.",
        )
        self.resolve.assert_called_once_with(
            "docs.python.org.",
            443,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        self.raw.connect.assert_called_once_with((PUBLIC, 443))
        self.wrap.assert_called_once_with(self.raw, server_hostname="docs.python.org")
        self.wire.sendall.assert_called_once_with(
            b"GET /3/library/time.html?view=practical&lang=en&q=greeting+world HTTP/1.1\r\n"
            b"Host: docs.python.org\r\nUser-Agent: JARVIS-Page/1\r\n"
            b"Accept-Encoding: gzip, identity\r\nConnection: close\r\n\r\n"
        )

    def test_mixed_results_or_changed_peer_fail_before_request(self):
        for ip in ("10.1.2.3", "127.0.0.1", "169.254.169.254", "fd00::1", "2001:db8::1"):
            self.resolve.return_value = [answer(PUBLIC), answer(ip)]
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                pages._read_research(URL)
        self.connect.assert_not_called()
        self.resolve.return_value = [answer(PUBLIC)]
        self.raw.getpeername.return_value = ("127.0.0.1", 443)
        with self.assertRaises(ValueError):
            pages._read_research(URL)
        self.wrap.assert_not_called()

    def test_revalidates_redirects_without_referer_or_cookies(self):
        self.wire.makefile.side_effect = [
            redirect("/one#summary"),
            redirect("https://www.python.org:443/two?id=73"),
            response(b"Final content"),
        ]
        self.assertEqual(pages._read_research(URL), "Final content")
        self.assertEqual(
            [item.args[0] for item in self.resolve.call_args_list],
            ["docs.python.org.", "docs.python.org.", "www.python.org."],
        )
        final = self.wire.sendall.call_args.args[0]
        self.assertIn(b"GET /two?id=73 HTTP/1.1\r\nHost: www.python.org\r\n", final)
        for item in [b"Cookie", b"Referer", b"Authorization", b"token", b"docs.python.org"]:
            self.assertNotIn(item, final)

    def test_redirect_rebinding_fails_before_second_connection(self):
        self.resolve.side_effect = [[answer(PUBLIC)], [answer(PUBLIC), answer("10.0.0.1")]]
        self.wire.makefile.return_value = redirect("next")
        with self.assertRaises(ValueError):
            pages._read_research(URL)
        self.connect.assert_called_once()

    def test_bad_redirects_and_loops(self):
        for target in (
            "http://www.python.org",
            "//10.0.0.8/lan",
            "//host.local/",
            "file:///etc/passwd",
            "/?access_token=private",
            "https://guest@example.org/",
            URL + "#again",
        ):
            self.wire.makefile.return_value = redirect(target)
            self.connect.reset_mock()
            with self.subTest(target=target), self.assertRaises(ValueError):
                pages._read_research(URL)
            self.connect.assert_called_once()
        self.connect.reset_mock()
        self.wire.makefile.side_effect = [redirect("/" + str(i)) for i in range(5)]
        with self.assertRaises(ValueError):
            pages._read_research(URL)
        self.assertEqual(self.connect.call_count, 4)

    def test_late_article_and_large_complete_gzip(self):
        article = "Here is some text. " * 6000 + "Conclusion 生."
        data = "<p>" + "ads " * 60_000 + "</p><article>" + article + "</article>"
        self.wire.makefile.return_value = response(
            gzip.compress(data.encode()), "text/html", b"Content-Encoding: gzip\r\n"
        )
        self.assertEqual(pages._read_research(URL), article)
        self.wire.makefile.return_value = response(
            ("Introduction " + "生" * 300_000 + " Conclusion.").encode(), "text/markdown"
        )
        result = pages._read_research(URL)
        self.assertEqual(len(result), pages._RESEARCH_CHARS)
        self.assertTrue(result.startswith("Introduction"))
        self.assertTrue(result.endswith("Conclusion."))

    def test_fallback_and_ordinary_text_formats(self):
        for incoming, expected in (
            (response(b"<p>Text</p><div>Body</div>", "text/html"), "Text\nBody"),
            (response(b"<p class='entry-content'>Body</p>ad", "application/xhtml+xml"), "Body"),
            (response(b"\xef\xbb\xbfHello\nWorld", "text/plain"), "Hello\nWorld"),
            (response(b"caf\xe9", "text/plain; charset=windows-1252"), "café"),
            (response(b"2\r\nOK\r\n0\r\n\r\n", headers=b"Transfer-Encoding: chunked\r\n"), "OK"),
        ):
            self.wire.makefile.return_value = incoming
            self.assertEqual(pages._read_research(URL), expected)

    def test_reject_bad_or_excessive_data(self):
        encoding = b"Content-Encoding: gzip\r\n"
        for incoming in (
            response(status=b"401 Unauthorized"),
            response(kind="application/pdf"),
            response(kind="text/plain;charset=utf-16"),
            response(b"\0binary"),
            response(b"\xf0"),
            response(b"<script>not text</script>", "text/html"),
            response(headers=b"Content-Length: 12\r\n"),
            response(headers=b"Content-Length: -1\r\n"),
            response(headers=b"Content-Type: text/html\r\n"),
            response(headers=b"Transfer-Encoding: chunked\r\nContent-Length: 7\r\n"),
            response(headers=b"Content-Encoding: br\r\n"),
            response(headers=encoding),
            response(gzip.compress(b"hello")[:-1], headers=encoding),
            response(gzip.compress(b"hello") + b"junk", headers=encoding),
            response(gzip.compress(b"x" * (pages._RESEARCH_BYTES + 1)), headers=encoding),
            response(b"x" * (pages._RESEARCH_WIRE + 1)),
        ):
            self.wire.makefile.return_value = incoming
            with self.subTest(incoming=incoming), self.assertRaises(ValueError):
                pages._read_research(URL)

    def test_isolation_and_communicate_resumes_once_without_resubmitting_url(self):
        self.child.communicate.side_effect = [
            subprocess.TimeoutExpired("reader", 0.1),
            (b"Text", None),
        ]
        self.assertEqual(pages.read_research_page(URL + "#content"), "Text")
        args, kwargs = self.launch.call_args
        self.assertEqual(args[0][1:4], ["-I", "-S", "-B"])
        self.assertEqual(args[0][-1], "--research")
        self.assertNotIn(URL, " ".join(args[0]))
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(set(kwargs["env"]), {"PATH", "LC_ALL"})
        self.assertEqual(
            [call.args for call in self.child.communicate.call_args_list],
            [(URL.encode(),), (None,)],
        )
        self.child.kill.assert_not_called()

    def test_deadline_and_cancel_before_launch(self):
        stopped = threading.Event()
        stopped.set()
        for kw in ({"deadline": 0}, {"deadline": float("nan")}, {"cancel": stopped}):
            with self.assertRaises(ValueError):
                pages.read_research_page(URL, **kw)
        self.launch.assert_not_called()

    def test_deadline_and_cancellation_terminate_child(self):
        self.child.poll.return_value = None
        self.child.communicate.side_effect = subprocess.TimeoutExpired("reader", 0.1)
        with patch.object(pages.time, "monotonic", side_effect=[1, 1, 1, 1.1]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                pages.read_research_page(URL, deadline=1.05)
        self.assertAlmostEqual(self.child.communicate.call_args.kwargs["timeout"], 0.05)
        self.child.kill.assert_called_once()
        stopped = threading.Event()

        def slow(*args, **kwargs):
            stopped.set()
            raise subprocess.TimeoutExpired("reader", 0.1)

        self.child.communicate.side_effect = slow
        with self.assertRaisesRegex(ValueError, "stopped"):
            pages.read_research_page(URL, cancel=stopped)
        self.assertEqual(self.child.kill.call_count, 2)

    def test_no_sensitive_errors_or_partial_result(self):
        for code, data in ((2, URL.encode()), (0, b"\xfe"), (0, b""), (0, b"x" * 200_001)):
            self.child.returncode = code
            self.child.communicate.return_value = (data, None)
            with self.assertRaises(ValueError) as caught:
                pages.read_research_page(URL)
            self.assertNotIn(URL, str(caught.exception))
        self.launch.side_effect = OSError(URL)
        with self.assertRaises(ValueError) as caught:
            pages.read_research_page(URL)
        self.assertNotIn(URL, str(caught.exception))

    def test_file_path_import_independent_of_package(self):
        spec = importlib.util.spec_from_file_location("standalone_page_reader", pages.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.read_research_page(URL), "Example")
