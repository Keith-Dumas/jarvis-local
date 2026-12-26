"""Offline tests for the on-controller research view and full-packet fallback."""

import copy
import json
import threading
import unittest
from unittest.mock import patch

from jarvis import web_research as planner
from jarvis import web_search
from jarvis.agent import JarvisAgent

TOPIC = "Amber Lake depth"
FILLER = "The library maintains an alphabetical catalogue of correspondence and maps. " * 12


def source(n, fact, read=True):
    return {
        "url": f"https://station-{n}.org/reading",
        "title": f"Weather bulletin {n}",
        "read": read,
        "excerpt": (FILLER + fact + " " + FILLER).strip() if read else fact,
    }


def rows(text):
    return json.loads(text.removeprefix(planner.NOTICE))


def packet():
    return planner._packet(
        [source(n, f"Amber Lake depth reached marker-{n}.") for n in range(1, 9)], 2, 32000
    )


class AdaptiveResearch(unittest.TestCase):
    def test_extracts_deep_facts_without_mutating_full_evidence(self):
        full = packet()
        copy_before = copy.deepcopy(full)
        view = web_search.select_research(full, TOPIC)
        self.assertEqual(full, copy_before)
        self.assertLess(len(view["evidence"]), len(full["evidence"]) * 0.7)
        self.assertEqual(view["sources"], full["sources"])
        for source_row in rows(view["evidence"]):
            self.assertIn(f"marker-{source_row['source']}.", source_row["excerpt"])
        # The occasional follow-up that needs every paragraph uses the old packet.
        self.assertIs(planner.select(full, "Summarize the entire Amber Lake report"), full)
        self.assertEqual(planner.select(view, TOPIC)["evidence"], view["evidence"])

    def test_lane_visibility_and_refit_keep_original_citations(self):
        full = packet()
        view = web_search.select_research(full, TOPIC)
        for candidate in (view, web_search.fit_research(view, 3120)):
            for i in (0, 1):
                lane = rows(web_search.research_lane(candidate, i))
                visible = {r["source"] for r in lane}
                self.assertEqual(visible, set(range(1 + i, len(candidate["sources"]) + 1, 2)))
                for r in lane:
                    self.assertEqual(r["url"], full["sources"][r["source"] - 1]["url"])
                    for key in ("compare", "discrepancy"):
                        self.assertLessEqual(set(r.get(key, [])), visible)

    def test_preserves_corrections_numbers_names_and_neighboring_sentences(self):
        facts = [
            "The totals are provisional.",
            "Amber Lake depth measurements resumed.",
            "Consult the western marker for local conditions.",
            "It was revised after rainfall.",
            "Unless otherwise indicated, use dry conditions.",
            "The contact is Émile Martin.",
            "The earlier estimate was 14.5 meters.",
        ]
        body = " ".join(facts[:3]) + " " + FILLER + (" " + FILLER).join(facts[3:])
        full = planner._packet([source(1, body)], 0, 32000)
        view = planner.select(full, TOPIC)
        self.assertLess(len(view["evidence"]), len(full["evidence"]))
        visible = rows(view["evidence"])[0]["excerpt"]
        for fact in facts:
            self.assertIn(fact, visible)

    def test_conflicts_snippets_and_unmatched_articles_keep_full_excerpts(self):
        items = [
            source(1, "Amber Lake depth measurements reached 33 meters."),
            source(2, "Amber Lake depth measurements reached 42 meters."),
            source(3, "Official bulletin update.", False),
            source(4, "The linguistically distinct bulletin is available to readers."),
            source(5, "An Amber Lake depth table is available."),
        ]
        full = planner._packet(items, 1, 32000)
        original = rows(full["evidence"])
        self.assertEqual(original[0]["discrepancy"], [2])
        selected = rows(planner.select(full, TOPIC)["evidence"])
        self.assertEqual(selected[0]["discrepancy"], [2])
        self.assertEqual(selected[1]["discrepancy"], [1])
        for old, new in zip(original[:4], selected[:4], strict=True):
            self.assertEqual(old["excerpt"], new["excerpt"])
        self.assertLess(len(selected[4]["excerpt"]), len(original[4]["excerpt"]))

    def test_new_discrepancy_resets_to_original(self):
        full = packet()

        def conflict(records):
            records[0]["discrepancy"] = [2]
            return 1

        with patch.object(planner, "_crosscheck", side_effect=conflict):
            self.assertIs(planner.select(full, TOPIC), full)

    def test_broad_unfocused_and_link_only_requests_skip_reduction(self):
        full = packet()
        for term in (
            "",
            "Lake",
            "rust ownership",
            "https://research.org/amber/lake",
            "Explain Amber Lake depth",
            "Amber Lake depth overview",
        ):
            with self.subTest(term=term):
                self.assertIs(planner.select(full, term), full)
        tiny = planner._packet([source(3, "Amber Lake depth.", False)], 2, 1000)
        self.assertIs(planner.select(tiny, TOPIC), tiny)

    def test_owner_uses_focused_evidence_without_another_search(self):
        full = packet()
        with patch.object(web_search, "research", return_value=full) as search:
            evidence, links, stats = JarvisAgent._research_evidence(
                TOPIC, threading.Event(), 36000, lambda _: None
            )
        search.assert_called_once()
        selected = planner.select(full, TOPIC)
        self.assertEqual(evidence, selected["evidence"] + "\n\nUser question:\n")
        self.assertEqual(links, full["sources"])
        self.assertEqual(stats, selected["stats"])
        self.assertLess(len(evidence), len(full["evidence"]))

    def test_rejects_bad_source_before_selection(self):
        full = packet()
        full["sources"][0]["url"] = "http://localhost/"
        with (
            patch.object(web_search, "research", return_value=full),
            patch.object(web_search, "select_research") as select,
            self.assertRaises(ValueError),
        ):
            JarvisAgent._research_evidence(TOPIC, threading.Event(), 36000, lambda _: None)
        select.assert_not_called()
