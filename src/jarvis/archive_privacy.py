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
