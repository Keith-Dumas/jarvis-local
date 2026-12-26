"""Line and citation fidelity at native splitter boundaries, using generated text."""

import random
import tracemalloc
import unittest
from unittest.mock import patch

from jarvis import ingestion

SEPARATORS = ("\r\n", "\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


def reference_pieces(text, size):
    # The simple, whole-document specification is only suitable for small fixtures.
    for number, line in enumerate(text.splitlines(), 1):
        for start in range(0, max(1, len(line)), size):
            yield number, line[start : start + size]


class LinePieceTests(unittest.TestCase):
    def test_all_separators_and_empty_lines_at_every_block_offset(self):
        for sep in SEPARATORS:
            for offset in range(24):
                text = "p\n" + "x" * offset + sep + sep + "π🦀\r\n" * 10 + sep
                with (
                    self.subTest(sep=sep, offset=offset),
                    patch.object(ingestion, "_LINE_BLOCK", 24),
                ):
                    self.assertEqual(
                        list(ingestion._line_pieces(text, 3)), list(reference_pieces(text, 3))
                    )

    def test_citations_and_overlap_match_splitlines(self):
        randomizer = random.Random(4567)
        tokens = (*SEPARATORS, "α" * 5, "次", "🦀", " ", "x" * 50, "zz\r\n")
        for _ in range(350):
            text = "".join(randomizer.choices(tokens, k=randomizer.randrange(60)))
            size = randomizer.choice([1, 2, 4, 11, 30, 100])
            overlap = randomizer.choice([0, 1, 2, 8])
            block = randomizer.choice([1, 2, 3, 9, 23, 64])
            with patch.object(ingestion, "_line_pieces", reference_pieces):
                expected = list(ingestion.iter_chunks(text, size, overlap))
            with patch.object(ingestion, "_LINE_BLOCK", block):
                self.assertEqual(list(ingestion.iter_chunks(text, size, overlap)), expected)

    def test_fallback_preserves_long_line_number_and_partial_tail(self):
        block = ingestion._LINE_BLOCK
        for body in ("x" * (block * 3), "é\x85" * block):
            for tail in ("", "\r\n", "\vπ\u2028end"):
                text = "prefix\n" + body + tail
                for size in (128, 1400, block, block + 1):
                    self.assertEqual(
                        list(ingestion._line_pieces(text, size)), list(reference_pieces(text, size))
                    )

    def test_first_yield_uses_one_bounded_native_block(self):
        lengths = []

        class Observed(str):
            def __getitem__(self, key):
                value = super().__getitem__(key)
                lengths.append(len(value))
                return value

        block = ingestion._LINE_BLOCK
        pieces = ingestion._line_pieces(Observed("🌲\r\n" * block), 1400)
        self.assertEqual(next(pieces), (1, "🌲"))
        self.assertEqual(len(lengths), 1)
        self.assertLessEqual(lengths[0], block)

    def test_large_input_has_bounded_temporary_space(self):
        if tracemalloc.is_tracing():
            self.skipTest("Another profiler owns tracemalloc")
        for text in ("🍏\n" * (1 << 20), "x" * (4 << 20), "🍏\r" * (1 << 20)):
            tracemalloc.start()
            try:
                chunks = ingestion.iter_chunks(text)
                for _ in range(32):
                    next(chunks)
                peak = tracemalloc.get_traced_memory()[1]
                chunks.close()
            finally:
                tracemalloc.stop()
            self.assertLess(peak, 2 << 20)


if __name__ == "__main__":
    unittest.main()
