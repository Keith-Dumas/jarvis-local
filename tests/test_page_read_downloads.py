"""Manual and automatic readers only accept ordinary page responses."""

import gzip
import unittest
from unittest.mock import patch

import test_page_read
from test_page_read import response

from jarvis import page_read as pages
from jarvis import web_search

SITE = "https://docs.python.org"
LAN = "http://192.168.0.25"


class NoDownloads(unittest.TestCase):
    def setUp(self):
        test_page_read.PageReader.setUp(self)

    def test_known_files_stopped_before_dns_and_excluded_from_citations(self):
        for suffix in (
            "/archive.tar.gz",
            "/archive.%37z",
            "/archive.ZIP#intro",
            "/archive.tgz/",
            "/setup.EXE",
            "/installer.MSI",
            "/tools.sh",
            "/report.pdf?x=1",
            "/report?format=pdf",
            "/movie.webm",
            "/preview.MP4",
            "/photo.avif",
            "/image.png",
            "/download.php?id=123",
            "/download/567",
            "/releases/download/1.0/assets",
            "/documents?d%6fwnload=true",
            "/doc?file=report%2Epdf",
            "/doc?dl=1",
            "/doc?response-content-disposition=attachment",
        ):
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValueError):
                    pages._read_research(SITE + suffix)
                self.assertFalse(web_search.safe_url(SITE + suffix))
        for site in (SITE, LAN):
            with self.assertRaises(ValueError):
                pages._read(site + "/apps.zip")
        self.resolve.assert_not_called()
        self.connect.assert_not_called()

    def test_articles_pages_and_lan_approvals_still_work(self):
        for path in (
            "/downloads/",
            "/docs/download",
            "/download/linux",
            "/help/install.zip.html",
            "/guide.pdf/overview",
            "/robots.txt",
            "/manual.md",
            "/?q=installer.zip",
            "/?q=download+PDF",
            "/?download=0",
            "/?format=html",
        ):
            with self.subTest(path=path):
                self.assertEqual(pages._research_url(SITE + path), SITE + path)
        self.assertEqual(pages.validate_page_url(LAN + "/manual"), LAN + "/manual")
        self.assertFalse(web_search.safe_url(LAN + "/manual"))
        for reader in (pages._read, pages._read_research):
            self.wire.makefile.return_value = response(
                b"Website", "text/html", b"Content-Disposition: InLine\r\n"
            )
            self.assertIn("Website", reader(SITE))

    def test_redirect_target_checked_before_next_connection(self):
        for target in (b"/file.pdf", b"/?download=true", b"/archive.zip"):
            self.wire.makefile.return_value = response(
                status=b"302 Found", headers=b"Location: " + target + b"\r\n"
            )
            self.connect.reset_mock()
            with self.assertRaises(ValueError):
                pages._read_research(SITE)
            self.connect.assert_called_once()

    def test_attachments_and_non_pages_receive_no_body_read(self):
        for reader in (pages._read, pages._read_research):
            for kind, extra in (
                ("text/html", b"Content-Disposition: attachment\r\n"),
                ("text/plain", b'Content-Disposition: inline; filename="data.txt"\r\n'),
                ("text/plain", b"Content-Disposition: inline; filename*=UTF-8''a.txt\r\n"),
                (
                    "text/html",
                    b"Content-Disposition: inline\r\nContent-Disposition: attachment\r\n",
                ),
                ("application/octet-stream", b""),
                ("image/png", b""),
                ("application/pdf", b""),
            ):
                self.wire.makefile.return_value = response(kind=kind, headers=extra)
                with (
                    self.subTest(kind=kind, extra=extra, reader=reader),
                    patch.object(
                        pages._LimitedStream,
                        "read",
                        side_effect=AssertionError("unexpected body read"),
                    ),
                    self.assertRaises(ValueError),
                ):
                    reader(SITE)

    def test_mislabelled_binary_including_compressed_data_rejected(self):
        for reader in (pages._read, pages._read_research):
            for payload in (b"GIF89a", b"%PDF-1.4", b"PK\x03\x04stuff", b"\x7fELF", b"\x00abc"):
                self.wire.makefile.return_value = response(payload)
                with self.assertRaises(ValueError):
                    reader(SITE)
        self.wire.makefile.return_value = response(
            gzip.compress(b"%PDF-1.4"), headers=b"Content-Encoding: gzip\r\n"
        )
        with self.assertRaises(ValueError):
            pages._read_research(SITE)
