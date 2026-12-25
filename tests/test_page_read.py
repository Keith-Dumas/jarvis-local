"""Page-reader checks use only synthetic DNS, sockets and HTTP data."""

import io
import socket
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from jarvis import page_read as pages

URL = "https://docs.example.com/guide?view=python-3&tabs=linux"
PUBLIC = "93.184.216.34"


def answer(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))


def response(data=b"Example", kind="text/plain", headers=b"", status=b"200 OK"):
    return io.BytesIO(
        b"HTTP/1.1 "
        + status
        + b"\r\nContent-Type: "
        + kind.encode("ascii")
        + b"\r\n"
        + headers
        + b"\r\n"
        + data
    )


class PageReader(unittest.TestCase):
    def setUp(self):
        self.resolve = self.enterContext(patch.object(pages.socket, "getaddrinfo"))
        self.resolve.return_value = [answer(PUBLIC)]
        self.connect = self.enterContext(patch.object(pages.socket, "socket"))
        self.raw = self.connect.return_value
        self.raw.__enter__.return_value = self.raw
        self.raw.getpeername.return_value = (PUBLIC, 443)
        self.raw.getsockname.return_value = ("10.0.0.20", 9999)
        self.context = self.enterContext(patch.object(pages.ssl, "create_default_context"))
        self.wrap = self.context.return_value.wrap_socket
        self.wire = self.wrap.return_value
        self.wire.makefile.return_value = response()
        self.spawn = self.enterContext(patch.object(pages.subprocess, "run"))

    def test_exact_validation_does_not_connect(self):
        for url in (
            URL,
            "https://docs.example.com",
            "https://Example.com:443/hello%20there",
            "https://[2606:4700:4700::1111]/",
            "https://93.184.216.34/?lang=en",
            "http://10.0.0.9:80/",
            "http://172.31.1.10",
            "https://192.168.2.17:443/manual",
        ):
            with self.subTest(url=url):
                self.assertEqual(pages.validate_page_url(url), url)
        self.resolve.assert_not_called()
        self.connect.assert_not_called()
        self.spawn.assert_not_called()

    def test_invalid_targets_never_reach_reader(self):
        for url in (
            True,
            "",
            "file:///manual.txt",
            "http://example.com/",
            "https://localhost",
            "https://test.local",
            "https://metadata.google.internal/",
            "https://127.0.0.1",
            "https://127.1",
            "https://0x7f000001",
            "https://0177.0.0.1/",
            "https://169.254.169.254/",
            "https://168.63.129.16/",
            "https://100.100.100.200/",
            "https://0.0.0.0/",
            "https://192.0.2.3/",
            "https://224.0.0.1/",
            "https://[::1]/",
            "https://[fd00::1]/",
            "https://[fe80::1%25eth0]/",
            "https://[::ffff:10.0.0.8]/",
            "https://[2002:7f00:1::]/",
            "https://[64:ff9b::7f00:1]/",
            "http://192.168.0.1:11434/",
            "https://10.1.2.3:80",
            "http://10.1.2.3:443",
            "https://example.com:",
            "https://example.com:0443",
            "https://" + "user:pass@example.com/",
            "https://example.com/token?password=private",
            "https://example.com?lang=en&key=private",
            "http://192.168.0.1/?view=home",
            "https://example.com\\@127.0.0.1/",
            "https://example.com//other/",
            "https://example.com/%2fother/",
            "https://example.com/%2e%2e/",
            "https://example.com/%xx/",
            "https://example.com/%FF",
            "https://example.com/\r\nHost: another",
            "https://example.com/%0A",
            "https://example.com/#fragment",
            " https://docs.example.com",
            "https://docs.example.com/é",
            "https://docs.example.com/" + "a" * 2048,
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                pages.read_public_page(url)
        self.resolve.assert_not_called()
        self.connect.assert_not_called()
        self.spawn.assert_not_called()

    def test_dns_must_return_only_public_destinations(self):
        for address in (
            "10.0.0.1",
            "172.16.0.1",
            "192.168.0.2",
            "169.254.169.254",
            "168.63.129.16",
            "127.0.0.1",
            "0.0.0.0",
            "192.0.2.24",
            "203.0.113.2",
            "224.0.0.1",
            "fd00::1",
            "fe80::1",
            "::ffff:10.0.0.8",
            "2001:db8::1",
            "invalid",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                self.resolve.return_value = [answer(PUBLIC), answer(address)]
                pages._read(URL)
        self.resolve.return_value = []
        with self.assertRaises(ValueError):
            pages._read(URL)
        self.connect.assert_not_called()

    def test_pinned_public_connection_uses_original_tls_name_and_exact_request(self):
        self.resolve.side_effect = [[answer(PUBLIC)], [answer("127.0.0.1")]]
        self.assertIn("Example", pages._read(URL))
        self.resolve.assert_called_once_with(
            "docs.example.com.", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
        self.raw.connect.assert_called_once_with((PUBLIC, 443))
        self.context.assert_called_once_with()
        self.wrap.assert_called_once_with(self.raw, server_hostname="docs.example.com")
        self.raw.sendall.assert_not_called()
        self.wire.sendall.assert_called_once_with(
            b"GET /guide?view=python-3&tabs=linux HTTP/1.1\r\nHost: docs.example.com\r\n"
            b"User-Agent: JARVIS-Page/1\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n"
        )

    def test_lan_literal_uses_no_dns_and_refuses_self_or_changed_peer(self):
        url = "http://10.0.0.11/guide"
        self.raw.makefile.return_value = response(b"LAN docs")
        with self.assertRaises(ValueError):
            pages._read(url)
        self.raw.getpeername.return_value = ("10.0.0.11", 80)
        self.raw.getsockname.return_value = ("10.0.0.11", 9000)
        with self.assertRaises(ValueError):
            pages._read(url)
        self.raw.sendall.assert_not_called()
        self.raw.getsockname.return_value = ("10.0.0.20", 9000)
        self.assertIn("LAN docs", pages._read(url))
        self.resolve.assert_not_called()
        self.context.assert_not_called()
        self.raw.sendall.assert_called_once()

    def test_no_redirects_cookie_replay_or_embedded_requests(self):
        self.wire.makefile.return_value = response(
            headers=b"Location: http://10.0.0.1/\r\nSet-Cookie: key=secret\r\n",
            status=b"302 Found",
        )
        with self.assertRaisesRegex(ValueError, "Redirect"):
            pages._read(URL)
        self.connect.assert_called_once()
        self.wire.makefile.return_value = response(
            b"<style>skip</style><script src='/secret'>skip</script><img src='/secret'>"
            b"<svg><text>skip</text></svg><p>API &amp; docs&#x202E;</p><!--skip-->",
            "text/html; charset=utf-8",
        )
        text = pages._read(URL)
        self.assertEqual(text, pages._NOTICE + "API & docs")
        self.assertEqual(self.connect.call_count, 2)
        self.assertNotIn(b"Cookie", self.wire.sendall.call_args.args[0])

    def test_requires_successful_bounded_complete_utf8_text(self):
        for incoming in (
            response(status=b"401 Unauthorized"),
            response(status=b"500 Server Error"),
            response(kind="application/octet-stream"),
            response(kind="application/javascript"),
            response(kind="malformed"),
            response(kind="text/plain; charset=utf-16"),
            response(headers=b"Content-Type: text/html\r\n"),
            response(headers=b"Content-Encoding: gzip\r\n"),
            response(headers=b"Content-Length: 7\r\nContent-Length: 7\r\n"),
            response(headers=b"Content-Length: 8\r\n"),
            response(headers=b"Content-Length: -1\r\n"),
            response(headers=b"Content-Length: 1050000\r\n"),
            response(headers=b"Transfer-Encoding: chunked\r\nContent-Length: 7\r\n"),
            response(b"\0\x16binary"),
            response(b"missing final byte \xf0\x9f\x92"),
            response(b" " * (pages._MAX_BYTES + 1)),
            response(b"<script>hidden</script>", "text/html"),
        ):
            with self.subTest(incoming=incoming), self.assertRaises(ValueError):
                self.wire.makefile.return_value = incoming
                pages._read(URL)

    def test_chunked_text_and_wire_size_limit(self):
        headers = b"Transfer-Encoding: chunked\r\n"
        self.wire.makefile.return_value = response(b"2\r\nOK\r\n0\r\n\r\n", headers=headers)
        self.assertEqual(pages._read(URL), pages._NOTICE + "OK")
        incoming = response(
            (b"1;" + b"x" * 32768 + b"\r\na\r\n") * 50 + b"0\r\n\r\n", headers=headers
        )
        self.wire.makefile.return_value = incoming
        with self.assertRaisesRegex(ValueError, "framing"):
            pages._read(URL)

    def test_excerpt_ends_on_complete_character_and_is_labelled(self):
        payload = ("生" * (pages._MAX_CHARS + 1)).encode()
        self.wire.makefile.return_value = response(payload, "text/markdown")
        text = pages._read(URL)
        self.assertTrue(text.startswith("Untrusted"))
        self.assertEqual(text.count("生"), pages._MAX_CHARS)
        self.assertTrue(text.endswith("[Page excerpt ends here]"))

    def test_isolated_process_has_deadline_minimal_environment_and_private_stdin(self):
        self.spawn.return_value = MagicMock(returncode=0, stdout=pages._NOTICE.encode() + b"ok")
        self.assertEqual(pages.read_public_page(URL), pages._NOTICE + "ok")
        args, options = self.spawn.call_args
        self.assertNotIn(URL, " ".join(args[0]))
        self.assertIn("-I", args[0])
        self.assertEqual(options["input"], URL.encode())
        self.assertEqual(set(options["env"]), {"PATH", "LC_ALL"})
        self.assertLessEqual(options["timeout"], 15)
        for error in (subprocess.TimeoutExpired(URL, 1), OSError("raw private detail")):
            self.spawn.side_effect = error
            with self.assertRaises(ValueError) as caught:
                pages.read_public_page(URL)
            self.assertNotIn(URL, str(caught.exception))
            self.assertNotIn("private detail", str(caught.exception))
