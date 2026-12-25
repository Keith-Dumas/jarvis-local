"""Bounded, local-only change descriptions for pending file approvals."""

from __future__ import annotations

from difflib import SequenceMatcher

MAX_BYTES = 256 * 1024
MAX_LINES = 2_000
MAX_ROWS = 100
MAX_WIDTH = 240
MAX_CHARS = 10_000


def _lines(text):
    # Split only on LF. Keep CRLF and missing final newlines observable.
    parts = text.split("\n")
    return [line + "\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _row(kind, old, new, line):
    ending = ""
    if line.endswith("\r\n"):
        line, ending = line[:-2], "CRLF"
    elif line.endswith("\n"):
        line = line[:-1]
    else:
        ending = "No final newline"
    return {"kind": kind, "old": old, "new": new, "text": line, "ending": ending}


def _rows(groups, before, after):
    for number, group in enumerate(groups):
        if number:
            yield {"kind": "gap"}
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for i in range(i1, i2):
                    yield _row("context", i + 1, j1 + 1 + i - i1, before[i])
            if tag in ("replace", "delete"):
                for i in range(i1, i2):
                    yield _row("delete", i + 1, None, before[i])
            if tag in ("replace", "insert"):
                for j in range(j1, j2):
                    yield _row("add", None, j + 1, after[j])


def _limit(review, rows):
    remaining = MAX_CHARS
    for row in rows:
        if len(review["rows"]) >= MAX_ROWS or remaining <= 0:
            review["truncated"] = True
            break
        if "text" in row:
            length = min(remaining, MAX_WIDTH)
            if len(row["text"]) > length:
                row["text"] = row["text"][: length - 1] + "…"
                review["truncated"] = True
            remaining -= len(row["text"])
        review["rows"].append(row)
    return review


def describe(before_size: int | None, before: bytes | None, proposed: str) -> dict:
    """Only return display data. A partial preview never implies a complete diff."""
    size = len(proposed.encode("utf-8"))
    review = {
        "create": before_size is None,
        "before": before_size,
        "after": size,
        "added": None,
        "removed": None,
        "rows": [],
        "truncated": False,
        "unchanged": False,
        "notice": "",
    }
    prior = ""
    if before_size is not None:
        try:
            if before is None:
                review["notice"] = "The original exceeds 256 KiB. Only proposed text is shown."
            elif b"\x00" in before:
                review["notice"] = "Replacing a binary file. Only proposed text is shown."
            else:
                prior = before.decode("utf-8")
        except UnicodeDecodeError:
            review["notice"] = "Replacing a non-UTF-8 file. Only proposed text is shown."
    if not review["notice"] and prior == proposed:
        review.update(unchanged=before_size is not None, added=0, removed=0)
        return review
    if not review["notice"] and (
        size > MAX_BYTES or prior.count("\n") >= MAX_LINES or proposed.count("\n") >= MAX_LINES
    ):
        review["notice"] = "Too large to compare line by line. Only proposed text is shown."
    if review["notice"]:
        # Bound the number and length of substrings even for a million newline characters.
        prefix = proposed[:MAX_CHARS]
        review["truncated"] = len(prefix) < len(proposed)
        if review["truncated"] and not prefix.endswith("\n"):
            prefix += "\n"
        return _limit(
            review, (_row("proposed", None, i, line) for i, line in enumerate(_lines(prefix), 1))
        )
    left, right = _lines(prior), _lines(proposed)
    groups = list(SequenceMatcher(None, left, right).get_grouped_opcodes(n=2))
    added = removed = 0
    for group in groups:
        for tag, i1, i2, j1, j2 in group:
            if tag != "equal":
                added += j2 - j1
                removed += i2 - i1
    review.update(added=added, removed=removed)
    return _limit(review, _rows(groups, left, right))
