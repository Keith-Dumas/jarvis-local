"""Exact web text and query matching across long paragraphs and Unicode."""

import random
import re
import unittest

from jarvis import web_research as research


def reference_blocks(text):
    for line in re.split(r"[\r\n]+", text):
        line = " ".join(research._BAD.sub(" ", line).replace("<", "‹").replace(">", "›").split())
        while len(line) > 720:
            pos = max(line.rfind(". ", 300, 720), line.rfind(" ", 550, 720))
            end = 720 if pos < 0 else pos + 1
            yield line[:end].strip()
            line = line[end:]
        if line.strip():
            yield line.strip()


class TextRanking(unittest.TestCase):
    def test_long_paragraph_keeps_exact_splits_and_cleans_control_text(self):
        for content in (
            "a" * 199999,
            "  ".join("zone" + str(i) for i in range(12000)),
            "\r\n" * 20000,
            "\r\n\n".join("a" * i + ". \n" + "b " * i for i in (300, 550, 719, 720, 721)),
            "ß <|system|> \u200e \u2067 café \u2028 你好.\rää   \x00٣٢" * 100,
        ):
            self.assertEqual(list(research._blocks(content)), list(reference_blocks(content)))

    def test_no_word_fragments_or_false_negatives(self):
        chunks = [
            "pathlib.Path.walk() isn't the same thing as walking.",
            "A mother-in-law called. Mother, here is the law.",
            "ä Ä Düsseldorf STRAẞE \u2019 l’été, s.t. naive values",
            "αβ_gamma 中文 網路",
            "alpha, beta-gamma CARBIDE carbon. carbon   diamond",
            "a+b#c water.ice 54.9",
        ]
        for words in ("law", "mother", "path path.walk", "walking", "alpha gamma", "中文", "a+b#c"):
            terms = research._terms(words)
            expected = [terms.intersection(research._WORD.findall(s.casefold())) for s in chunks]
            self.assertEqual([set(group) for group in research._matches(chunks, terms)], expected)

    def test_randomized_tokenization_including_wide_queries(self):
        rng = random.Random(481)
        for i in range(100):
            chunks = [
                "".join(rng.choices(" ab_ab cd.-'’+#2Åéß0α◉文", k=rng.randint(1, 220)))
                for _ in range(8)
            ]
            vocab = sorted(research._terms(" ".join(chunks)))
            terms = set(rng.sample(vocab, min(i % 20, len(vocab))))
            expected = [terms.intersection(research._WORD.findall(s.casefold())) for s in chunks]
            self.assertEqual([set(group) for group in research._matches(chunks, terms)], expected)
