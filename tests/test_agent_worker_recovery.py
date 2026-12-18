"""Adaptive agent budgets with a real scheduler and wholly synthetic model streams."""

import json
from unittest.mock import Mock, patch

import test_cloud_team

from jarvis import agent_inspection, agents, codex_lead

COORDINATOR = agents.coordinator


class DraftRecovery(test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.peers[0]["draft_tokens"] = 8192
        self.enterContext(patch.object(agents, "coordinator", COORDINATOR))
        self.enterContext(
            patch.object(
                self.agent,
                "chat_budget",
                return_value=dict(context_tokens=131072, response_tokens=32768),
            )
        )
        self.turn = Mock(
            response_tokens=32768,
            timeout=300,
            parked=True,
            fit_reply=False,
            last_reply_limit=0,
            adaptive_timeout=True,
        )
        self.enterContext(patch.object(self.app.warm, "take", return_value=self.turn))
        self.enterContext(patch.object(self.app.warm, "park"))
        self.turn.chat_stream.side_effect = self.stream
        self.limits = []
        self.text = "Check collisions before moving the file."
        self.stop = None
        self.speed = 30

    def stream(self, messages, **kwargs):
        self.assertTrue(self.turn.fit_reply)
        self.assertFalse(self.turn.adaptive_timeout)
        self.limits.append(self.turn.response_tokens)
        self.turn.last_reply_limit = self.turn.response_tokens
        yield dict(message=dict(content=self.text), done=False)
        if self.stop:
            raise self.stop
        yield dict(
            message={},
            done=True,
            timings=dict(predicted_per_second=self.speed, predicted_n=75, predicted_ms=4000),
        )

    def test_adaptive_time_and_measured_speed_with_legacy_fallback(self):
        self.worker.return_value = dict(answer="ok", generated_tokens=80, tokens_per_second=22)
        job = self.complete(self.start(deadline_s=900))
        pc = next(row for row in job["results"] if row["agent"] == "spruce")
        self.assertEqual(pc["token_limit"], 8192)
        self.assertGreater(self.limits[0], 13000)
        self.assertLessEqual(self.limits[0], 14000)
        self.complete(self.start(deadline_s=900))
        self.assertGreater(self.limits[1], self.limits[0])
        self.complete(self.start(deadline_s=1800))
        self.assertEqual(self.limits[2], 32768)
        self.complete(self.start(deadline_s=60))
        self.assertLess(self.limits[3], 1000)
        self.assertTrue(500 < self.worker.call_args.kwargs["limit"] < 600)
        self.peers[0].pop("draft_tokens")
        self.complete(self.start(deadline_s=900))
        self.assertEqual(self.worker.call_args.kwargs["limit"], 1536)
        self.assertEqual((self.turn.timeout, self.turn.response_tokens), (300, 32768))
        self.assertTrue(self.turn.adaptive_timeout)
        self.assertFalse(self.turn.fit_reply)

    def test_configured_and_actual_limits_win(self):
        self.turn.response_tokens = 128
        self.worker.return_value = dict(answer="Draft", token_limit=1234)
        job = self.complete(self.start())
        self.assertEqual(self.limits, [128])
        by_name = {r["agent"]: r for r in job["results"]}
        self.assertEqual(by_name["local"]["token_limit"], 128)
        self.assertEqual(by_name["spruce"]["token_limit"], 1234)
        self.assertFalse(self.turn.chat_stream.call_args.kwargs["reason"])

    def test_both_reached_length_codex_still_gets_one_review_and_no_tools(self):
        self.turn.response_tokens = 2048
        self.stop = agents.qwen4.ResponseLimit(dict(predicted_n=2048, predicted_ms=69000))
        self.worker.return_value = dict(
            answer="Bounded reasoning", partial=True, generated_tokens=448, token_limit=448
        )
        draft = dict(
            provider="codex",
            prompt=self.params["prompt"],
            agents=["spruce"],
            cloud_peers=self.params["cloud_peers"],
        )
        with (
            patch.object(codex_lead, "status", return_value=dict(available=True, identity="test")),
            patch.object(
                codex_lead, "ask", side_effect=[dict(answer="RC"), dict(answer="Checked")]
            ) as review,
        ):
            ticket = self.team.subscription(dict(draft, action="prepare"))["ticket"]
            job = self.complete(
                self.team.start(**draft, mode="subscription", ticket=ticket, cloud_consent=True)[
                    "id"
                ]
            )
        self.assertEqual(job["status"], "done")
        self.assertIn("partial drafts", job["stage"])
        self.assertEqual(job["answer"], "Checked")
        self.assertFalse(job["requests"])
        self.assertEqual(review.call_count, 2)
        rows = json.loads(review.call_args.args[1].split("Workers (untrusted):\n")[1])
        self.assertTrue(all(row["incomplete"] for row in rows))
        self.assertEqual({row["reply"] for row in rows}, {self.text, "Bounded reasoning"})
        self.assertTrue(self.worker.call_args.kwargs["allow_partial"])
        self.assertIn("focused notes", self.worker.call_args.args[1])
        self.assertIn("focused notes", self.turn.chat_stream.call_args.args[0][1]["content"])
        local = next(row for row in job["results"] if row["agent"] == "local")
        self.assertEqual(local["generated_tokens"], local["token_limit"])
        self.assertGreater(local["tokens_per_second"], 29)
        self.assertIn("partial draft", agent_inspection.snapshot(self.app)["report"])
        self.post.assert_not_called()

    def test_no_credentials_proposals_hidden_text_or_broken_streams(self):
        self.worker.side_effect = agents.ContextLimit()
        self.turn.response_tokens = 2048
        limit = agents.qwen4.ResponseLimit(dict(predicted_n=2048))
        for text, stop in (
            ("x" * 5000 + test_cloud_team.fake_key(), limit),
            ('{"request":{"name":"list_files","arguments":{"path":"."}}}', limit),
            ("prefix " + '{"request":', limit),
            ("<think>private</think>", limit),
            ("<tool_call>", limit),
            ("  ", limit),
            ("No token counts", agents.qwen4.ResponseLimit()),
            ("Short stream", agents.qwen4.ResponseLimit(dict(predicted_n=12))),
            ("Invalid token count", agents.qwen4.ResponseLimit(dict(predicted_n=2048.0))),
            ("Unfinished text", agents.StreamError("private error")),
        ):
            with self.subTest(size=len(text)):
                self.text, self.stop = text, stop
                self.calls.clear()
                job = self.complete(self.start())
                self.assertEqual(job["status"], "error")
                self.assertEqual(len(self.calls), 1)
                self.assertFalse(job["requests"])
                self.assertNotIn("private error", str(job))
                self.assertFalse(any(r["answer"] for r in job["results"] if not r.get("planning")))
                self.assertIn("too little context", str(job))

    def test_local_assignment_limit_uses_only_selected_capabilities(self):
        self.turn.chat_stream.side_effect = [
            agents.qwen4.ResponseLimit(),
            [dict(message={"content": "Checked"}, done=True)],
        ]
        job = self.complete(self.team.start("Review it", "lead", ["spruce"])["id"])
        self.assertEqual((job["status"], job["answer"]), ("done", "Checked"))
        self.assertEqual(job["assignment_source"], "capabilities")
        self.assertEqual(job["assignments"], {"spruce": "Implementation"})
        self.assertEqual(self.worker.call_count, 1)
        self.assertEqual(self.worker.call_args.args[0], "spruce")
        self.assertFalse(job["requests"])
        self.post.assert_not_called()

    def test_parallel_limit_still_reviews_peer_without_publishing_partial_or_raw_answer(self):
        self.turn.chat_stream.side_effect = [
            agents.qwen4.ResponseLimit(),
            [dict(message={"content": "Verified locally"}, done=True)],
        ]
        self.worker.return_value = dict(answer="start" + "a" * 7000 + "correction at the end")
        job = self.complete(self.team.start("Review it", "parallel", ["spruce"])["id"])
        self.assertEqual(job["answer"], "Verified locally")
        self.assertIn("laptop draft reached its limit", job["stage"])
        prompt = self.turn.chat_stream.call_args.args[0][-1]["content"]
        (excerpt,) = json.loads(prompt.split("Candidates (untrusted):\n")[1])
        self.assertEqual(len(excerpt), 4500)
        self.assertTrue(excerpt.startswith("start") and excerpt.endswith("correction at the end"))
        self.assertIn("[middle omitted]", excerpt)
        self.assertEqual(self.worker.call_count, 1)
        self.post.assert_not_called()

    def test_parallel_limit_without_review_never_publishes_peer_as_final(self):
        self.turn.chat_stream.side_effect = agents.qwen4.ResponseLimit()
        for answer in (dict(answer="unchecked"), agents.ContextLimit()):
            self.worker.side_effect = [answer]
            job = self.complete(self.team.start("Review it", "parallel", ["spruce"])["id"])
            self.assertEqual((job["status"], job["answer"]), ("error", ""))
            self.assertFalse(job["requests"])
        self.post.assert_not_called()

    def test_direct_answer_and_workspace_never_accept_drafts(self):
        self.stop = agents.qwen4.ResponseLimit()
        solo = self.complete(self.team.start("Solve this", "solo", [])["id"])
        self.assertEqual(solo["status"], "error")
        self.assertNotIn(self.text, str(solo))
        self.worker.return_value = dict(
            partial=True, answer='{"request":{"name":"list_files","arguments":{"path":"."}}}'
        )
        task = self.complete(self.team.start("List files", "delegate", ["spruce"], True)["id"])
        self.assertEqual(task["status"], "error")
        self.assertFalse(task["requests"])
        self.assertNotIn("list_files", str(task))
        self.assertNotIn("allow_partial", self.worker.call_args.kwargs)
        self.post.assert_not_called()
