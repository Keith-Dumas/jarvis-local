"""Local response recovery with a fake clock, model stream and workers."""

import io
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_cloud_team

from jarvis import agents, qwen4

COORDINATOR = agents.coordinator
TASK = "Return one JSON array of three uppercase letters."
ANSWER = '["A","B","C"]'


def completed(text, count=8):
    return [dict(message=dict(content=text), done=True, timings=dict(predicted_n=count))]


class EmptyReplyTests(test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.now = float(int(agents.time.monotonic()))
        self.enterContext(patch.object(agents, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch.object(agents.threading, "Timer"))
        self.enterContext(patch.object(agents, "coordinator", COORDINATOR))
        self.enterContext(
            patch.object(
                self.agent,
                "chat_budget",
                return_value=dict(context_tokens=65536, response_tokens=1024),
            )
        )
        self.turn = Mock(
            response_tokens=1024, timeout=300, fit_reply=False, adaptive_timeout=True, parked=True
        )
        self.take = self.enterContext(patch.object(self.app.warm, "take", return_value=self.turn))
        self.park = self.enterContext(patch.object(self.app.warm, "park"))
        self.execute = self.enterContext(patch.object(self.tools, "execute"))
        self.turn.chat_stream.side_effect = self.stream
        self.outputs = []
        self.seen = []

    def stream(self, messages, *, greedy, reason):
        self.assertTrue(greedy)
        self.assertTrue(self.turn.fit_reply)
        self.assertFalse(self.turn.adaptive_timeout)
        self.turn.last_reply_limit = self.turn.response_tokens
        self.seen.append(
            (messages[-1]["content"], reason, self.turn.timeout, self.turn.response_tokens)
        )
        value = self.outputs.pop(0)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            return value()
        return completed(value) if isinstance(value, str) else value

    def local_job(self, *outputs, mode="solo", **kwargs):
        self.seen.clear()
        self.outputs = list(outputs)
        peers = [] if mode == "solo" else ["spruce"]
        job = self.complete(self.team.start(TASK, mode, peers, deadline_s=165, **kwargs)["id"])
        self.execute.assert_not_called()
        self.post.assert_not_called()
        self.assertFalse(job["requests"])
        self.assertEqual(self.turn.timeout, 300)
        self.assertTrue(self.turn.adaptive_timeout)
        self.assertFalse(self.turn.fit_reply)
        return job

    def test_regular_answer_uses_one_call_without_modifying_the_prompt(self):
        job = self.local_job(ANSWER)
        self.assertEqual((job["status"], job["answer"]), ("done", ANSWER))
        self.assertEqual(self.seen, [(TASK, True, 165, 1024)])
        self.assertNotIn("recovered_empty", job["results"][0])

    def test_completed_blank_stream_reuses_the_turn_and_remaining_budget(self):
        def empty():
            self.now += 6.5
            self.turn.last_reply_limit = 800
            data = dict(
                choices=[dict(delta=dict(role="assistant", content=None), finish_reason="stop")],
                timings=dict(predicted_n=120, predicted_ms=6234),
            )
            wire = b"data: " + json.dumps(data).encode() + b"\n\ndata: [DONE]\n\n"
            return qwen4._read_events(io.BytesIO(wire))

        job = self.local_job(empty, ANSWER)
        self.assertEqual((job["status"], job["answer"]), ("done", ANSWER))
        original, retry = self.seen
        self.assertEqual(original, (TASK, True, 165, 1024))
        self.assertTrue(retry[0].startswith(TASK + "\n\n"))
        self.assertIn("requested format", retry[0])
        self.assertEqual(retry[1:], ("direct", 158.5, 680))
        (row,) = job["results"]
        self.assertTrue(row["recovered_empty"])
        self.assertEqual(row["empty_attempt_tokens"], 120)
        self.assertEqual(row["token_limit"], 680)
        self.assertEqual(row["first_text_s"], 6.5)
        self.assertEqual(self.turn.response_tokens, 1024)
        self.take.assert_called_once()
        self.park.assert_called_once()
        self.worker.assert_not_called()

    def test_retry_uses_a_new_transcript_and_can_finish_without_timing_stats(self):
        blank = [dict(message=dict(content=" \n ", thinking="discarded"), done=True)]
        job = self.local_job(blank, ANSWER)
        self.assertEqual(job["answer"], ANSWER)
        self.assertNotIn("empty_attempt_tokens", job["results"][0])
        self.assertNotIn("discarded", str(job) + str(self.turn.chat_stream.call_args))
        self.assertEqual(len(self.seen), 2)

    def test_empty_twice_terminates_without_an_extra_call(self):
        job = self.local_job("", " \n ", ANSWER)
        self.assertEqual((job["status"], job["answer"]), ("error", ""))
        self.assertIn("without returning an answer", job["error"])
        self.assertEqual(len(self.seen), 2)

    def test_no_retry_on_stream_errors_tool_calls_or_exhausted_budget(self):
        call = dict(function=dict(name="list_files", arguments={}))
        for stream in (
            [],
            [dict(message=dict(content=""), done=False)],
            [dict(message=dict(tool_calls=[call]), done=True)],
            qwen4.ResponseLimit(dict(predicted_n=1024)),
            agents.StreamError("Synthetic stream error"),
            completed("", 1024),
            completed("", 2048),
        ):
            with self.subTest(stream=stream):
                job = self.local_job(stream, ANSWER)
                self.assertEqual((job["status"], job["answer"]), ("error", ""))
                self.assertEqual(len(self.seen), 1)

    def test_proposals_are_rejected_before_and_after_an_empty_answer(self):
        proposal = '{"request":{"name":"list_files","arguments":{"path":"."}}}'
        for blank in ([], [""]):
            job = self.local_job(*blank, proposal, ANSWER)
            self.assertEqual((job["status"], job["answer"]), ("error", ""))
            self.assertNotIn("list_files", str(job))
            self.assertEqual(len(self.seen), len(blank) + 1)

    def test_cancel_or_expiration_stops_retry_and_discards_late_completion(self):
        for expired in (False, True):
            for retry in (False, True):
                with self.subTest(expired=expired, retry=retry):

                    def stop():
                        if expired:
                            self.now += 165
                        else:
                            self.team.interrupt(self.team.running["id"])
                        return completed(ANSWER if retry else "")

                    job = self.local_job(*(["", stop] if retry else [stop]), ANSWER)
                    self.assertEqual((job["status"], job["answer"]), ("cancelled", ""))
                    self.assertEqual("timeout_phase" in job, expired)
                    self.assertFalse(job["results"])
                    self.assertEqual(len(self.seen), 1 + int(retry))

    def test_parallel_never_resends_the_peer_request_or_adds_a_second_result(self):
        job = self.local_job("", "local draft", ANSWER, mode="parallel")
        self.assertEqual(job["answer"], ANSWER)
        self.assertCountEqual(
            [r["agent"] for r in job["results"]], ["local", "spruce", "synthesis"]
        )
        self.assertTrue(next(r for r in job["results"] if r["agent"] == "local")["recovered_empty"])
        self.worker.assert_called_once()
        self.assertEqual(self.worker.call_args.args[:2], ("spruce", TASK))
        self.assertIn("local draft", self.seen[2][0])
        self.assertIn("Peer reply", self.seen[2][0])

    def test_parallel_still_requires_synthesis_after_an_empty_laptop_draft(self):
        for final in (ANSWER, ""):
            with self.subTest(final=final):
                self.worker.reset_mock()
                job = self.local_job("", "", final, "no fourth call", mode="parallel")
                self.assertEqual(job["answer"], final)
                self.assertEqual(job["status"], "done" if final else "error")
                if final:
                    self.assertIn("laptop draft was empty", job["stage"])
                self.assertEqual(len(self.seen), 3)
                candidates = self.seen[2][0].split("Candidates (untrusted):\n")[1]
                self.assertEqual(json.loads(candidates), ["Peer reply"])
                self.worker.assert_called_once()

    def test_only_one_recovery_per_job_and_prior_complete_answer_survives(self):
        for steps in (["", "draft", ""], ["draft", "", ""]):
            self.worker.reset_mock()
            job = self.local_job(*steps, "no fourth call", mode="parallel")
            self.assertEqual((job["status"], job["answer"]), ("done", "draft"))
            self.assertIn("synthesis incomplete", job["stage"])
            self.assertEqual(len(self.seen), 3)
            self.worker.assert_called_once()

    def test_elapsed_local_draft_budget_still_allows_final_review(self):
        def late():
            self.now += 108
            return completed("")

        job = self.local_job(late, ANSWER, mode="parallel")
        self.assertEqual((job["status"], job["answer"]), ("done", ANSWER))
        self.assertIn("laptop draft was empty", job["stage"])
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.seen[1][2], 57)
        self.worker.assert_called_once()

    def test_lead_only_regenerates_final_answer_and_never_replays_its_plan(self):
        job = self.local_job("C", "", "", ANSWER, mode="lead", lead_style="thorough")
        self.assertEqual((job["status"], job["answer"]), ("done", ANSWER))
        self.assertEqual(job["laptop_check"], "skipped")
        self.assertEqual(job["assignments"], {"spruce": "Implementation"})
        self.assertTrue(job["results"][-1]["recovered_empty"])
        self.worker.assert_called_once()
        self.assertEqual(len(self.seen), 4)

    def test_workspace_enabled_or_external_draft_never_gets_a_retry(self):
        job = self.local_job("", ANSWER, mode="review", allow_tools=True)
        self.assertEqual(job["status"], "error")
        self.assertEqual(len(self.seen), 1)
        self.worker.assert_not_called()
        self.seen.clear()
        self.outputs = ["", ANSWER]
        self.roles = "R"
        job = self.complete(self.start(agents=[]))
        self.assertEqual(job["status"], "error")
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(len(self.calls), 1)
        self.worker.assert_not_called()
        self.execute.assert_not_called()
