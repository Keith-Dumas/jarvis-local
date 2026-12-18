"""OpenAI lead transport tests use fictional credentials and simulated HTTPS only."""

import json
import socket
import ssl
import threading
import time
import unittest
from unittest.mock import patch

from jarvis import openai_lead as cloud
from jarvis.streaming import Cancelled

KEY = "sk-" + "synthetic" * 4
MODEL = cloud.MODELS[0]


def message(text="Confirmed", **options):
    obj = dict(
        type="message",
        role="assistant",
        status="completed",
        content=[dict(type="output_text", text=text)],
    )
    obj.update(options)
    return obj


def reply(**options):
    result = dict(
        status="completed",
        output=[message()],
        usage=dict(input_tokens=23, output_tokens=33),
    )
    result.update(options)
    return result


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS")))
        self.https = self.enterContext(patch.object(cloud.http.client, "HTTPSConnection"))
        self.client = self.https.return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps(reply()).encode()
        self.session = cloud.Session()
        self.addCleanup(self.session.forget)
        self.cancel = threading.Event()
        self.token = self.session.connect(KEY)["session"]

    def ask(self, **options):
        params = dict(
            session=self.token,
            model=MODEL,
            instructions="Check the answer.",
            prompt="Review this example.",
            planning=False,
            cancel=self.cancel,
            deadline=time.monotonic() + 10,
        )
        params.update(options)
        return self.session.ask(**params)

    def test_session_is_local_temporary_and_revocable(self):
        current = self.session.status()
        self.assertTrue(current["configured"])
        self.assertEqual(current["models"], list(cloud.MODELS))
        self.assertNotIn(KEY, json.dumps(current))
        self.assertNotIn(KEY, repr(self.session))
        self.assertLessEqual(current["expires_in_s"], 3600)
        self.assertGreater(current["expires_in_s"], 3595)
        before = self.token
        self.token = self.session.connect(KEY)["session"]
        self.assertNotEqual(before, self.token)
        self.session._clear(before)  # A late expiry timer cannot clear a new grant.
        self.session.check(self.token, MODEL, "Example")
        with self.assertRaisesRegex(ValueError, "expired"):
            self.ask(session=before)
        status = self.session.forget()
        self.assertEqual(
            status, dict(configured=False, models=list(cloud.MODELS), session=None, expires_in_s=0)
        )
        with self.assertRaisesRegex(ValueError, "expired"):
            self.ask()
        self.https.assert_not_called()

    def test_expiry_survives_sleep_and_clock_changes(self):
        for field in ("_until", "_wall"):
            self.token = self.session.connect(KEY)["session"]
            setattr(self.session, field, 0)
            with self.assertRaisesRegex(ValueError, "expired"):
                self.ask()
            self.assertIsNone(self.session._key)
            self.assertIsNone(self.session.status()["session"])
        self.https.assert_not_called()

    def test_timer_clears_key_without_a_poll(self):
        with patch.object(cloud, "_LIFETIME", 0.1):
            self.session.connect(KEY)
            timer = self.session._timer
            if timer is not None:
                timer.join(1)
            self.assertIsNone(self.session._key)
            self.assertIsNone(self.session._timer)

    def test_bad_key_or_model_never_connects(self):
        for key in (None, 1, "", "unused", KEY + "\n", KEY + "\r\nX-Spoof: 1", KEY * 30):
            with self.assertRaises(ValueError) as caught:
                self.session.connect(key)
            self.assertNotIn(KEY, str(caught.exception))
        for model in (None, {}, "gpt-unknown", "https://elsewhere.invalid"):
            with self.assertRaises(ValueError):
                self.ask(model=model)
        self.https.assert_not_called()

    def test_block_common_pasted_credentials_before_connecting(self):
        for text in (
            KEY,
            "Here is " + KEY,
            "sk-proj-" + "z" * 30,
            "ghp_" + "r" * 32,
            "Bearer " + "x" * 18,
            "https://someone:" + "example@example.invalid/",
            "-----BEGIN " + "PRIVATE KEY-----",
            "OPENAI_API_KEY=" + "z" * 15,
            json.dumps(dict(password="example")),
            json.dumps(json.dumps(dict(access_token="example"))),
        ):
            with self.assertRaises(ValueError) as caught:
                cloud.reject_credentials(text)
            self.assertNotIn(text, str(caught.exception))
            with self.assertRaises(ValueError):
                self.ask(prompt=text)
        for text in ("prefix" + KEY, "task " + self.token):
            with self.assertRaises(ValueError):
                self.ask(prompt=text)
        cloud.reject_credentials("How do I protect an API key or password?")
        cloud.reject_credentials("Help improve this long task-" + "assignment-description.")
        self.https.assert_not_called()

    def test_one_post_per_call_no_tools_no_shared_context(self):
        for model, planning, cap in ((MODEL, True, 512), (cloud.MODELS[1], False, 2048)):
            self.https.reset_mock()
            result = self.ask(model=model, planning=planning)
            self.assertEqual(result, dict(answer="Confirmed", input_tokens=23, generated_tokens=33))
            self.https.assert_called_once()
            self.assertEqual(self.https.call_args.args, ("api.openai.com",))
            context = self.https.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertIsNone(context.keylog_filename)
            self.assertFalse(self.client.auto_open)
            self.client.connect.assert_called_once()
            self.client.request.assert_called_once()
            method, url, body, headers = self.client.request.call_args.args
            self.assertEqual((method, url), ("POST", "/v1/responses"))
            self.assertEqual(headers["Authorization"], "Bearer " + KEY)
            self.assertEqual(
                json.loads(body),
                dict(
                    model=model,
                    instructions="Check the answer.",
                    input="Review this example.",
                    max_output_tokens=cap,
                    store=False,
                    reasoning=dict(effort="low"),
                ),
            )
            self.response.read.assert_called_once_with(cloud._MAX_RESPONSE + 1)
            self.client.close.assert_called_once()

    def test_output_only_final_text_and_valid_counts(self):
        self.response.read.return_value = json.dumps(
            reply(
                output=[
                    dict(type="reasoning", summary=[KEY]),
                    message("Do not show", phase="commentary"),
                    message(
                        phase="final_answer",
                        content=[
                            dict(type="output_text", text="Con"),
                            dict(type="output_text", text="firmed."),
                        ],
                    ),
                ],
                usage=dict(input_tokens=True, output_tokens=-1),
            )
        ).encode()
        self.assertEqual(
            self.ask(), dict(answer="Confirmed.", input_tokens=None, generated_tokens=None)
        )

    def test_untrusted_http_errors_are_redacted_without_retry(self):
        for status in (301, 307, 400, 401, 403, 429, 500):
            self.response.status = status
            self.https.reset_mock()
            with self.assertRaises(ValueError) as caught:
                self.ask()
            self.assertNotIn(KEY, str(caught.exception))
            self.https.assert_called_once()
            self.client.request.assert_called_once()
            self.response.read.assert_not_called()
            self.client.close.assert_called_once()
        self.client.request.side_effect = OSError(KEY)
        with self.assertRaisesRegex(ValueError, "connection") as caught:
            self.ask()
        self.assertNotIn(KEY, str(caught.exception))

    def test_reject_partial_tool_and_secret_echoes(self):
        for data in (
            [],
            {},
            reply(status="incomplete"),
            reply(error=dict(message=KEY)),
            reply(incomplete_details=dict(reason="max_output_tokens")),
            reply(output=[message(), dict(type="function_call", name="lookup")]),
            reply(output=[message(role="user")]),
            reply(output=[message(status="in_progress")]),
            reply(output=[message(content=[dict(type="refusal", refusal=KEY)])]),
            reply(output=[message(KEY)]),
            reply(output=[message(self.token)]),
            reply(output=[message(" ")]),
            reply(output=[message("\ud800")]),
            reply(output=[message("x" * 32769)]),
        ):
            self.response.read.return_value = json.dumps(data).encode()
            with self.assertRaises(ValueError) as caught:
                self.ask()
            self.assertNotIn(KEY, str(caught.exception))

    def test_wire_limits_and_invalid_json(self):
        with self.assertRaisesRegex(ValueError, "Shorten"):
            self.ask(prompt="🌻" * 65536)
        self.https.assert_not_called()
        for raw in (
            b"[]",
            b"{",
            b"\xff",
            b" " * cloud._MAX_RESPONSE + json.dumps(reply()).encode(),
        ):
            self.response.read.return_value = raw
            with self.assertRaises(ValueError):
                self.ask()

    def test_expired_tasks_never_connect_or_send(self):
        with self.assertRaises(Cancelled):
            self.ask(deadline=time.monotonic() - 1)
        self.cancel.set()
        with self.assertRaises(Cancelled):
            self.ask()
        self.https.assert_not_called()

    def test_rotate_during_connection_cannot_transfer_an_approved_task(self):
        self.client.connect.side_effect = lambda: self.session.connect(KEY)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.ask()
        self.client.request.assert_not_called()

    def test_deadline_during_stalled_connect_never_posts_late(self):
        started, release, closed = threading.Event(), threading.Event(), threading.Event()

        def blocked():
            started.set()
            release.wait(3)

        self.client.connect.side_effect = blocked
        self.client.close.side_effect = closed.set
        try:
            with self.assertRaises(Cancelled):
                self.ask(deadline=time.monotonic() + 0.3)
            self.assertTrue(started.is_set())
            with self.assertRaisesRegex(ValueError, "closing"):
                self.ask()
        finally:
            release.set()
        self.assertTrue(closed.wait(2))
        self.client.request.assert_not_called()

    def test_cancellation_aborts_blocked_response_without_replay(self):
        aborted = threading.Event()
        self.client.sock.shutdown.side_effect = lambda _: aborted.set()

        def blocked(limit):
            self.cancel.set()
            aborted.wait(2)
            return self.response.read.return_value

        self.response.read.side_effect = blocked
        with self.assertRaises(Cancelled):
            self.ask()
        self.assertTrue(aborted.is_set())
        self.client.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        self.client.request.assert_called_once()
