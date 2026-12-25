"""Short collaboration deadlines, using synthetic workers, clocks and a warm runner."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_release

from jarvis import agent_nodes, agents
from jarvis.streaming import Cancelled


class AgentBudgetTests(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.app = SimpleNamespace(
            agent=self.agent,
            token="browser-token",
            agent_token="cli-token",
            lock=threading.Lock(),
            active=False,
            loading=False,
            executor=Mock(),
            learning=Mock(),
            warm=Mock(),
        )
        self.team = agents.Team(self.app)
        self.addCleanup(self.team.stop)
        root = self.team.registry.root
        root.mkdir(mode=0o700)
        self.key = root / "cedar.key"
        self.key.touch(mode=0o600)
        agent_nodes.save(
            root,
            dict(
                id="cedar",
                label="Test",
                target="test@192.168.0.1",
                enabled=True,
                profile="nine",
                expires=int(time.time()) + 300,
            ),
        )
        self.now = 0
        self.enterContext(patch.object(agents, "time", SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch.object(agents.threading, "Timer"))
        self.enterContext(
            patch.object(
                self.agent,
                "chat_budget",
                return_value=dict(context_tokens=65536, response_tokens=32768),
            )
        )
        self.turn = self.app.warm.take.return_value
        self.turn.response_tokens = 32768
        self.turn.timeout = 1800
        self.turn.chat_stream.side_effect = self.generate
        self.calls = []
        self.local = Mock(side_effect=["Draft", "Final"])
        self.ssh = Mock(return_value=dict(answer="SSH suggestion"))
        self.enterContext(patch.object(agent_nodes, "exchange", side_effect=self.exchange))
        self.enterContext(
            patch.object(
                agents.phone_agent,
                "describe",
                return_value=dict(
                    id="iphone",
                    kind="phone",
                    capabilities=["review"],
                    online=True,
                    enabled=True,
                    busy=False,
                    expires_at="original",
                ),
            )
        )
        self.real_phone_ask = agents.phone_agent.ask
        self.phone = self.enterContext(
            patch.object(agents.phone_agent, "ask", return_value=dict(answer="Phone suggestion"))
        )

    def generate(self, messages, **kwargs):
        self.calls.append((messages, self.turn.response_tokens, self.turn.timeout))
        return [{"message": {"content": self.local()}, "done": True}]

    def exchange(self, root, item, request, cancel, timeout):
        if request["type"] == "health":
            return (
                dict(
                    version=1,
                    profile="nine",
                    model=agent_nodes.PROFILES["nine"],
                    capabilities=["coding"],
                    expires=item["expires"],
                ),
                0,
                0,
            )
        return self.ssh(request, cancel), 1, 2

    def submit(self, mode="parallel", *, peers=("cedar", "iphone"), deadline=60, tools=False):
        return self.team.start(
            "Return exactly the requested JSON", mode, list(peers), tools, deadline_s=deadline
        )["id"]

    def run_job(self, key):
        fn, *args = self.app.executor.submit.call_args.args
        fn(*args)
        return self.team.get(key)

    def test_four_hour_job_retains_final_review_after_old_cutoff(self):
        def draft_and_review():
            if self.local.call_count == 1:
                self.now = 4000
                return "Draft"
            self.now = 14399
            return "Final"

        self.local.side_effect = draft_and_review
        result = self.run_job(self.submit("parallel", peers=("cedar",), deadline=14400))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["answer"], "Final")
        self.assertEqual(result["deadline_s"], 14400)
        self.assertEqual(self.calls[-1][2], 10400)
        self.assertEqual(self.calls[-1][1], 32768)
        self.assertEqual(self.turn.timeout, 1800)
        self.assertFalse(self.team.cancel.is_set())

    def test_short_parallel_budget_adjusts_to_remaining_seconds_and_restores_runner(self):
        # Simulate the end of the longest individual reply, 32.1 seconds.
        self.phone.side_effect = lambda *a, **kw: self.phone_reply_at(32.1)
        result = self.run_job(self.submit())
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["answer"], "Final")
        self.assertEqual(len(result["results"]), 4)
        self.assertNotIn("timeout_phase", result)
        draft, final = self.calls
        self.assertLessEqual(draft[1], 640)
        self.assertIn("under 80 words", draft[0][0]["content"])
        self.assertEqual(draft[0][1]["content"], "Return exactly the requested JSON")
        self.assertIn("SSH suggestion", final[0][1]["content"])
        self.assertIn("Phone suggestion", final[0][1]["content"])
        self.assertAlmostEqual(final[2], 27.9)
        self.assertLessEqual(final[1], int(27.9 * 18))
        self.assertFalse(self.turn.chat_stream.call_args.kwargs["reason"])
        self.assertEqual(self.ssh.call_args.args[0]["limit"], (36 - 5) * 14)
        self.assertIn("under 80 words", self.phone.call_args.args[1])
        self.assertEqual(self.phone.call_args.kwargs, {"expected_expiry": "original"})
        self.assertEqual((self.turn.response_tokens, self.turn.timeout), (32768, 1800))
        self.app.warm.park.assert_called_once()

    def phone_reply_at(self, when):
        self.now = when
        return dict(answer="Phone suggestion")

    def test_review_counts_from_actual_peer_start_and_never_cancels_main_task(self):
        def draft():
            self.now = 15
            return "Laptop draft"

        def late_reply(request, cancel):
            self.now = 39
            self.assertFalse(cancel.is_set())
            self.now = 43
            self.assertTrue(cancel.is_set())
            raise Cancelled("Stopped by budget")

        self.local.side_effect = draft
        self.ssh.side_effect = late_reply
        result = self.run_job(self.submit("review", peers=("cedar",)))
        self.assertEqual(result["status"], "done")
        self.assertIn("Worker time budget", result["results"][-1]["error"])
        self.assertEqual(result["answer"], "Laptop draft")
        self.assertNotIn("timeout_phase", result)
        self.assertFalse(self.team.cancel.is_set())
        self.ssh.assert_called_once()

    def test_partial_phone_timeout_retains_other_replies_without_replay(self):
        completed = threading.Event()

        def suggested(request, cancel):
            completed.set()
            return dict(answer="Worker answer")

        def phone_timeout(app, task, cancel, **kwargs):
            self.assertTrue(completed.wait(2))
            # Signal just this worker's independent deadline.
            cancel.end = self.now
            raise ValueError("Phone cancelled")

        self.ssh.side_effect = suggested
        self.phone.side_effect = phone_timeout
        result = self.run_job(self.submit())
        self.assertEqual(result["status"], "done")
        self.assertIn("some workers unavailable", result["stage"])
        self.assertIn("Worker answer", self.calls[-1][0][1]["content"])
        self.assertTrue(any("Worker time budget" in r["error"] for r in result["results"]))
        self.assertFalse(self.team.cancel.is_set())
        self.ssh.assert_called_once()
        self.phone.assert_called_once()

    def test_keep_a_complete_answer_when_only_reserve_elapsed(self):
        self.phone.side_effect = lambda *a, **kw: self.phone_reply_at(37)
        result = self.run_job(self.submit(peers=("iphone",)))
        self.assertEqual(result["status"], "done")
        self.assertIn("Phone suggestion", self.calls[-1][0][1]["content"])
        self.assertEqual(self.calls[-1][2], 23)
        self.phone.assert_called_once()

    def test_hard_synthesis_timeout_retains_completions_and_discards_proposals(self):
        def reply():
            if len(self.calls) == 1:
                return "Draft"
            self.now = 60.1
            return "Late final"

        self.local.side_effect = reply
        self.ssh.return_value = dict(
            answer='{"request":{"name":"read_file","arguments":{"path":"sample.txt"}}}'
        )
        result = self.run_job(self.submit(tools=True))
        self.assertEqual(result["timeout_phase"], "synthesis")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["answer"], "")
        self.assertNotIn("sample.txt", str(result))
        self.assertFalse(result["requests"])
        self.assertEqual({row["agent"] for row in result["results"]}, {"local", "iphone", "cedar"})
        self.assertEqual(self.ssh.call_args.args[0]["limit"], 1024)
        self.assertEqual(len(self.calls), 2)
        self.ssh.assert_called_once()
        self.phone.assert_called_once()

    def test_manual_cancel_is_not_reported_as_expiration(self):
        key = self.submit()

        def reply():
            if len(self.calls) == 2:
                self.team.interrupt(key)
            return "Example"

        self.local.side_effect = reply
        result = self.run_job(key)
        self.assertEqual(result["status"], "cancelled")
        self.assertNotIn("timeout_phase", result)
        self.assertFalse(result["answer"])
        self.assertFalse(result["requests"])

    def test_deadline_phases_are_bounded_and_do_not_include_job_text(self):
        self.local.side_effect = lambda: self.expire_now()
        self.phone.side_effect = lambda *a, **kw: dict(answer=self.expire_now())
        for mode, phase in (("lead", "planning"), ("solo", "local"), ("delegate", "workers")):
            key = self.submit(mode, peers=() if mode == "solo" else ("iphone",))
            result = self.run_job(key)
            self.assertEqual(result["timeout_phase"], phase)
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(result["results"], [])
        key = self.submit()
        self.now += 60
        self.assertEqual(self.run_job(key)["timeout_phase"], "queued")

    def expire_now(self):
        self.now += 60
        return "Late"

    def test_rotated_worker_rejected_in_every_mode(self):
        self.local.side_effect = None
        self.local.return_value = "Local check"
        for index, mode in enumerate(("delegate", "parallel", "review", "lead")):
            key = self.submit(mode, peers=("cedar",), deadline=900)
            self.key.write_text("x" * (index + 1))
            result = self.run_job(key)
            self.assertTrue(any(r["agent"] == "cedar" and r["error"] for r in result["results"]))
            self.ssh.assert_not_called()
            self.phone.assert_not_called()

    def test_rotated_phone_cannot_receive_an_old_job(self):
        session = SimpleNamespace(timer=object(), stop=threading.Event(), deadline=Mock())
        session.deadline.isoformat.return_value = "replacement"
        with (
            patch.object(agents.phone_agent, "_state") as state,
            patch.object(agents.phone_agent.phone, "run") as send,
        ):
            state.return_value.current.return_value = session
            self.phone.side_effect = self.real_phone_ask
            for mode in ("delegate", "parallel", "review", "lead"):
                self.local.side_effect = ["Draft", "Final"]
                result = self.run_job(self.submit(mode, peers=("iphone",), deadline=900))
                self.assertTrue(
                    any(r["agent"] == "iphone" and r["error"] for r in result["results"])
                )
            send.assert_not_called()
            self.assertEqual(self.phone.call_count, 4)

    def test_default_deadline_adapts_each_stage_and_keeps_original_prompts(self):
        result = self.run_job(self.submit(deadline=900))
        self.assertEqual(result["answer"], "Final")
        self.assertEqual([c[1] for c in self.calls], [(585 - 5) * 18, (900 - 5) * 18])
        self.assertEqual(self.calls[0][0][0]["content"], agents.PROMPT)
        self.assertEqual(self.ssh.call_args.args[0]["limit"], agent_nodes.LEGACY_DRAFT_TOKENS)
        self.assertEqual(self.phone.call_args.args[1], "Return exactly the requested JSON")

    def test_compact_limit_never_expands_a_smaller_user_budget(self):
        self.turn.response_tokens = 128
        self.run_job(self.submit())
        self.assertEqual([c[1] for c in self.calls], [128, 128])

    def test_compact_drafts_are_direct_and_final_verification_respects_budget(self):
        for seconds in (60, 120, 121, 300):
            with self.subTest(deadline=seconds):
                self.turn.chat_stream.reset_mock()
                self.local.side_effect = ["Draft", "Final"]
                self.assertEqual(self.run_job(self.submit(deadline=seconds))["status"], "done")
                self.assertEqual(
                    [c.kwargs["reason"] for c in self.turn.chat_stream.call_args_list],
                    [seconds > 120, True],
                )
                self.assertEqual(self.calls[-1][0][0]["content"], agents.PROMPT)

    def test_review_budget_preserves_room_for_visible_answer(self):
        for cap in (128, 639, 640, 768):
            with self.subTest(cap=cap):
                self.turn.response_tokens = cap
                self.local.side_effect = ["Draft", "Final"]
                self.run_job(self.submit())
                self.assertEqual(self.turn.chat_stream.call_args.kwargs["reason"], cap >= 640)
                self.assertEqual(self.calls[-1][1], cap)
                self.assertEqual(self.turn.response_tokens, cap)
