"""Review prompts must still fit after quoting and instructions are added."""

import json
import random
import unittest

from jarvis import agent_lead, agents


class ReviewBounds(unittest.TestCase):
    def test_bounded_random_reviews(self):
        rng = random.Random(42)
        for i in range(1200):
            phone, compact, tools = (bool(i & bit) for bit in (1, 2, 4))
            limit = 12000 if phone else 20000
            max_user = 5000 if phone else 12000
            text = rng.choice(["\\", "\t", "\r", "\x01", "👨", "字", '"', "x", "\n"]) * rng.randint(
                1, 6200
            )
            intro = agents._worker_prefix(compact, tools) + agents._review_intro("z" * max_user)
            quoted = agents._review_quote(text, limit - len(intro))
            self.assertLessEqual(len(intro + quoted), limit)
            decoded = json.loads(quoted)
            if decoded != text:
                self.assertTrue(decoded.endswith(" … [excerpt]"))
                self.assertTrue(text.startswith(decoded.removesuffix(" … [excerpt]")))
            else:
                self.assertEqual(quoted, json.dumps(text, ensure_ascii=False))

    def test_role_with_instructions_fits_phone(self):
        for role in agent_lead.ROLES:
            self.assertLessEqual(
                len(
                    agents._worker_prefix(True, True) + agent_lead.worker_prompt("x" * 11000, role)
                ),
                12000,
            )

    def test_reject_oversized_phone_before_probes(self):
        from unittest.mock import Mock

        app = Mock(token="secret-one", agent_token="secret-two")
        team = agents.Team.__new__(agents.Team)
        team.app = app
        with self.assertRaisesRegex(ValueError, "iPhone"):
            team.start("X" * 12000, "review", ["iphone"])
        app.learning.yield_to_chat.assert_not_called()
