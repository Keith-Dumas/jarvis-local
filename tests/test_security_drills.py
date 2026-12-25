"""Scoring, enrollment and scheduler boundaries for built-in tabletop exercises."""

import json
import unittest
from unittest.mock import patch

import test_cloud_team

from jarvis import agents
from jarvis import security_drills as drills


class Scoring(unittest.TestCase):
    def test_answer_keys_and_flagged_decisions(self):
        for case, key in zip(
            drills.CASES, ("ABCDBACB", "DABCCBDA", "DBACDABC", "CABDCDAB"), strict=True
        ):
            self.assertEqual(case.key(), key)
            self.assertNotIn(key, case.prompt())
            self.assertIn("final JSON array", case.prompt())
            for i, (q, correct, bad, reason) in enumerate(case.items):
                self.assertIn(q, case.prompt())
                self.assertNotIn(reason, case.prompt())
                self.assertNotIn(correct, bad)
                for letter in "ABCD":
                    trial = list(key)
                    trial[i] = letter
                    a = drills._score(case, json.dumps(trial))
                    self.assertEqual(a["correct"], 7 + int(correct == letter))
                    self.assertEqual(a["flagged"], [i + 1] if letter in bad else [])
                    self.assertTrue(a["strict"])

    def test_tolerate_unambiguous_alternates(self):
        for text in (
            "abcdbacb",
            "A, B, C, D, B, A, C, B",
            '```json\n["A","B","C","D","B","A","C","B"]\n```',
        ):
            self.assertEqual(drills._choices(text), ("ABCDBACB", False))

    def test_no_partial_or_ambiguous_credit(self):
        for text in (
            None,
            [],
            {},
            "",
            "ABCD",
            "ABCDABCDAB",
            "abcdbacb <p>",
            "['AB','CD','BA','CB']",
            "A B C D B A C 1",
            "answer: ABCDBACB",
            "[0,1,2,3,4,5,6,7]",
            "Ｄ" * 8,
            "A" * 2048,
            "[" * 1001,
        ):
            self.assertIsNone(drills._score(drills.CASES[0], text)["correct"])

    def test_recovery_and_incomplete_fallback(self):
        attempt = drills.Attempt("key", drills.CASES[0], "parallel", ("peer",))
        job = dict(
            status="done",
            stage="Completed",
            answer="ABCDBACB",
            results=[dict(agent="local", answer="ABCDBACB", recovered_empty=True)],
        )
        r = attempt.result(job)
        self.assertFalse(r["complete"])
        self.assertTrue(r["recovered"])
        self.assertEqual(r["correct"], 8)
        job["status"] = "cancelled"
        self.assertIsNone(attempt.result(job)["correct"])
        job["status"] = "error"
        self.assertIsNone(attempt.result(job)["correct"])


