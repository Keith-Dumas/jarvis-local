"""Bounded, citable search results shared by the model and saved turn history."""

from __future__ import annotations

import json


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


def _excerpt(source, length):
    result = {**source, "text": source["text"][:length]}
    result["end_line"] = result.get("start_line", 1) + max(0, len(result["text"].splitlines()) - 1)
    if len(result["text"]) < len(source["text"]):
        result["excerpt_truncated"] = True
        result.setdefault("original_excerpt_chars", len(source["text"]))
    return result


def prepare_search_result(raw_result, conversation_summary, *, max_chars=6000):
    """Return valid JSON and flat snapshots only for excerpts actually supplied.

    Retrieval itself owns current/project filtering. This pure boundary helper
    never fetches additional records, relabels their IDs, or mutates its input.
    Failed tool results pass through unchanged so failure semantics stay intact.
    """
    payload = json.loads(raw_result)
    if payload.get("ok") is not True:
        return raw_result, []
    results = payload["result"]
    candidates = []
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
            )
            if key in item
        }
        if item.get("conversation"):
            source["conversation"] = conversation_summary(item["conversation"], limit=400)
        if source["source_id"] not in seen:
            candidates.append((False, _excerpt(source, 1400)))
            seen.add(source["source_id"])
        for neighbor in item.get("context", []):
            label = "R" + neighbor["id"]
            if label in seen:
                continue
            seen.add(label)
            nearby_total += 1
            candidates.append((True, nearby_snapshot(neighbor, item["path"])))

    supplied = []
    supplied_k = supplied_r = 0

    def encode():
        return json.dumps(
            {
                "ok": True,
                "result": supplied,
                "coverage": {
                    **({"search_limited": True} if limited else {}),
                    "primary_returned": primary_total,
                    "primary_supplied": supplied_k,
                    "nearby_returned": nearby_total,
                    "nearby_supplied": supplied_r,
                    "omitted_primary": primary_total - supplied_k,
                    "omitted_nearby": nearby_total - supplied_r,
                    "truncated_excerpts": sum(bool(s.get("excerpt_truncated")) for s in supplied),
                    "basis": "Only the labelled excerpts in result were supplied; omissions are not evidence of absence.",
                },
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    for nearby, source in candidates:
        # Include each ranked primary followed by its immediate conversation
        # context. Deduplication prevents overlapping neighborhoods crowding out
        # later matches. Re-encode coverage on every fit attempt; never slice JSON.
        supplied.append(source)
        supplied_k += not nearby
        supplied_r += nearby
        if len(encode()) <= max_chars:
            continue
        low, high, best = min(160, len(source["text"])), len(source["text"]), None
        while low <= high:
            middle = (low + high) // 2
            supplied[-1] = _excerpt(source, middle)
            if len(encode()) <= max_chars:
                best = supplied[-1]
                low = middle + 1
            else:
                high = middle - 1
        if best is not None:
            supplied[-1] = best
        else:
            supplied.pop()
            supplied_k -= not nearby
            supplied_r -= nearby
    prepared = encode()
    if len(prepared) > max_chars:
        raise ValueError("Search evidence budget is too small for its coverage notice")
    return prepared, supplied
