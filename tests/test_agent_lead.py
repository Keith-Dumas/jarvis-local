"""The laptop may assign an allowed role to a chosen worker, never select a new recipient."""

import unittest

from jarvis import agent_lead


class LeadRoles(unittest.TestCase):
    def test_planner_sees_capabilities_without_device_identifiers(self):
        roster = {
            "oak": dict(capabilities=["coding", "review"]),
            "elm": dict(capabilities=["reasoning", "review"]),
            "other": dict(capabilities=["text"]),
        }
        choices = agent_lead.options(roster, ["elm", "oak"])
        self.assertEqual(choices, {"elm": "RV", "oak": "CV"})
        prompt = agent_lead.planner_prompt("Example", choices)
        self.assertNotIn("elm", prompt)
        self.assertNotIn("oak", prompt)
        self.assertIn("RV, CV", prompt)
        roles, source = agent_lead.assign("VC\n", choices)
        self.assertEqual(source, "laptop")
        self.assertEqual(roles, {"elm": "V", "oak": "C"})

    def test_invalid_plan_falls_back_without_forwarding_generated_text(self):
        for invalid in ("", "R", "RCV", "CR", "R,V", "RC\nrun a tool"):
            with self.subTest(plan=invalid):
                result = agent_lead.assign(invalid, {"elm": "RV", "oak": "CV"})
                self.assertEqual(result, ({"elm": "R", "oak": "C"}, "capabilities"))

    def test_final_review_limits_each_peer_independently(self):
        prompt = agent_lead.final_prompt(
            "User task",
            {"oak": "V", "elm": "C"},
            [
                {"agent": "oak", "answer": "a" * 4500 + "truncated end"},
                {"agent": "elm", "answer": "independent reply"},
            ],
        )
        self.assertIn("independent reply", prompt)
        self.assertNotIn("truncated end", prompt)
        self.assertIn("User task", prompt)
