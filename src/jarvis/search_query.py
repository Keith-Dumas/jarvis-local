"""Literal FTS terms, excluding common English question framing."""

import re

STOP_WORDS = frozenset(
    "a an the and or is are was were be been being do does did i me my mine we our "
    "you your it its this that these those what which who when where why how can could "
    "would should will shall to for of in on at by from with about please tell show "
    "have has had am".split()
)


def expression(query, operator="OR"):
    # Strip generic question framing while retaining named speakers and topics.
    query = re.sub(
        r"^\s*what (?:does|did) (?:the|my) (?:exported )?(?:message|record|export) (?:say|show) about\s+",
        "",
        query,
        flags=re.I,
    )
    words = re.findall(r"[\w'-]+", query, flags=re.UNICODE)
    words = list(dict.fromkeys(w for w in words if w.lower() not in STOP_WORDS))[:20]
    return f" {operator} ".join('"' + w.replace('"', '""') + '"' for w in words)


class SearchLimit(ValueError):
    """A temporary limit is different from a successful search with no matches."""

    def __init__(self):
        super().__init__(
            "The library search reached a time or lock limit. Results are inconclusive. "
            "Try a more specific term."
        )