class Routes(test_cloud_team.TeamFixture):
    def setUp(self):
        super().setUp()
        self.d = self.app.defense.drills
        self.stamp = "a" * 64
        for p in self.peers:
            p["revision"] = self.stamp
        self.roster = [
            dict(
                id=p["id"],
                label="Fixture PC",
                revision=p["revision"],
                state="enabled",
                expires_at=9999999999,
            )
            for p in self.peers
        ]
        self.inventory = self.enterContext(
            patch.object(self.team.inventory, "snapshot", return_value=dict(pcs=self.roster))
        )
        self.serve()

    def tearDown(self):
        self.phone.assert_not_called()
        agents.phone_agent.describe.assert_not_called()
        self.post.assert_not_called()
        super().tearDown()

    def api(self, sub="", body=None, status=200, headers=None):
        response, raw, _ = self.request("/api/defense/drills" + sub, body, headers or {})
        self.assertEqual(response, status, raw[:200])
        return json.loads(raw)

    def drill(self, mode="solo", pcs=None, status=200):
        return self.api("/start", dict(case="R1", mode=mode, pcs=pcs or {}), status)

    def test_local_catalog_does_not_probe_any_pc_or_consult_models(self):
        result = self.api()
        self.assertEqual(len(result["exercises"]), 4)
        self.assertIsNone(result["current"])
        self.assertEqual(len(result["pcs"]), 4)
        self.describe.assert_not_called()
        self.laptop.assert_not_called()
        self.submit.assert_not_called()

    def test_browser_only_catalog_cancel_and_execution(self):
        for op, data in [
            ("", None),
            ("/start", dict(mode="solo", case="R1", pcs={})),
            ("/result", dict(id="x")),
            ("/cancel", dict(id="x")),
        ]:
            for headers in (
                {"Authorization": ""},
                {"Authorization": "Bearer " + self.app.agent_token},
                {"Origin": "https://unrelated.invalid"},
            ):
                self.api(op, data, 403, headers)
            self.api(op + "?test", data, 403)
        self.submit.assert_not_called()

    def test_fixed_tasks_only_and_no_change_to_permissions(self):
        base = dict(mode="solo", case="B1", pcs={})
        for updates in (
            {"case": "unknown"},
            {"case": []},
            {"mode": "openai"},
            {"mode": "subscription"},
            {"mode": {}},
            {"pcs": []},
            {"pcs": None},
            {"allow_tools": True},
            {"prompt": "anything"},
            {"mode": "parallel", "pcs": {"iphone": self.stamp}},
            {"mode": "lead", "pcs": {"local": self.stamp}},
            {"pcs": {"spruce": self.stamp}},
            {"mode": "delegate"},
            {"mode": "lead", "pcs": {"spruce": False}},
            {"mode": "lead", "pcs": {f"n{k}": self.stamp for k in range(5)}},
        ):
            with self.subTest(fields=updates):
                self.api("/start", base | updates, 400)
        self.submit.assert_not_called()
        self.describe.assert_not_called()

    def test_solo_result_reattach_cancel_and_supersession(self):
        self.laptop.return_value = dict(answer=json.dumps(list("ABCDBACB")), recovered_empty=True)
        a = self.drill()
        self.assertEqual(a, self.api()["current"])
        self.assertEqual(self.submit.call_args.args[3:6], ("solo", [], False))
        self.drill(status=400)
        self.complete(a["id"])
        r = self.api("/result", dict(id=a["id"]))
        self.assertTrue(r["complete"])
        self.assertTrue(r["strict"])
        self.assertTrue(r["recovered"])
        self.assertEqual(r["correct"], 8)
        b = self.drill()
        self.api("/cancel", dict(id=a["id"]), 400)
        self.api("/result", dict(id=a["id"]), 400)
        self.assertFalse(self.team.cancel.is_set())
        self.api("/cancel", dict(id=b["id"]))
        self.assertTrue(self.team.cancel.is_set())
        self.complete(b["id"])
        self.assertEqual(self.api("/result", dict(id=b["id"]))["status"], "cancelled")
        self.describe.assert_not_called()

    def test_parallel_and_lead_results_have_all_rows_without_raw_model_text(self):
        self.worker.return_value = dict(answer="DO NOT ECHO UNTRUSTED TEXT")
        for mode in ("lead", "parallel"):
            self.laptop.side_effect = lambda *a, **k: dict(
                answer="RR" if k.get("planning") else "ABCDBACB"
            )
            j = self.drill(mode, {"spruce": self.stamp, "birch": self.stamp})
            self.assertEqual(self.submit.call_args.args[3:6], (mode, ["spruce", "birch"], False))
            self.assertNotIn("Fixture PC", self.submit.call_args.args[2])
            self.complete(j["id"])
            result = self.api("/result", dict(id=j["id"]))
            self.assertTrue(result["complete"], result)
            self.assertEqual(result["correct"], 8)
            self.assertNotIn("DO NOT ECHO", json.dumps(result))
            self.assertEqual(
                {r["agent"] for r in result["participants"]},
                {"spruce", "birch", "local", "synthesis"},
            )
            self.assertEqual(
                sum(r["planning"] for r in result["participants"]), int(mode == "lead")
            )
        self.assertEqual(self.worker.call_count, 4)

    def test_single_selected_pc_and_wrong_format(self):
        self.worker.return_value = dict(answer="That seems fine.")
        j = self.drill("delegate", {"spruce": self.stamp})
        self.assertEqual(j["revisions"], {"spruce": self.stamp})
        self.complete(j["id"])
        result = self.api("/result", dict(id=j["id"]))
        self.assertTrue(result["complete"])
        self.assertIsNone(result["correct"])
        self.assertNotIn("That seems fine", json.dumps(result))
        self.describe.assert_called_once_with(["spruce"])
        self.worker.assert_called_once()
        self.assertEqual(self.worker.call_args.kwargs["expected_revision"], self.stamp)
        self.laptop.assert_not_called()

    def test_checks_enrollment_before_and_after_preflight(self):
        for state in ("paused", "dedicated", "expired"):
            self.roster[0]["state"] = state
            self.drill("lead", {"spruce": self.stamp}, 400)
        self.roster[0]["state"] = "enabled"
        self.drill("lead", {"spruce": "b" * 64}, 400)
        self.describe.assert_not_called()
        self.peers[0]["revision"] = "c" * 64
        self.drill("lead", {"spruce": self.stamp}, 400)
        self.describe.assert_called_once()
        self.submit.assert_not_called()

    def test_remote_pause_respected_and_local_still_works(self):
        self.team.pause_remote(True)
        self.drill("parallel", {"spruce": self.stamp}, 400)
        self.describe.assert_not_called()
        self.submit.assert_not_called()
        self.complete(self.drill()["id"])

    def test_protect_pending_requests_manual_reviews_and_chat_approvals(self):
        old = self.drill()
        self.complete(old["id"])
        job = self.team.jobs[False]
        job["review_packet"] = "pending"
        self.drill(status=400)
        self.assertEqual(job.pop("review_packet"), "pending")
        with patch.object(self.team.requests, "list", return_value=[dict(status="pending")]):
            self.drill(status=400)
        with patch.dict(self.app.approvals.pending, {"test": True}):
            self.drill(status=400)
        self.assertEqual(self.team.jobs[False]["id"], old["id"])
        self.assertEqual(self.submit.call_count, 1)

    def test_concurrent_start_does_not_queue(self):
        with self.d.lock:
            self.drill(status=400)
        self.submit.assert_not_called()

    def test_missing_local_model_preserves_previous_work_without_probing_workers(self):
        previous = dict(id="previous", status="done", answer="Existing result")
        self.team.jobs[False] = previous
        self.assets.return_value = False
        for mode in ("solo", "lead", "parallel"):
            self.drill(mode, {} if mode == "solo" else {"spruce": self.stamp}, 400)
            self.assertIs(self.team.jobs[False], previous)
        self.submit.assert_not_called()
        self.describe.assert_not_called()
        self.complete(self.drill("delegate", {"spruce": self.stamp})["id"])
        self.worker.assert_called_once()
