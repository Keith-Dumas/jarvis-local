"""Shared exact directory exclusions for archive ingestion, previews and OCR."""

import json

from .importers.archives import safe_name


def private_prefixes(connection):
    """Read once per operation. A broken policy must never silently allow private files."""
    row = connection.execute(
        "SELECT value FROM app_settings WHERE name='private_archive_prefixes'"
    ).fetchone()
    if row is None:
        return ()
    try:
        prefixes = json.loads(row[0])
        if not isinstance(prefixes, list) or any(
            not isinstance(p, str) or safe_name(p) + "/" != p for p in prefixes
        ):
            raise ValueError
        return tuple(prefixes)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Invalid private archive prefixes. Imports and OCR paused.") from None


def public_members(names, prefixes):
    """Also redact names from preview receipts saved before an exclusion was added."""
    if not prefixes:
        return names
    return [name for name in names if not safe_name(name).startswith(prefixes)]


def visible_origins_sql(connection):
    """Hide records linked to newly excluded archive paths in derived views.

    Call once before opening a set of cursors on this connection. The common
    case with no exclusions avoids probing the origins table at all.
    """
    private = private_prefixes(connection)
    if not private:
        return "1"
    connection.create_function("excluded_origin", 1, lambda name: name.startswith(private))
    return """NOT EXISTS (SELECT 1 FROM record_origins excluded
        WHERE excluded.record_id=r.id AND excluded_origin(excluded.member))"""
