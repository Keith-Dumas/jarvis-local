"""Bounded, citable search results shared by the model and saved turn history."""

from __future__ import annotations

import json

from .inbox_text import message_body
from .streaming import _CONTROL_START


def nearby_snapshot(neighbor, path, *, max_chars=600):
    """Keep an R label attached to precisely the neighboring text we supply."""
    excerpt = neighbor["content"][:max_chars]
    source = {
        "source_id": "R" + neighbor["id"],
        "record_id": neighbor["id"],
        "title": neighbor["title"],
        "path": neighbor.get("path") or f"import://{neighbor['platform']}/{neighbor['id']}",
        "start_line": 1,
        "end_line": max(1, len(excerpt.splitlines())),
        "text": excerpt,
        "author": neighbor["author"],
        "role": neighbor["role"],
        "author_is_self": bool(neighbor.get("author_is_self")),
        "thread_id": neighbor["thread_id"],
        "platform": neighbor["platform"],
        "occurred_at": neighbor["occurred_at"],
        "context_kind": "nearby_message",
        "line_basis": "nearby imported message excerpt",
    }
    if len(excerpt) < len(neighbor["content"]):
        source["excerpt_truncated"] = True
        source["original_excerpt_chars"] = len(neighbor["content"])
    return source


def excerpt_start(size, length, offset):
    if type(offset) is not int or not 0 < offset < size or offset < length * 3 // 4:
        return 0
    return max(0, min(size - length, offset - length // 2))


def excerpt(source, length):
    text = source["text"]
    start = excerpt_start(len(text), length, source.get("match_offset"))
    result = {**source, "text": text[start : start + length]}
    if start:
        result["start_line"] = source.get("start_line", 1) + text.count("\n", 0, start)
        result["match_offset"] -= start
    result["end_line"] = result.get("start_line", 1) + max(0, len(result["text"].splitlines()) - 1)
    if len(result["text"]) < len(source["text"]):
        result["excerpt_truncated"] = True
        result.setdefault("original_excerpt_chars", len(source["text"]))
    return result


def _compact(value):
    """Use the same model-control escaping as quote_untrusted, with compact separators."""
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return _CONTROL_START.sub(r"\\u003c", encoded)


def _unique_rosters(sources):
    """Keep identical thread metadata on the first excerpt that actually fits."""
    rosters = {}
    result = []
    for source in sources:
        roster = source.get("conversation")
        if roster and source.get("platform") and source.get("thread_id"):
            key = (source["platform"], source["thread_id"])
            if rosters.get(key) == roster:
                source = source.copy()
                del source["conversation"]
            else:
                rosters[key] = roster
        result.append(source)
    return result


def _pack(candidates, fits):
    """Reserve a short passage for each hit in rank order, then expand together."""
    if not candidates or fits(candidates):
        return candidates
    chosen, best = [], []
    minimum = 160
    for source in candidates:
        brief = excerpt(source, minimum) if len(source["text"]) > minimum else source
        # Truncation metadata can cost more than keeping a short tail.
        if brief is not source and len(_compact(brief)) >= len(_compact(source)):
            brief = source
        if fits([*best, brief]):
            chosen.append(source)
            best.append(brief)

    # Measure the complete escaped envelope, including coverage and offsets,
    # before accepting a larger cap. Keep the last good fit across boundaries.
    low = minimum + 1
    high = max((len(source["text"]) for source in chosen), default=0)
    while low <= high:
        size = (low + high) // 2
        trial = [excerpt(s, size) if len(s["text"]) > size else s for s in chosen]
        if fits(trial):
            best = trial
            low = size + 1
        else:
            high = size - 1
    return best


def prepare_search_result(raw_result, conversation_summary, *, max_chars=6000):
    """Return valid JSON and flat snapshots only for excerpts actually supplied.

    Retrieval itself owns current/project filtering. This pure boundary helper
    never fetches additional records, relabels their IDs, or mutates its input.
    Failed results retain their original JSON values and never add evidence.
    """
    payload = json.loads(raw_result)
    if payload.get("ok") is not True:
        return _CONTROL_START.sub(r"\\u003c", raw_result), []
    results = payload["result"]
    primary, nearby = [], []
    primary_ids = {item["record_id"] for item in results if item.get("record_id")}
    seen = set()
    primary_total = len(results)
    limited = any(item.get("search_limited") for item in results)
    nearby_total = 0
    for item in results:
        source = {
            key: item[key]
            for key in (
                "source_id",
                "record_id",
                "title",
                "path",
                "start_line",
                "end_line",
                "text",
                "author",
                "role",
                "author_is_self",
                "thread_id",
                "platform",
                "occurred_at",
                "kind",
                "line_basis",
                "search_limited",
                "partial_match",
                "has_more",
                "match_offset",
            )
            if key in item
        }
        # The generated header duplicates the attribution fields. Spend scarce
        # excerpt space on actual words, keeping the indexed line coordinates.
        body = message_body(item)
        prefix = len(item["text"]) - len(body)
        if prefix:
            source["text"] = body
            source["start_line"] = item.get("start_line", 1) + item["text"].count("\n", 0, prefix)
            if "match_offset" in source:
                source["match_offset"] = max(0, source["match_offset"] - prefix)
        if item.get("conversation"):
            source["conversation"] = conversation_summary(item["conversation"], limit=400)
        if body and source["source_id"] not in seen:
            primary.append(excerpt(source, 1400))
            seen.add(source["source_id"])
        for neighbor in item.get("context", []):
            label = "R" + neighbor["id"]
            if label in seen:
                continue
            seen.add(label)
            nearby_total += 1
            if neighbor["id"] not in primary_ids:
                nearby.append(nearby_snapshot(neighbor, item["path"]))

    overlaps = nearby_total - len(nearby)

    def encode(hits, context):
        supplied = hits + context
        return _compact(
            {
                "ok": True,
                "result": supplied,
                "coverage": {
                    **({"search_limited": True} if limited else {}),
                    "primary_returned": primary_total,
                    "primary_supplied": len(hits),
                    "nearby_returned": nearby_total,
                    "nearby_supplied": len(context),
                    **({"nearby_also_primary": overlaps} if overlaps else {}),
                    "omitted_primary": primary_total - len(hits),
                    "omitted_nearby": nearby_total - len(context),
                    "truncated_excerpts": sum(bool(s.get("excerpt_truncated")) for s in supplied),
                    "basis": "Only the labelled excerpts in result were supplied; omissions are not evidence of absence.",
                },
            }
        )

    hits = _pack(primary, lambda rows: len(encode(_unique_rosters(rows), [])) <= max_chars)
    hits = _unique_rosters(hits)
    context = _pack(nearby, lambda rows: len(encode(hits, rows)) <= max_chars)
    prepared = encode(hits, context)
    if len(prepared) > max_chars:
        raise ValueError("Search evidence budget is too small for its coverage notice")
    return prepared, hits + context
