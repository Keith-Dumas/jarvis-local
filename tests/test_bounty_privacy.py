"""Offline privacy checks using only synthetic report fragments."""

import json
import unittest
from unittest.mock import patch

from jarvis.bounty_privacy import MASK, markdown, redact


class ReportPrivacyTests(unittest.TestCase):
    def filtered(self, text, *hidden):
        result = redact(text)
        self.assertIn(MASK, result)
        self.assertEqual(result, redact(result))
        for secret in hidden:
            self.assertNotIn(secret, result)
        return result

    def test_plain_prose_and_normal_links_survive(self):
        for text in (
            "",
            "Problem in settings\nThe token field disappears when I reopen the dialog.",
            "Authorization request failed. Cookies and passwords were not recorded.",
            "https://docs.example.test/policy, revision 3.2",
            "An ordinary tag #feedback and an @mention.\nRésumé — 東京",
        ):
            self.assertEqual(redact(text), text)

    def test_mixed_headers_and_continuation(self):
        text = (
            "HTTP log\r\nAuthorization: Basic private-value\r\n"
            "coOKie: a=first; other=second\r\n"
            "Set-Cookie: id=third; HttpOnly\r\n"
            "Proxy-Authorization: Digest\r\n  user=fourth\r\n"
            "Authorization:\r\n  fifth\r\nAccept: text/plain"
        )
        masked = self.filtered(text, "private-value", "first", "second", "third", "fourth", "fifth")
        self.assertTrue(masked.startswith("HTTP log\r\n"))
        self.assertTrue(masked.endswith("Accept: text/plain"))
        self.assertEqual(masked.count(MASK), 5)

    def test_mixed_quoted_and_unquoted_assignments(self):
        for name in (
            "X-API-Key",
            "api key",
            "apiKey",
            "accessToken",
            "AUTH_TOKEN",
            "client-secret",
            "PASSWORD",
            "passwd",
            "pwd",
            "secret_key",
            "refresh_token",
            "sessionid",
            "CUSTOM_SERVICE_API_KEY",
            "aws_secret_access_key",
            "private_key",
            "X-CSRF-token",
        ):
            with self.subTest(key=name):
                masked = self.filtered(
                    f"prefix {name}=hidden; {name}: 'two words' end", "hidden", "two words"
                )
                self.assertTrue(masked.startswith("prefix"))
                self.assertTrue(masked.endswith(" end"))
        self.filtered('Truncated token = "no closing delimiter', "no closing delimiter")
        self.filtered("received bearer abc.def.ghi", "abc.def.ghi")

    def test_json_values_with_escaped_quotes_are_redacted(self):
        data = {
            "Authorization": 'Basic example "quoted" data',
            "Password": 'a "quote" and a \\ backslash',
            "Cookie": "first=alpha; key=bravo",
            "result": "error 400",
        }
        masked = self.filtered(json.dumps(data), "quoted", "backslash", "alpha", "bravo")
        self.assertEqual(json.loads(masked), {**dict.fromkeys(data, MASK), "result": "error 400"})

    def test_url_credential_query_and_fragment(self):
        for prefix in ("https://", "ftp://", "//"):
            masked = self.filtered(
                f"See {prefix}reader:s%20e@site.example.test/help?id=123&extra=456#private end",
                "reader",
                "s%20e",
                "123",
                "456",
                "private",
            )
            self.assertIn("site.example.test/help", masked)
            self.assertTrue(masked.endswith(" end"))
        self.filtered("GET /report/check?id=private HTTP/1.1", "private")
        self.filtered("www.example.test/path#private", "private")
        self.filtered("example.test?x=secret-detail", "secret-detail")
        self.filtered("https://x.test/r?x=one#two", "one", "two")

    def test_quoted_url_with_apostrophes_preserves_surrounding_punctuation(self):
        text = "See 'https://" + "reader:pa'ss@site.example.test/help?x=pa'ss', then retry."
        self.assertEqual(
            self.filtered(text, "reader", "pa'ss"),
            f"See 'https://{MASK}@site.example.test/help?{MASK}', then retry.",
        )
        self.assertEqual(redact("Check owner/repo?"), "Check owner/repo?")

    def test_api_markers_and_contact_details(self):
        for prefix in (
            "sk-",
            "sk-ant-",
            "sk-proj-",
            "sk_live_",
            "rk_test_",
            "github_pat_",
            "ghp_",
            "glpat-",
            "xoxb-",
            "hf_",
            "AKIA",
            "AIza",
        ):
            token = prefix + ("a" * 24)
            self.filtered("trace " + token, token)
        self.filtered("eyJheader.eyJdetails.signature", "eyJdetails", "signature")
        masked = self.filtered(
            "Contact first.last+qa@sub.example.test, cc manager@example.org",
            "first.last",
            "manager",
            "sub.example.test",
        )
        self.assertEqual(masked, f"Contact {MASK}, cc {MASK}")

    def test_pem_blocks_and_clipped_key_material(self):
        for kind in (
            "RSA PRIVATE KEY",
            "OPENSSH PRIVATE KEY",
            "PRIVATE KEY",
            "PGP PRIVATE KEY BLOCK",
        ):
            opening = "-----BEGIN " + kind + "-----"
            closing = "-----END " + kind + "-----"
            value = opening + "\nline-one\nline-two\n"
            result = self.filtered(
                f"Visible\n{value}{closing}\nAfter\n{value}", "line-one", "line-two"
            )
            self.assertEqual(result, f"Visible\n{MASK}\nAfter\n{MASK}")
        sample = "-----BEGIN PUBLIC KEY-----\nordinary\n-----END PUBLIC KEY-----"
        self.assertEqual(redact(sample), sample)

    def test_markdown_redacts_every_field_omits_internal_data_and_is_literal(self):
        names = (
            "title",
            "program",
            "scope",
            "contact",
            "valid_until",
            "status",
            "observed",
            "impact",
            "evidence",
            "mitigation",
        )
        record = {key: f"{key}-sample user@example.test" for key in names}
        record.update(id="INTERNAL-ID", revision="INTERNAL-REV", note="hidden")
        record["evidence"] += (
            "\r\n# malicious heading\n\n" + chr(96) * 8 + "\n~~~\n"
            "![asset](https://cdn.example.test/img)\n"
            "<img src='https://cdn.example.test/track'>\u2028## title\n\ttext"
        )
        original = dict(record)
        with patch("socket.socket", side_effect=AssertionError("network access")):
            exported = markdown(record)
        self.assertEqual(record, original)
        self.assertEqual(exported, markdown(record))
        self.assertEqual(exported.count(MASK), len(names))
        for name in names:
            self.assertIn("    " + name + "-sample", exported)
        for item in ("INTERNAL-ID", "INTERNAL-REV", "hidden", "user@example.test"):
            self.assertNotIn(item, exported)
        headings = [line for line in exported.splitlines() if line and not line.startswith("    ")]
        self.assertEqual(len(headings), len(names) + 1)
        self.assertTrue(all(line.startswith("#") for line in headings))
        self.assertIn("    # malicious heading", exported)
        self.assertIn("    ![asset]", exported)
        self.assertIn("    <img", exported)
        self.assertIn("    ## title", exported)

    def test_bounded_adversarial_fields_and_adjacent_values(self):
        for value in (
            "password='" + "\\" * 3900 + "trailing",
            "z" * 4000,
            ("x." * 1999) + "@",
            ("token=x " * 500),
            ("--.--.-." * 500),
            "test@example.org/path?x=one#part",
        ):
            self.assertEqual(redact(value), redact(redact(value)))
