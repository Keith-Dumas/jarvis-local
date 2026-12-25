"""Check the common request decoder before any app or tool dispatch."""

import io
import unittest
from email.message import Message
from types import SimpleNamespace

from jarvis.web import Handler


class RequestIntegrity(unittest.TestCase):
    def decode(self, raw, length=None, extra=()):
        headers = Message()
        headers["Content-Length"] = str(len(raw)) if length is None else length
        headers["Content-Type"] = "application/json; charset=utf-8"
        for key, value in extra:
            headers[key] = value
        return Handler._body(SimpleNamespace(headers=headers, rfile=io.BytesIO(raw)))

    def test_normal_nested_json_including_unicode(self):
        self.assertEqual(
            self.decode('{"pcs":{"one":"α"},"value":1.5}'.encode()),
            {"pcs": {"one": "α"}, "value": 1.5},
        )

    def test_ambiguous_or_incomplete_request_rejected_before_use(self):
        for raw in (
            b'{"id":1,"id":2}',
            b'{"pcs":{"one":1,"one":2}}',
            b'{"v":NaN}',
            b'{"v":-Infinity}',
            b'{"v":1e9999}',
            b"[" * 1100 + b"]" * 1100,
            b"\x80",
        ):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.decode(raw)
        for length in ("2_0", "+2", "3", "0", "-1"):
            with self.assertRaises(ValueError):
                self.decode(b"{}", length)
        for name, value in [
            ("Content-Type", "application/json"),
            ("Content-Length", "2"),
            ("Transfer-Encoding", ""),
        ]:
            with self.assertRaises(ValueError):
                self.decode(b"{}", extra=[(name, value)])
