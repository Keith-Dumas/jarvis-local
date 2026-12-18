"""Shared checks for evidence that is still eligible for new retrieval."""

import json


def current_record(connection, record_id):
    row = connection.execute(
        "SELECT metadata FROM import_records WHERE id=?", (record_id,)
    ).fetchone()
    if row is None:
        return False
    return current_metadata(row[0])


def current_metadata(raw):
    metadata = json.loads(raw)
    return not metadata.get("withdrawn", False) and metadata.get("active_branch", True) is not False


def identifier(value, name="Identifier"):
    import re

    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError(f"Invalid {name.lower()}")
    return value
