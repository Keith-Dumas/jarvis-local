"""Offline comparison of evidence views. No provider or model calls.

Use .venv/bin/python scripts/benchmark_adaptive_research.py. The score is
source-aligned passage retention. It cannot measure an LLM's answer quality,
time to first token, generated token count or end-to-end speed.
"""

import json
import statistics
from time import perf_counter

from jarvis import web_research as planner

# Each expected passage is kept verbatim in a known source. Some questions
# deliberately need an entire article, a correction, or two conflicting claims.
CASES = (
    ("Which compiler flag enables trace output?", "Compiler trace output uses --inspect."),
    ("Which module handles UTF-8 streams?", "The module that handles UTF-8 streams is iolib."),
    ("What is the default retry interval?", "The default retry interval is 25 seconds."),
    ("When did asynchronous support ship?", "Asynchronous support shipped on 1 May 2025."),
    ("Which headers allow public caching?", "Headers for public caching use max-age=600."),
    ("Which transport supports duplex connections?", "Duplex connections use the pipe transport."),
    ("How many samples were excluded?", "Seven samples were excluded from the final report."),
    ("Where is the new field office?", "The new field office moved to Birch Harbour."),
    ("What is the spring minimum temperature?", "Spring minimum temperature was −8 °C."),
    ("What weight triggered the alert?", "The alert triggered at a weight of 0.37 kg."),
    ("Which branch controls token expiry?", "Token expiry runs from the session branch."),
    ("Who directed the sensor study?", "The sensor study was directed by Émilie Roy."),
    ("Which wind direction prevailed?", "The prevailing wind direction was southwest."),
    ("When did the new permit expire?", "The new permit expired Tuesday at noon."),
    ("What replaced the older certificate format?", "A binary format replaced the certificate."),
    ("What is the maximum parcel length?", "Maximum parcel length is 2.5 m."),
    ("What is the latest port advisory?", "The latest port advisory was revoked."),
    ("What is the system memory threshold?", "The system memory threshold is 18 GiB."),
    ("Compare station rainfall totals", "The station rainfall total was 86 mm."),
    ("Check the island surface area", "The island surface area was 5 million acres."),
    ("Which safety instructions were revised?", "Only the handling instructions were revised."),
    ("Explain the building access procedure", "The access procedure requires identification."),
    ("What is the report summary?", "The report summary describes groundwater recharge."),
    ("https://survey.org/read", "A still photograph explains the concept."),
)
TEXT = (
    "Readers can request additional copies from the visitor centre.",
    "The introduction covers the history of the project and its partners.",
    "A second committee collects photographs from volunteers.",
    "The library maintains a catalogue of previous publications.",
    "Staff members maintain an alphabetical index of correspondence.",
    "The report includes a map of regional offices and meeting rooms.",
    "Visitors can reserve a desk in the reference room on weekdays.",
    "The last appendix lists the authors and their affiliations.",
    "The journal publishes additional discussion in the winter issue.",
    "This material is distributed under a public licence.",
    "Translations appear in a separate document.",
    "The archive includes background notes for further reading.",
)


def fixture(i, query, fact):
    direct = query.startswith("https://")
    size = 1 if direct else (16 if i % 5 == 0 else 8)
    target = (i * 5 + 1) % size + 1
    expected = {target: fact}
    if i in (18, 19):
        expected[1 if target != 1 else 2] = fact.replace("86 mm", "71 mm").replace(
            "5 million", "7 million"
        )
    sources = []
    for n in range(1, size + 1):
        paragraphs = TEXT[n % len(TEXT) :] + TEXT[: n % len(TEXT)]
        if (i + n) % 4 == 1:
            # Dense source that intentionally sends the full data to each reader.
            paragraphs = tuple(f"Station {n} record {j}. " + t for j, t in enumerate(paragraphs))
        lines = list(paragraphs + paragraphs)
        at = (1, 13, 19, 7)[i % 4]
        if n in expected:
            lines.insert(at, expected[n])
        else:
            lines.insert(1, " ".join(query.strip("?").split()[1:]) + " is under review.")
        sources.append(
            {
                "title": f"Bulletin {n}",
                "url": query if direct else f"https://bulletin-{n}.org/reading",
                "read": True,
                "excerpt": " ".join(lines),
            }
        )
    return planner._packet(sources, 0 if direct else 2, 36000), expected


def check(packet, expected):
    records = json.loads(packet["evidence"][len(planner.NOTICE) :])
    by_source = {r["source"]: r["excerpt"] for r in records}
    return all(fact in by_source.get(n, "") for n, fact in expected.items())


def main():
    results = {
        key: {"retained": 0, "ids": 0, "chars": 0, "peer_chars": 0}
        for key in ("full", "fixed_6000", "adaptive")
    }
    elapsed = []
    for i, (query, fact) in enumerate(CASES):
        full, expected = fixture(i, query, fact)
        assert check(full, expected), query
        start = perf_counter()
        view = planner.select(full, query)
        elapsed.append((perf_counter() - start) * 1000)
        fixed = planner.fit(full, 6000)
        for key, packet in (("full", full), ("fixed_6000", fixed), ("adaptive", view)):
            scores = results[key]
            scores["retained"] += check(packet, expected)
            scores["ids"] += packet["sources"] == full["sources"]
            scores["chars"] += len(packet["evidence"])
            scores["peer_chars"] += len(planner.lane(packet, 1))
    print(
        json.dumps(
            {
                "questions": len(CASES),
                **results,
                "median_selection_ms": round(statistics.median(elapsed), 3),
            },
            indent=2,
        )
    )
    if results["adaptive"]["retained"] != len(CASES) or results["adaptive"]["ids"] != len(CASES):
        raise SystemExit("Lost a source or a reference answer")


if __name__ == "__main__":
    main()
