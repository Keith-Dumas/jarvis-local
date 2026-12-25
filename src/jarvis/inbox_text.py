"""Distinguish the importer's generated message lines from authored text.

ImportService._commit writes six fields and a blank line before the body.
iter_chunks strips trailing whitespace and can repeat the last two lines
(Time and the blank line) when a long first body line needs its own chunk.
Only remove a prefix once. A sender can legitimately quote the same header.
"""

# SQL for chunks c and import_records r. CASE avoids fetching message text or
# building strings for the normal case, where the chunk extends into line 8.
# IS NOT also retains any rows with incomplete metadata from older imports.
_TIME_SQL = "('Time: ' || coalesce(nullif(r.occurred_at,''),'unknown'))"
HAS_CONTENT_SQL = f"""(
    CASE WHEN c.end_line=7 AND r.kind='message' THEN
        CASE
            WHEN c.ordinal=0 AND c.start_line=1 THEN
                c.text IS NOT (
                    'Title: ' || r.title || char(10) ||
                    'Platform: ' || r.platform || char(10) ||
                    'Kind: message' || char(10) ||
                    'Author: ' || r.author || char(10) ||
                    'Role: ' || r.role || char(10) || {_TIME_SQL})
            WHEN c.ordinal=1 AND c.start_line=6 THEN c.text IS NOT {_TIME_SQL}
            ELSE 1
        END
    ELSE 1 END
)"""


def message_body(item):
    """Strip a verified importer prefix, preserving every subsequent line."""
    text = item["text"]
    if item.get("kind") != "message":
        return text
    ordinal, start = item.get("ordinal"), item.get("start_line")
    if ordinal == 0 and start in (None, 1):
        fields = ("title", "platform", "author", "role")
        if any(item.get(key) is None for key in fields):
            return text
        prefix = (
            f"Title: {item['title']}\nPlatform: {item['platform']}\nKind: message\n"
            f"Author: {item['author']}\nRole: {item['role']}\n"
        )
    elif ordinal == 1 and start == 6:
        prefix = ""
    else:
        return text
    prefix += f"Time: {item.get('occurred_at') or 'unknown'}"
    if start is not None and item.get("end_line") == 7 and text == prefix:
        return ""
    return text.removeprefix(prefix + "\n\n")
