"""Team chat uses only synthetic messages, private test files and fake models."""

import json
import threading
import time
from contextlib import contextmanager
from unittest.mock import patch

from test_qwen_warm import WarmWebFixture

from jarvis import agent_inventory, prompt_studio, qwen4, team_chat


class TeamChatTests(WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.peers = [
            dict(
                id=name,
                model=profile,
                label=label,
                revision=stamp * 64,
                kind="ssh",
                online=True,
                enabled=True,
                busy=False,
                private_key="hidden",
            )
            for name, profile, label, stamp in [
                ("east", "CPU", "One", "1"),
                ("west", "GPU", "Two", "2"),
            ]
        ]
        self.pair = [dict(id=r["id"], revision=r["revision"]) for r in self.peers]
        self.registry = self.app.team.registry
        self.probe = self.enterContext(
            patch.object(self.registry, "describe", return_value=self.peers)
        )
        self.worker = self.enterContext(patch.object(self.registry, "ask"))
        self.worker.side_effect = self.reply
        self.chat = self.app.team_chat

    def call(self, action, body, expected=200, headers=None):
        status, raw, _ = self.request("/api/team-chat/" + action, body, headers=headers)
        self.assertEqual(status, expected, raw[:220])
        return json.loads(raw)

    def start(self, text="hello", previous=None, solo=False):
        return self.call(
            "start", dict(devices=[] if solo else self.pair, message=text, previous=previous), 202
        )

    def parallel(self, text="hello", previous=None):
        return self.call(
            "start", dict(devices=self.pair, message=text, parallel=True, previous=previous), 202
        )

    def wait(self, ticket, status="done"):
        for _ in range(300):
            result = self.call("status", ticket)
            if result["status"] != "running":
                self.assertEqual(result["status"], status, result)
                self.assertFalse(self.chat.busy())
                return result["results"]
            time.sleep(0.01)
        self.fail("The test turn did not finish")

    @staticmethod
    def reply(name, prompt, stop, **kwargs):
        return dict(answer="private reply from " + name, tokens_per_second=4.2)

    def mock_laptop(self, ask):
        @contextmanager
        def coordinator(*args):
            yield ask

        self.enterContext(patch("jarvis.agents.coordinator", coordinator))

    @contextmanager
    def preloading(self):
        started, proceed = threading.Event(), threading.Event()
        original = qwen4._wait_ready
        launched = []

        def delayed(process, address, cancel, deadline):
            launched.append(str(address))
            started.set()
            self.assertTrue(proceed.wait(5))
            return original(process, address, cancel, deadline)

        with patch.object(qwen4, "_wait_ready", side_effect=delayed):
            self.api("model-load", self.model, 202)
            try:
                self.assertTrue(started.wait(2))
                yield launched
            finally:
                proceed.set()

    def test_queued_parallel_waits_for_preload_and_reuses_laptop_with_selected_pc(self):
        with self.preloading() as launched:
            request = dict(devices=self.pair[:1], message="Which tree?", parallel=True)
            ticket = self.call("start", request, 202)
            rows = self.call("status", ticket)["results"]
            self.assertEqual([row["id"] for row in rows], ["local", "east", "synthesis"])
            self.assertTrue(all(row["status"] == "waiting" for row in rows))
            self.assertIn("Waiting for laptop", rows[0]["message"])
            self.assertTrue(self.chat.busy())
            self.assertTrue(agent_inventory.chat_reserved(self.app.team, "east"))
            self.assertFalse(agent_inventory.chat_reserved(self.app.team, "west"))
            self.call("start", request, 400)
            self.api("chat", dict(prompt="concurrent"), 400)
            self.api("model-unload", self.model, 400)
            self.probe.assert_called_once_with(["east"])
            self.worker.assert_not_called()
        rows = self.wait(ticket)
        self.assertEqual(rows[-1]["answer"], "Cedar")
        self.worker.assert_called_once()
        self.assertEqual(self.worker.call_args.args[0], "east")
        self.assertEqual(
            self.worker.call_args.kwargs["expected_revision"], self.pair[0]["revision"]
        )
        self.assertEqual(
            (self.root / "request-launches.txt").read_text().splitlines(), launched * 2
        )

    def test_queued_stop_forget_and_pause_release_only_this_chat(self):
        with self.preloading():
            for action in ("cancel", "forget", "pause"):
                ticket = self.start("Never send this")
                if action == "pause":
                    self.app.team.pause_remote(True)
                    self.app.team.pause_remote(False)
                else:
                    self.call(action, ticket)
                if action == "forget":
                    self.call("status", ticket, 400)
                else:
                    self.assertEqual(self.call("status", ticket)["status"], "cancelled")
                self.assertFalse(self.chat.busy())
                self.assertFalse(self.chat.selected)
                self.assertFalse(self.app.load_cancel.is_set())
            replacement = self.start("Only this draft", solo=True)
            self.assertTrue(self.chat.busy())
        self.wait(replacement)
        self.worker.assert_not_called()
        body = (self.root / "incoming.json").read_text()
        self.assertNotIn("Never send this", body)
        self.assertIn("Only this draft", body)
        self.assertEqual(len((self.root / "request-launches.txt").read_text().splitlines()), 1)

    def test_browser_only_and_explicit_selection(self):
        self.call("devices", {}, 403, {"Authorization": "Bearer " + self.app.agent_token})
        self.call("devices", None, 403)
        self.call("devices?other=1", {}, 403)
        self.call("status", {"id": "invalid"}, 400)
        self.call("other", {}, 400)
        base = dict(devices=self.pair, message="hello")
        for change in (
            dict(message=None),
            dict(message="\x00"),
            dict(message=" " * 20),
            dict(message="a" * 8001),
            dict(message=self.app.token),
            dict(message=self.app.agent_token),
            dict(model="hidden"),
            dict(tools=True),
            dict(messages=[]),
            dict(previous="invalid"),
            dict(devices=1),
            dict(devices=[*self.pair, dict(self.pair[0], id="third")]),
            dict(devices=[self.pair[0]] * 2),
            dict(devices=[self.pair[0], "west"]),
            *(
                dict(devices=[self.pair[0], dict(self.pair[1], **params)])
                for params in [dict(id=name) for name in ("local", "laptop", "iphone", "../other")]
                + [dict(revision="9"), dict(revision=None), dict(ssh="other")]
            ),
        ):
            self.call("start", {**base, **change}, 400)
        self.probe.assert_not_called()
        self.worker.assert_not_called()
        devices = self.call("devices", {})
        self.assertTrue(devices["laptop"]["online"])
        self.assertEqual(len(devices["devices"]), 2)
        self.assertNotIn("hidden", json.dumps(devices))

    def test_laptop_alone_wakes_qwen_and_keeps_chat_private(self):
        self.app.team.pause_remote(True)
        self.assertTrue(self.call("devices", {})["paused"])
        self.call("start", dict(devices=self.pair, message="hello"), 403)
        self.assertIsNone(self.app.warm.snapshot())
        ticket = self.start("My first question", solo=True)
        first = self.wait(ticket)
        self.assertEqual([r["id"] for r in first], ["local"])
        self.assertEqual(first[0]["answer"], "Cedar")
        self.assertIn("Qwen", first[0]["model"])
        self.assertIsNotNone(self.app.warm.snapshot())
        next_ticket = self.start("Follow up", ticket["id"], solo=True)
        self.wait(next_ticket)
        body = json.loads((self.root / "incoming.json").read_text())
        self.assertFalse(body.get("tools"))
        turns = json.loads(body["messages"][-1]["content"])
        self.assertEqual([t["content"] for t in turns], ["My first question", "Cedar", "Follow up"])
        self.call("status", ticket, 400)
        self.call("forget", next_ticket)
        self.call("status", next_ticket, 400)
        self.probe.assert_not_called()
        self.worker.assert_not_called()
        with self.db.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        self.assertFalse(self.app.team.jobs)

    def test_parallel_requests_exclusive_and_live_results(self):
        barrier = threading.Barrier(3, timeout=3)
        slow, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def remote(name, prompt, stop, **kwargs):
            barrier.wait()
            if name == "west":
                slow.set()
                release.wait(3)
            return self.reply(name, prompt, stop)

        def local(prompt, **kwargs):
            barrier.wait()
            return dict(answer="laptop result")

        self.worker.side_effect = remote
        self.mock_laptop(local)
        ticket = self.start()
        self.assertTrue(slow.wait(2))
        try:
            for _ in range(50):
                snapshot = self.call("status", ticket)
                if snapshot["results"][0]["status"] == "done":
                    break
                time.sleep(0.01)
            self.assertEqual(snapshot["status"], "running")
            self.assertEqual(snapshot["results"][0]["answer"], "laptop result")
            self.assertTrue(self.chat.busy())
            self.assertEqual(self.app.active, "team-chat")
            self.assertTrue(agent_inventory.chat_reserved(self.app.team, "east"))
            self.assertFalse(agent_inventory.chat_reserved(self.app.team, "other"))
            self.call("start", dict(devices=[], message="concurrent"), 400)
            self.api("model-load", self.model, 400)
            self.api("model-unload", self.model, 400)
            self.api("chat", dict(prompt="blocked"), 400)
        finally:
            release.set()
        results = self.wait(ticket)
        self.assertEqual([r["id"] for r in results], ["local", "east", "west"])
        self.assertEqual(results[1]["tokens_per_second"], 4.2)
        self.assertFalse(agent_inventory.chat_reserved(self.app.team, "east"))
        self.probe.assert_called_once_with(["east", "west"])

    def test_each_device_gets_only_its_own_replies_with_fixed_revisions(self):
        seen = []

        def laptop(prompt, **kwargs):
            seen.append(prompt)
            return dict(answer="laptop only")

        self.mock_laptop(laptop)
        ticket = self.start()
        self.wait(ticket)
        self.call("start", dict(message="changed", devices=[], previous=ticket["id"]), 400)
        self.call(
            "start",
            dict(
                message="changed",
                devices=[self.pair[0], dict(self.pair[1], revision="4" * 64)],
                previous=ticket["id"],
            ),
            400,
        )
        self.worker.reset_mock()
        self.wait(self.start("more", ticket["id"]))
        self.assertIn("laptop only", seen[-1])
        self.assertNotIn("private reply", seen[-1])
        self.assertEqual(self.worker.call_count, 2)
        for call in self.worker.call_args_list:
            name, text, _ = call.args
            self.assertIn("private reply from " + name, text)
            self.assertNotIn("laptop only", text)
            self.assertNotIn("west" if name == "east" else "east", text)
            expected = next(p["revision"] for p in self.pair if p["id"] == name)
            self.assertEqual(call.kwargs["expected_revision"], expected)
        self.wait(self.start("fresh"))
        self.assertNotIn("laptop only", seen[-1])
        self.assertNotIn("private reply", self.worker.call_args.args[1])

    def test_dead_peer_does_not_hide_other_answers_or_echo_details(self):
        self.mock_laptop(lambda *a, **k: dict(answer="local"))

        def response(name, *args, **kwargs):
            if name == "west":
                raise ValueError("private network path")
            return dict(answer="hello")

        self.worker.side_effect = response
        ticket = self.start()
        rows = self.wait(ticket, "partial")
        self.assertEqual([r["status"] for r in rows], ["done", "done", "error"])
        self.assertNotIn("private network", json.dumps(rows))
        self.worker.side_effect = self.reply
        self.wait(self.start("again", ticket["id"]))
        for call in self.worker.call_args_list[-2:]:
            self.assertEqual("hello" in call.args[1], call.args[0] == "east")

    def test_cancellation_keeps_earlier_completed_turns(self):
        self.mock_laptop(lambda *a, **k: dict(answer="local"))
        first = self.start("keep this")
        self.wait(first)
        for i in range(2):
            entered = threading.Event()

            def late(name, text, stop, **kwargs):
                entered.set()
                for _ in range(200):
                    if stop.is_set():
                        break
                    time.sleep(0.01)
                return dict(answer="unwanted")

            self.worker.side_effect = late
            current = self.start("skip this", first["id"])
            self.assertTrue(entered.wait(2))
            if i:
                self.assertTrue(self.app.team.pause_remote(True)["cancelling"])
                self.app.team.pause_remote(False)
            else:
                self.call("cancel", current)
            rows = self.wait(current, "cancelled")
            self.assertTrue(all("answer" not in row for row in rows))
            self.worker.side_effect = self.reply
            first = self.start("continue", current["id"])
            self.wait(first)
            for call in self.worker.call_args_list[-2:]:
                self.assertIn("keep this", call.args[1])
                self.assertNotIn("skip this", call.args[1])
                self.assertNotIn("unwanted", call.args[1])

    def test_idle_expiry_and_context_bounds(self):
        transcripts = []

        def record(prompt, **kwargs):
            transcripts.append(json.loads(prompt))
            return dict(answer="short reply")

        self.mock_laptop(record)
        previous = None
        for n in range(12):
            ticket = self.start("turn " + str(n), previous, solo=True)
            rows = self.wait(ticket)
            previous = ticket["id"]
        self.assertEqual(rows[0]["omitted"], 1)
        self.assertEqual(len(transcripts[-1]), 21)
        self.assertEqual(transcripts[-1][0]["content"], "turn 1")
        ticket = self.start("y" * 4000, previous, solo=True)
        self.wait(ticket)
        previous = ticket["id"]
        with patch.object(team_chat, "IDLE_SECONDS", 0.15):
            ticket = self.start("x" * 7999, previous, solo=True)
            rows = self.wait(ticket)
            self.assertEqual(len(transcripts[-1]), 1)
            self.assertEqual(rows[0]["omitted"], 13)
            self.chat._expire(previous)
            self.call("status", ticket)
            time.sleep(0.22)
            self.call("status", ticket, 400)
            self.call("start", dict(message="late", previous=ticket["id"], devices=[]), 400)

    def test_parallel_history_follows_negotiated_windows_and_never_crosses_peers(self):
        calls = []

        def laptop(prompt, **kwargs):
            calls.append(prompt)
            return dict(answer="laptop summary" if kwargs.get("final") else "laptop draft")

        self.mock_laptop(laptop)
        self.peers[0]["context_tokens"] = 16384
        self.peers[1]["context_tokens"] = "32768"  # unverified capability stays compact
        previous = None
        for n in range(12):
            ticket = self.parallel(f"turn {n}", previous)
            rows = self.wait(ticket)
            previous = ticket["id"]
        self.assertEqual([r["omitted"] for r in rows], [1, 1, 6, 1])
        own, combined = (json.JSONDecoder().raw_decode(p)[0] for p in calls[-2:])
        self.assertEqual(len(own), 21)
        self.assertEqual(len(combined), 21)
        self.assertEqual(own[1]["content"], "laptop draft")
        self.assertEqual(combined[1]["content"], "laptop summary")
        prompts = {call.args[0]: call.args[1] for call in self.worker.call_args_list[-2:]}
        east, west = [json.loads(prompts[n].split("\n", 1)[1]) for n in ("east", "west")]
        self.assertEqual((len(east), len(west)), (21, 11))
        self.assertEqual(east[0]["content"], "turn 1")
        self.assertEqual(west[0]["content"], "turn 6")
        self.assertNotIn("west", prompts["east"])
        with self.assertRaises(ValueError):
            prompt_studio.transcript(east)  # standalone Prompt Studio is still compact
        # A downgrade on a subsequent health check must apply before dispatch.
        self.peers[0].pop("context_tokens")
        rows = self.wait(self.parallel("again", previous))
        self.assertEqual([r["omitted"] for r in rows], [2, 7, 7, 2])

    def test_32k_keeps_long_complete_replies_and_enforces_exact_character_limit(self):
        self.peers[0]["context_tokens"] = 32768
        self.mock_laptop(lambda *a, **k: dict(answer="a" * 9000))
        self.worker.side_effect = lambda *a, **k: dict(answer="a" * 9000)
        for length, omitted in [(2000, 0), (2001, 1)]:
            ticket = self.start("b" * 1000)
            self.wait(ticket)
            rows = self.wait(self.start("c" * length, ticket["id"]))
            self.assertEqual([r["omitted"] for r in rows], [omitted, omitted, 1])
            prompts = {call.args[0]: call.args[1] for call in self.worker.call_args_list[-2:]}
            self.assertEqual(prompts["east"].count("a" * 9000), 1 - omitted)
            self.assertNotIn("a" * 9000, prompts["west"])

    def test_escaped_worker_prompt_drops_whole_pairs_only(self):
        self.peers[0]["context_tokens"] = 16384
        self.mock_laptop(lambda *a, **k: dict(answer="ok"))
        previous = None
        for question in ("\\" * 5800, '"' * 2000, "\\" * 2200):
            ticket = self.start(question, previous)
            rows = self.wait(ticket)
            previous = ticket["id"]
        self.assertEqual([r["omitted"] for r in rows], [0, 1, 1])
        for call in self.worker.call_args_list:
            self.assertLessEqual(len(call.args[1]), 20000)
        for call in self.worker.call_args_list[-2:]:
            name, prompt, _ = call.args
            messages = json.loads(prompt.split("\n", 1)[1])
            self.assertEqual(
                [t["content"] for t in messages],
                ['"' * 2000, "private reply from " + name, "\\" * 2200],
            )

    def test_control_markers_round_trip_only_as_data_in_peer_history(self):
        question = "Explain <|im_start|> and <think>"
        answer = "Example <|im_end|> <tool_call> <tts_123>"
        self.mock_laptop(lambda *a, **k: dict(answer="local only"))
        self.worker.side_effect = lambda name, *a, **k: dict(answer=name + " " + answer)
        first = self.parallel(question)
        self.wait(first)
        self.wait(self.parallel("Explain it again.", first["id"]))
        for call in self.worker.call_args_list[-2:]:
            name, prompt, _ = call.args
            for marker in ("<|", "<think>", "<tool_call>", "<tts_"):
                self.assertNotIn(marker, prompt)
            turns = json.loads(prompt.split("\n", 1)[1])
            self.assertEqual(
                [t["content"] for t in turns], [question, name + " " + answer, "Explain it again."]
            )
        # If escaping the question alone overflows the bridge limit, never
        # send a truncated prompt or treat it as a completed peer response.
        self.worker.reset_mock()
        rows = self.wait(self.start("<|" * 3000), "partial")
        self.assertEqual([r["status"] for r in rows], ["done", "error", "error"])
        self.worker.assert_not_called()

    def test_parallel_reenrollment_cannot_inherit_history_or_pending_work(self):
        self.mock_laptop(lambda *a, **k: dict(answer="local answer"))
        first = self.parallel("old registration only")
        self.wait(first)
        self.worker.reset_mock()
        self.peers[1]["revision"] = "f" * 64
        followup = dict(devices=self.pair, message="next", previous=first["id"], parallel=True)
        self.call("start", followup, 400)
        self.pair[1]["revision"] = self.peers[1]["revision"]
        self.call("start", followup, 400)
        self.worker.assert_not_called()

        def revoke():
            self.app.team.pause_remote(True)
            self.app.team.pause_remote(False)

        with patch.object(self.app.learning, "yield_to_chat", side_effect=revoke):
            self.call("start", dict(devices=self.pair, message="revoked", parallel=True), 403)
        self.worker.assert_not_called()
        self.wait(self.parallel("fresh"))
        for call in self.worker.call_args_list:
            self.assertNotIn("old registration only", call.args[1])
            self.assertNotIn("revoked", call.args[1])
            if call.args[0] == "west":
                self.assertEqual(call.kwargs["expected_revision"], "f" * 64)

    def test_reject_changed_paused_offline_and_busy_before_dispatch(self):
        for change in [
            dict(enabled=False),
            dict(revision="0" * 64),
            dict(kind="phone"),
            dict(busy=True),
            dict(online=False),
        ]:
            with patch.dict(self.peers[1], change):
                self.call("start", dict(devices=self.pair, message="skip"), 400)
        with patch.object(self.app, "shared_chat", create=True) as shared:
            shared.busy.return_value = True
            self.call("start", dict(devices=[], message="skip"), 400)
            self.assertTrue(agent_inventory.chat_reserved(self.app.team, "east"))
        self.worker.assert_not_called()
        self.assertFalse(self.chat.busy())

    def test_queued_callback_cannot_dispatch_after_submit_failed(self):
        queued = []

        def failed(fn, *args):
            queued.append((fn, args))
            raise RuntimeError("thread failed")

        with patch.object(self.app.executor, "submit", failed):
            self.call("start", dict(devices=self.pair, message="skip"), 400)
        self.assertFalse(self.chat.busy())
        self.mock_laptop(lambda *a, **k: dict(answer="new"))
        ticket = self.start("fresh", solo=True)
        fn, args = queued.pop()
        fn(*args)
        self.wait(ticket)
        self.worker.assert_not_called()

    def test_progress_only_shares_counts_when_final_text_is_blocked(self):
        started, release = threading.Event(), threading.Event()

        def laptop(prompt, **options):
            options["progress"](1268)
            started.set()
            release.wait(2)
            return dict(answer=self.app.token)

        self.mock_laptop(laptop)
        ticket = self.start("hello", solo=True)
        try:
            self.assertTrue(started.wait(1))
            draft = self.call("status", ticket)["results"][0]
            self.assertIn("1,268", draft["message"])
            self.assertNotIn("answer", draft)
        finally:
            release.set()
        rows = self.wait(ticket, "error")
        self.assertNotIn(self.app.token, json.dumps(rows))
        self.assertNotIn("answer", rows[0])

    def test_close_in_flight_discards_ticket_and_stops_models(self):
        started = threading.Event()
        self.mock_laptop(lambda *a, **k: dict(answer="test"))

        def slow(name, prompt, stop, **kwargs):
            started.set()
            stop.wait(2)
            return dict(answer="late")

        self.worker.side_effect = slow
        ticket = self.start()
        self.assertTrue(started.wait(1))
        self.call("forget", ticket)
        self.call("status", ticket, 400)
        for _ in range(100):
            if not self.chat.busy():
                break
            time.sleep(0.01)
        self.assertFalse(self.chat.busy())
        self.assertFalse(self.chat.selected)
        self.assertIsNone(self.chat._turn)
        self.call("start", dict(devices=self.pair, previous=ticket["id"], message="late"), 400)

    def test_short_results_and_long_worker_ceilings(self):
        self.mock_laptop(lambda *a, **k: dict(answer="ok"))
        self.peers[0]["draft_tokens"] = 8192
        self.wait(self.start("Sort [3, 2, 1]. Give only the result as a JSON array."))
        self.assertEqual([call.kwargs["limit"] for call in self.worker.call_args_list], [300, 300])
        self.worker.reset_mock()
        self.wait(self.start("Write an app in Python."))
        self.assertEqual(
            {call.args[0]: call.kwargs["limit"] for call in self.worker.call_args_list},
            {"east": 8192, "west": 1536},
        )

    def test_one_worker_and_laptop_can_compare_and_combine_without_a_third_pc(self):
        self.mock_laptop(lambda *args, **kwargs: dict(answer="Local answer"))
        for parallel in (False, True):
            base = dict(devices=self.pair[:1], message="Explain a compiler.", parallel=parallel)
            ticket = self.call("start", base, 202)
            rows = self.wait(ticket)
            self.assertEqual(len(rows), 3 if parallel else 2)
            self.assertNotIn("west", json.dumps(rows))
            self.assertEqual(self.worker.call_args.args[0], "east")
            self.call("start", dict(base, devices=self.pair[1:], previous=ticket["id"]), 400)
            self.wait(self.call("start", dict(base, previous=ticket["id"]), 202))
            self.assertTrue(all(call.args[0] == "east" for call in self.worker.call_args_list))

    def test_parallel_requires_at_least_one_real_peer_and_same_mode_on_followup(self):
        base = dict(devices=self.pair, message="hello", parallel=True)
        for change in (
            dict(parallel=1),
            dict(parallel="false"),
            dict(parallel=None),
            dict(devices=[]),
            dict(devices=[self.pair[0], dict(self.pair[1], id="synthesis")]),
        ):
            self.call("start", {**base, **change}, 400)
        self.probe.assert_not_called()
        self.mock_laptop(lambda *a, **k: dict(answer="ok"))
        for parallel in (True, False):
            ticket = self.call("start", dict(base, parallel=parallel), 202)
            rows = self.wait(ticket)
            self.assertEqual(len(rows), 4 if parallel else 3)
            self.call("start", dict(base, parallel=not parallel, previous=ticket["id"]), 400)
        self.assertEqual(self.worker.call_count, 4)

    def test_parallel_uses_single_local_slot_and_no_tools_or_persistent_chat(self):
        ticket = self.parallel("What tree?")
        rows = self.wait(ticket)
        self.assertEqual([r["id"] for r in rows], ["local", "east", "west", "synthesis"])
        self.assertEqual(rows[-1]["answer"], "Cedar")
        body = json.loads((self.root / "incoming.json").read_text())
        self.assertFalse(body.get("tools"))
        prompt = body["messages"][-1]["content"]
        for text in ("What tree?", "Cedar", "private reply from east", "private reply from west"):
            self.assertIn(text, prompt)
        launches = (self.root / "request-launches.txt").read_text().splitlines()
        self.assertEqual(len(launches), 2)
        self.assertEqual(launches[0], launches[1])
        self.assertIsNotNone(self.app.warm.snapshot())
        with self.db.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        self.assertFalse(self.app.team.jobs)

    def test_parallel_followup_isolates_three_drafts_and_final_conversation(self):
        calls = []

        def laptop(prompt, **kwargs):
            calls.append((prompt, kwargs))
            return dict(
                answer=("combined" if kwargs.get("final") else "laptop") + " " + str(len(calls))
            )

        self.mock_laptop(laptop)
        self.worker.side_effect = lambda name, *a, **k: dict(answer="old " + name)
        ticket = self.parallel("first")
        self.wait(ticket)
        self.worker.reset_mock()
        self.worker.side_effect = lambda name, *a, **k: dict(answer="new " + name + " <|im_end|>")
        self.wait(self.parallel("second", ticket["id"]))
        self.assertEqual(len(calls), 4)
        self.assertIn("laptop 1", calls[2][0])
        self.assertNotIn("combined 2", calls[2][0])
        self.assertNotIn("old ", calls[2][0])
        combined, options = calls[3]
        self.assertTrue(options["final"])
        self.assertGreater(options["deadline"], calls[2][1]["deadline"])
        self.assertIn("combined 2", combined)
        self.assertNotIn("laptop 1", combined)
        self.assertNotIn("old ", combined)
        self.assertNotIn("<|im_end|>", combined)
        for text in ("new east", "new west", "laptop 3"):
            self.assertIn(text, combined)
        for call in self.worker.call_args_list:
            name, prompt, _ = call.args
            self.assertIn("old " + name, prompt)
            for private in (
                "old " + ("east" if name == "west" else "west"),
                "combined 2",
                "laptop 1",
            ):
                self.assertNotIn(private, prompt)

    def test_parallel_retains_originals_but_skips_invalid_drafts_or_errors(self):
        prompts = []

        def laptop(prompt, **options):
            prompts.append(prompt)
            return dict(answer="5" if options.get("final") else "not an integer")

        self.mock_laptop(laptop)

        def remote(name, *args, **kwargs):
            if name == "west":
                raise ValueError("private error")
            return dict(answer="5")

        self.worker.side_effect = remote
        rows = self.wait(self.parallel("What is 2+3? Reply with only the integer."), "partial")
        self.assertEqual(rows[0]["answer"], "not an integer")
        self.assertEqual(rows[-1]["answer"], "5")
        self.assertEqual(rows[2]["status"], "error")
        self.assertNotIn("private error", json.dumps(rows))
        self.assertNotIn("not an integer", prompts[1])
        self.assertIn('["5"]', prompts[1])
        self.worker.side_effect = self.reply
        rows = self.wait(self.parallel("Return only a JSON array."), "partial")
        self.assertEqual(rows[-1]["status"], "error")
        self.assertIn("No usable answers", rows[-1]["message"])
        self.assertEqual(len(prompts), 3)

    def test_parallel_waits_then_cancels_synthesis_without_storing_drafts(self):
        slow, release, synth, finish = (threading.Event() for _ in range(4))
        self.addCleanup(release.set)
        self.addCleanup(finish.set)

        def remote(name, *a, **k):
            if name == "west":
                slow.set()
                release.wait(3)
            return dict(answer="private worker reply")

        def local(prompt, **kwargs):
            if kwargs.get("final"):
                synth.set()
                finish.wait(3)
            return dict(answer="private local reply")

        self.worker.side_effect = remote
        self.mock_laptop(local)
        ticket = self.parallel("temporary question")
        try:
            self.assertTrue(slow.wait(2))
            self.assertEqual(self.call("status", ticket)["results"][-1]["status"], "waiting")
            self.assertFalse(synth.is_set())
            release.set()
            self.assertTrue(synth.wait(2))
            rows = self.call("status", ticket)["results"]
            self.assertEqual([r["status"] for r in rows], ["done", "done", "done", "running"])
            self.call("cancel", ticket)
        finally:
            release.set()
            finish.set()
        rows = self.wait(ticket, "cancelled")
        self.assertTrue(all(r["status"] == "cancelled" and "answer" not in r for r in rows))
        self.assertFalse(self.chat._turn.history)

    def test_parallel_broker_rejection_and_final_failure_keep_completed_answers(self):
        def laptop(prompt, **kwargs):
            if kwargs.get("final"):
                return dict(answer=self.app.token)
            return dict(answer="safe")

        self.mock_laptop(laptop)
        rows = self.wait(self.parallel(), "partial")
        self.assertEqual(rows[-1]["status"], "error")
        self.assertNotIn(self.app.token, json.dumps(rows))
        self.assertEqual(rows[0]["answer"], "safe")
        self.assertNotIn("synthesis", self.chat._turn.history)
        with patch("jarvis.agents.coordinator", side_effect=RuntimeError("private path")):
            rows = self.wait(self.parallel(), "partial")
        self.assertEqual([r["status"] for r in rows], ["error", "done", "done", "error"])
        self.assertNotIn("private path", json.dumps(rows))

    def test_stale_probe(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        entered, release = threading.Event(), threading.Event()

        def delayed(names):
            entered.set()
            release.wait(4)
            return self.peers

        self.probe.side_effect = delayed
        self.mock_laptop(lambda *a, **k: dict(answer="laptop only"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            delayed_job = pool.submit(
                self.request,
                "/api/team-chat/start",
                dict(devices=self.pair, message="older pending"),
            )
            try:
                self.assertTrue(entered.wait(2))
                latest = self.start("newer", solo=True)
                self.wait(latest)
            finally:
                release.set()
            code, _, _ = delayed_job.result(3)
        self.assertEqual(code, 400)
        self.call("status", latest)
        self.worker.assert_not_called()

    def test_revocation(self):
        import threading
        import time

        entered = threading.Event()

        def blocked(name, text, stop, **kwargs):
            entered.set()
            stop.wait(2.0)
            return dict(answer="stale")

        self.worker.side_effect = blocked
        self.mock_laptop(lambda *a, **k: dict(answer="laptop only"))
        ticket = self.parallel("wait for revocation")
        self.assertTrue(entered.wait(2))
        start = time.monotonic()
        self.app.team.pause_remote(True)
        self.app.team.pause_remote(False)
        self.wait(ticket, "cancelled")
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1)

    def test_forget_prompt(self):
        ticket = self.parallel("fake test prompt")
        self.wait(ticket)
        self.call("forget", ticket)
        self.assertTrue(self.app.warm.turn is None or self.app.warm.conversation is None)
        self.call("status", ticket, 400)

    def test_failed_followup_clears_previous_prompt(self):
        ticket = self.start("hello", solo=True)
        self.wait(ticket)
        self.assertEqual(self.app.warm.conversation, "team-" + ticket["id"])
        with patch("jarvis.agents.coordinator", side_effect=RuntimeError("unavailable")):
            second = self.start("again", previous=ticket["id"], solo=True)
            self.wait(second, "error")
        self.call("forget", second)
        assert self.app.warm.turn is None or self.app.warm.conversation is None
