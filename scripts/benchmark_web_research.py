"""Time only local processing of synthetic research pages. No network, models or files.

Run with the installed JARVIS Python on each revision. Compare the SHA-256 digest
of the full evidence, links and counters before comparing the median timings.
"""

import argparse
import hashlib
import json
from statistics import median
from time import perf_counter

from jarvis import web_research

PROSE = (
    "The field team studied wildlife and vegetation near the lake. Most migrating birds "
    "arrive near the research station in the springtime. Section {n} location {i}.",
    "Light scattered near the edge of the water caused an instrument calibration error. "
    "Technical review of field changes in section {i} station {n} evidence, methodology "
    "and supplementary readings are available for review.",
)
MIXED = (
    "Climate report {i} from research station {n}. The observed maximum depth of nearby "
    "Amber Lake is {m} meters. Annual precipitation averaged {m} percent higher than "
    "regional levels. This shoreline may change as winter approaches.",
    "Researchers can observe seasonal lake temperatures at their local monitoring stations. "
    "The program has been available for {i} years. Meteorologists issue warnings when "
    "conditions worsen. Survey section {n}.",
    *PROSE,
)
DENSE = ("Trial {i} in station {n} observed {m} meters, {m} meters, {m} meters, {m} meters.",)


def trial(length, lines, repeats):
    pages = [
        "\n".join(
            lines[i % len(lines)].format(n=n, i=i, m=(i + 4 * n) % 119 + 10)
            for i in range(length // 60 + 1)
        )[:length]
        for n in range(12)
    ]

    def read(url, **_):
        return pages[int(url.rsplit("/", 1)[1]) % 12]

    samples = []
    for iteration in range(repeats + 1):
        offsets = iter((0, 12, 24))

        def search(term, **_):
            start = next(offsets)
            return [
                dict(
                    url=f"https://station{i}.org/{i}",
                    title=f"Survey {i}",
                    snippet=f"Amber Lake depth survey report {i}. Observer data and instruments.",
                )
                for i in range(start, start + 12)
            ]

        start = perf_counter()
        result = web_research.run(
            "Amber Lake maximum depth",
            cancel=None,
            progress=None,
            budget=36_000,
            search=search,
            read=read,
            safe_url=lambda _: True,
            public_link=str,
            technical=False,
        )
        elapsed = perf_counter() - start
        if not iteration:
            expected = result
        else:
            if result != expected:
                raise RuntimeError("Research result varied within the benchmark")
            samples.append(elapsed * 1_000)
    digest = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
    return {"median_ms": round(median(samples), 3), "sha256": digest, **expected["stats"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Provide a positive repetition count.")
    for key, chars, lines in (
        ("prose", 18000, PROSE),
        ("mixed", 18000, MIXED),
        ("large", 200000, MIXED),
        ("dense", 18000, DENSE),
    ):
        print(json.dumps({"case": key, **trial(chars, lines, args.repeats)}), flush=True)


if __name__ == "__main__":
    main()
