"""Offline Codex subscription protocol checks. All identities and turns are fictional."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis import codex_lead as lead
from jarvis.streaming import Cancelled

# Stand-in for the CLI's newline protocol. Never invokes Codex or opens the network.
_PROCESS = """
import json, sys, time
with open(sys.argv[1], 'a') as transcript:
    for row in json.loads(sys.argv[2]):
        for _ in range(row[0]):
            request = sys.stdin.readline()
            if not request:
                sys.exit(1)
            transcript.write(request)
            transcript.flush()
        print(row[1],flush=True)
    time.sleep(60)
"""


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        home = Path(directory)
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.auth = home / ".codex/auth.json"
        self.auth.parent.mkdir()
        self.auth.touch(mode=0o600)
        self.fake = home / "fake-codex"
        self.fake.touch(mode=0o700)
        self.enterContext(patch.object(lead, "_binary", return_value=self.fake))
        self.log = home / "synthetic.log"
        self.spawn = self.enterContext(patch.object(lead, "_spawn", side_effect=self.process))
        self.account = dict(
            userId="private-user",
            account=dict(type="chatgpt", planType="pro", email="private-email"),
        )
        self.window = dict(
            primary={"usedPercent": 12},
            secondary={"usedPercent": 21},
            credits={"balance": "0", "hasCredits": False, "unlimited": False},
        )
        self.limits = dict(
            ordinaryUsageAllowed=True,
            accountId="private-organization",
            rateLimits=self.window,
            rateLimitsByLimitId={"codex": self.window},
        )
        self.thread = dict(
            thread=dict(id="abc", ephemeral=True, environments=[]),
            isolatedDynamicTools=True,
            modelProvider="openai",
            approvalPolicy="never",
            serviceTier=None,
            sandbox={"type": "readOnly", "networkAccess": False},
            instructionSources=[],
        )
        self.events = [
            self.notify(
                "item/completed",
                item=dict(type="agentMessage", phase="commentary", text="Private draft"),
            ),
            self.notify("item/completed", item=dict(type="reasoning", text="Private notes")),
            self.notify(
                "item/completed",
                item=dict(type="agentMessage", phase="final_answer", text="Verified"),
            ),
            self.notify(
                "thread/tokenUsage/updated",
                tokenUsage=dict(total=dict(inputTokens=456, outputTokens=40)),
            ),
            self.notify("turn/completed", turn=dict(id="turn", status="completed")),
        ]
        self.cancel = threading.Event()
        self.login = "Logged in using ChatGPT"
        self.children = []

    @staticmethod
    def notify(method, **kwargs):
        return json.dumps(dict(method=method, params=dict(threadId="abc", turnId="turn", **kwargs)))

    def process(self, fds, login):
        if login:
            code = ["import sys;print(sys.argv[1])", self.login]
        else:
            data = [
                (1, json.dumps(dict(id=1, result={}))),
                (2, json.dumps(dict(method="account/updated", params={}))),
                (0, json.dumps(dict(id=2, result=self.account))),
                (1, json.dumps(dict(id=3, result=self.limits))),
                (1, json.dumps(dict(id=4, result=self.thread))),
                (1, json.dumps(dict(id=5, result=dict(turn=dict(id="turn"))))),
                *((0, event) for event in self.events),
            ]
            code = [_PROCESS, str(self.log), json.dumps(data)]
        process = subprocess.Popen(
            [sys.executable, "-I", "-c", *code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            bufsize=0,
        )
        self.children.append(process)
        return process

    def requests(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def authorize(self):
        info = lead.status(account=True)
        self.assertTrue(info["available"], info)
        self.assertNotIn("private", json.dumps(info))
        self.assertNotIn("turn/start", [r["method"] for r in self.requests()])
        return info["identity"]

    def ask(self, identity, **updates):
        options = dict(
            prompt="Sensitive synthetic task",
            instructions="Review this.",
            planning=False,
            deadline=time.monotonic() + 5,
            cancel=self.cancel,
            identity=identity,
        )
        return lead.ask(**{**options, **updates})

    def test_status_local_only_and_login_failure_no_fallback(self):
        self.assertEqual(lead.status(), dict(available=True, reason=""))
        self.login = "Logged in using an API key private-login"
        status = lead.status(account=True)
        self.assertFalse(status["available"])
        self.assertNotIn("private", str(status))
        self.assertFalse(self.log.exists())
        self.assertEqual(len(self.children), 2)

    def test_signed_in_turn_attests_isolation_and_skips_commentary(self):
        identity = self.authorize()
        answer = self.ask(identity)
        self.assertEqual(answer, dict(answer="Verified", input_tokens=456, generated_tokens=40))
        requests = self.requests()
        self.assertEqual([r["method"] for r in requests].count("account/rateLimits/read"), 2)
        self.assertEqual([r["method"] for r in requests].count("turn/start"), 1)
        self.assertNotIn("Sensitive", json.dumps(requests[:-1]))
        self.assertNotIn(identity, json.dumps(requests))
        self.assertNotIn("private", json.dumps(requests))
        self.assertEqual(
            requests[-1]["params"]["input"], [dict(type="text", text="Sensitive synthetic task")]
        )
        self.assertEqual(requests[-1]["params"]["environments"], [])
        init = requests[-2]["params"]
        for flag in ("ephemeral", "isolatedDynamicTools"):
            self.assertIs(init[flag], True)
        self.assertEqual(init["approvalPolicy"], "never")
        self.assertEqual(init["sandbox"], "read-only")
        self.assertEqual(init["modelProvider"], "openai")
        self.assertIs(init["allowProviderModelFallback"], False)
        self.assertFalse(init["dynamicTools"] or init["environments"])
        self.assertTrue(all(c.poll() is not None for c in self.children))

    def test_switches_metering_and_access_cannot_release_prompt(self):
        identity = self.authorize()
        for state, delta in (
            (self.account, dict(userId="other")),
            (self.account, dict(account={"type": "apiKey"})),
            (self.account, dict(account={"type": "chatgpt", "planType": "business"})),
            (self.limits, dict(accountId="changed")),
            (self.limits, dict(ordinaryUsageAllowed=False)),
            (self.limits, dict(ordinaryUsageAllowed=None)),
            (self.limits, dict(rateLimitsByLimitId=None)),
            (self.window, dict(primary=None)),
            (self.window, dict(primary=dict(usedPercent=100))),
            (self.window, dict(secondary=dict(usedPercent=100))),
            (self.window, dict(rateLimitReachedType="hardLimit")),
            (self.window, dict(spendControlReached=True)),
            (self.window, dict(credits=None)),
            (self.window["credits"], dict(hasCredits=True)),
            (self.window["credits"], dict(unlimited=True)),
            (self.window["credits"], dict(balance="2.00")),
        ):
            with self.subTest(delta=delta), patch.dict(state, delta):
                with self.assertRaises(ValueError) as failure:
                    self.ask(identity)
                self.assertNotIn("private", str(failure.exception))
        self.assertNotIn("Sensitive", self.log.read_text())

    def test_missing_older_or_unsafe_isolation_never_sends_task(self):
        identity = self.authorize()
        for delta in (
            dict(isolatedDynamicTools=False),
            dict(serviceTier="priority"),
            dict(approvalPolicy="on-request"),
            dict(modelProvider="custom"),
            dict(instructionSources=["unexpected"]),
            dict(sandbox={"type": "readOnly", "networkAccess": True}),
            dict(thread=dict(self.thread["thread"], environments=["default"])),
            dict(thread=dict(self.thread["thread"], id="   ")),
            dict(thread=dict(self.thread["thread"], ephemeral=False)),
        ):
            with self.subTest(delta=delta), patch.dict(self.thread, delta):
                with self.assertRaisesRegex(ValueError, "isolation"):
                    self.ask(identity)
        self.assertNotIn("Sensitive", self.log.read_text())

    def test_malformed_partial_or_tool_output_never_returns(self):
        identity = self.authorize()
        normal = self.events
        for change in (
            ['{"method":"tool","id":42}'] + normal,
            [self.notify("item/started", item={"type": "commandExecution"})] + normal,
            [self.notify("error", error="private")],
            [self.notify("account/updated")] + normal,
            normal[:-1] + [self.notify("turn/completed", turn=dict(id="turn", status="failed"))],
            normal[:1] + normal[-1:],
            ["malformed private"],
        ):
            self.events = change
            with self.assertRaises(ValueError) as failure:
                self.ask(identity)
            self.assertNotIn("private", str(failure.exception))

    def test_unscoped_turn_never_accepts_even_matching_unscoped_events(self):
        for invalid in (None, "", "   ", True, 4, []):
            with self.subTest(turn=invalid):
                channel = Mock()
                channel.call.return_value = {"turn": {"id": invalid}}
                channel.event.side_effect = [
                    dict(
                        method="item/completed",
                        params=dict(
                            threadId="abc",
                            turnId=invalid,
                            item=dict(type="agentMessage", phase="final_answer", text="Unscoped"),
                        ),
                    ),
                    dict(
                        method="turn/completed",
                        params=dict(
                            threadId="abc",
                            turn=dict(id=invalid, status="completed"),
                        ),
                    ),
                ]
                with self.assertRaises(lead._Blocked):
                    lead._reply(channel, "abc", "Synthetic task")
                channel.event.assert_not_called()

    def test_deadline_cancel_and_oversized_input(self):
        for bad in (0, float("nan"), float("inf")):
            with self.assertRaises(Cancelled):
                self.ask("test", deadline=bad)
        self.spawn.assert_not_called()
        identity = self.authorize()
        with self.assertRaisesRegex(ValueError, "Shorten"):
            self.ask(identity, prompt="a" * 270000)
        self.assertNotIn("turn/start", self.log.read_text())
        self.events = []
        timer = threading.Timer(0.15, self.cancel.set)
        self.addCleanup(timer.cancel)
        timer.start()
        with self.assertRaises(Cancelled):
            self.ask(identity)
        self.assertTrue(all(c.poll() is not None for c in self.children))

    def test_only_private_regular_login_file_permitted(self):
        self.auth.chmod(0o644)
        self.assertFalse(lead.status()["available"])
        self.auth.unlink()
        self.auth.symlink_to(self.fake)
        self.assertFalse(lead.status()["available"])
        self.spawn.assert_not_called()

    def test_binary_pin_is_metadata_only(self):
        with lead.ExitStack() as stack:
            fd = lead._pin(stack, self.auth, login=True)
            with self.assertRaises(OSError):
                os.read(fd, 1)


class LauncherTests(unittest.TestCase):
    def test_no_environment_keys_proxies_or_ambient_configs(self):
        with (
            patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "private",
                    "CODEX_API_KEY": "private",
                    "CODEX_HOME": "private",
                    "HTTPS_PROXY": "private",
                },
            ),
            patch.object(lead.subprocess, "Popen") as process,
        ):
            for login in (True, False):
                lead._spawn((7, 8), login)
                options = process.call_args.kwargs
                argv = process.call_args.args[0]
                self.assertTrue(options["start_new_session"])
                self.assertEqual(options["pass_fds"], (7, 8))
                self.assertEqual(set(options["env"]), {"HOME", "CODEX_HOME", "LANG", "PATH"})
                self.assertNotIn("private", str(process.call_args))
                self.assertEqual(argv[0], "/usr/bin/bwrap")
                self.assertEqual(argv.count("--ro-bind-fd"), 2)
                self.assertIn("--unshare-all", argv)
                if login:
                    self.assertNotIn("--share-net", argv)
                    self.assertEqual(argv[-2:], ["login", "status"])
                else:
                    self.assertIn("--stdio", argv)
                    self.assertIn('forced_login_method="chatgpt"', argv)
                    self.assertIn('model_provider="openai"', argv)
                    self.assertIn("--strict-config", argv)
                    self.assertIn("shell_tool", argv)
                    self.assertEqual(options["stderr"], subprocess.DEVNULL)
