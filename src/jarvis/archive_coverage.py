"""Report what local archives actually contributed to the index."""

import sqlite3
from tarfile import TarError
from time import monotonic
from zipfile import BadZipFile

from .identity import OWNER_AUTHOR_SQL
from .read_snapshot import snapshot

ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
REFERENCES = {
    "chatgpt": (
        (
            "OpenAI ChatGPT export",
            "https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data",
        ),
    ),
    "instagram": (
        (
            "Meta Accounts Center exports",
            "https://about.fb.com/news/2023/10/manage-your-information-across-your-apps/",
        ),
        ("Instagram export categories", "https://help.instagram.com/6947552812036899"),
    ),
    "github": (
        (
            "GitHub personal data archives",
            "https://docs.github.com/en/get-started/archiving-your-github-personal-account-and-public-repositories/requesting-an-archive-of-your-personal-accounts-data",
        ),
        (
            "GitHub migration archive contents",
            "https://docs.github.com/en/rest/migrations/users#download-a-user-migration-archive",
        ),
    ),
}


def _indexed(db, digest, *, deadline=None, cancel=None):
    # Bound repeated reports to aggregate counts on the same SQLite snapshot.
    # Independent locks prevent a full UI inventory delaying a chat request.
    view = "archive_chat" if deadline is not None else "archive_counts"
    with snapshot(db, view) as (connection, cache):
        if digest not in cache:

            def expired():
                return bool(
                    (cancel and cancel.is_set())
                    or (deadline is not None and monotonic() >= deadline)
                )

            try:
                if expired():
                    raise ValueError("Inbox inspection stopped. Check the report in Library.")
                if deadline is not None:
                    connection.execute("PRAGMA busy_timeout=250")
                    connection.set_progress_handler(expired, 5000)
                result = _aggregate(connection, digest)
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                    raise ValueError(
                        "Archive counts took too long. Check the report in Library."
                    ) from exc
                raise
            finally:
                connection.set_progress_handler(None, 0)
            if len(cache) >= 64:
                cache.pop(next(iter(cache)))
            cache[digest] = result
        item = cache[digest]
        return {**item, "counts": [dict(row) for row in item["counts"]]}


def _aggregate(connection, digest):
    receipt = connection.execute(
        """SELECT status, json_array_length(report,'$.warnings') AS warnings
           FROM imports WHERE id=?""",
        (digest,),
    ).fetchone()
    if receipt is None:
        return {"status": "unindexed", "warnings": 0, "counts": []}
    # Group by sender first, then apply owner matching once for each sender/role.
    rows = connection.execute(
        """WITH origins AS (
            SELECT DISTINCT record_id FROM record_origins WHERE import_id=?
          ), sender_counts AS (
            SELECT r.platform,r.kind,r.author,r.role,count(*) AS total
            FROM origins CROSS JOIN import_records r ON r.id=origins.record_id
            GROUP BY r.platform,r.kind,r.author,r.role
          ), classified AS (
            SELECT r.platform,r.kind,r.total,CASE
              WHEN r.kind <> 'message' THEN 'non-message'
              WHEN r.role IN ('assistant','system','tool') THEN r.role
              WHEN ("""
        + OWNER_AUTHOR_SQL
        + """) THEN 'owner'
              ELSE 'other-or-unverified' END AS sender
            FROM sender_counts r
          )
          SELECT platform,kind,sender,sum(total) AS count FROM classified
          GROUP BY platform,kind,sender ORDER BY platform,kind,sender""",
        (digest,),
    ).fetchall()
    return {
        "status": receipt["status"],
        "warnings": receipt["warnings"] or 0,
        "counts": [dict(row) for row in rows],
    }


def inspect(organizer, path, cache=None, *, deadline=None, cancel=None):
    try:
        preview = organizer.preview(path, reuse_receipt=True, deadline=deadline, cancel=cancel)
    except (BadZipFile, TarError, EOFError) as exc:
        raise ValueError("Archive headers could not be read") from exc
    if preview["archive_members"] is None and not path.lower().endswith(ARCHIVES):
        raise ValueError("Choose an archive for a coverage report")
    digest = preview["sha256"]
    indexed = cache.get(digest) if cache is not None else None
    if indexed is None:
        indexed = _indexed(organizer.db, digest, deadline=deadline, cancel=cancel)
        if cache is not None:
            cache[digest] = indexed
    category = preview["category"]
    return {
        "path": path,
        "size": preview["size"],
        "sha256": digest,
        "category": category,
        "archive_members": preview["archive_members"],
        "archive_scan_complete": preview["archive_scan_complete"],
        "references": [dict(title=title, url=url) for title, url in REFERENCES.get(category, ())],
        **indexed,
    }


def inventory(organizer):
    """Read the current inbox inventory without unpacking or moving anything."""
    items = []
    cache = {}
    for full_path, _ in organizer.service.eligible_paths():
        if not full_path.name.lower().endswith(ARCHIVES):
            continue
        path = str(full_path.relative_to(organizer.root))
        try:
            items.append(inspect(organizer, path, cache))
        except (OSError, ValueError) as exc:
            items.append({"path": path, "status": "error", "error": str(exc)[:500]})
    return {"items": sorted(items, key=lambda item: item["path"]), "unique_archives": len(cache)}
