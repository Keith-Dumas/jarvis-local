"""Small offline regression cases for research clipping and source comparisons."""

import json
import unittest
from unittest.mock import patch

from jarvis import web_research as research


def source(index, body, read=True):
    return {
        "title": f"Report {index}",
        "url": f"https://station{index}.org/",
        "read": read,
        "excerpt": body,
    }


class ResearchPacking(unittest.TestCase):
    def test_roomy_packet_skips_repeated_analysis_and_keeps_conflicts(self):
        rows = [
            source(1, "Amber Lake summer depth measured 30 meters."),
            source(2, "Amber Lake summer depth measured 40 meters."),
            source(3, "Amber Lake summer depth measured 32 meters.", False),
        ]
        with patch.object(research, "_crosscheck", wraps=research._crosscheck) as check:
            packet = research._packet(rows, 1, 36000)
        self.assertEqual(check.call_count, 1)
        evidence = json.loads(packet["evidence"].split("\n", 1)[1])
        self.assertEqual(evidence[0]["discrepancy"], [2])
        self.assertEqual(evidence[1]["discrepancy"], [1])
        self.assertNotIn("discrepancy", evidence[2])
        self.assertEqual(packet["stats"]["checks"], 1)

    def test_both_comparison_keys_and_two_digit_references_fit(self):
        rows = [
            source(
                i,
                f"Amber Lake summer station{i} measured depth {i % 3 + 10} meters. "
                + (f'Layer{i} "snow" \\ thick ice. ' * 50),
            )
            for i in range(12)
        ]
        for budget in (6900, 7700, 8000, 8520, 12800):
            packet = research._packet(rows, 2, budget)
            self.assertLessEqual(len(packet["evidence"]), budget)
            records = json.loads(packet["evidence"].split("\n", 1)[1])
            self.assertEqual(len(records), 12)
            self.assertIn(10, records[0]["compare"])
            self.assertIn(12, records[0]["discrepancy"])
            self.assertIn(7, records[0]["compare"])
            self.assertEqual(packet["stats"]["checks"], 66)

    def test_unrelated_units_and_multiple_values_do_not_hide_conflict(self):
        context = {"measured", "system", "memory"}
        left = [(24, context), (48, context)]
        right = [(24, context), (48, context)]
        self.assertEqual(research._compare_unit(left, right), (True, False))
        self.assertEqual(research._compare_unit(left[:1], right[1:]), (True, True))
        self.assertEqual(research._compare_unit(left, [(24, {"other"})]), (False, False))
