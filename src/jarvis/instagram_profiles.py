"""Corroborate an observed Instagram sender against its own retained export."""

import io
import json
import os
import re
import stat
import zipfile
import zlib
from itertools import islice
from pathlib import Path

from .identity import CONFIRMED_OWNER_AUTHOR_SQL
from .importers.archives import checked_zip
from .importers.formats import meta_text
from .importers.streaming import iter_json_records
from .workspace import Workspace

PROFILE_PATHS = {
    "personal_information.json",
    "personal_information/personal_information.json",
    "personal_information/personal_information/personal_information.json",
}
MESSAGE_PATH = re.compile(
    r"(?:your_instagram_activity/)?messages/(?:inbox|archived_threads|message_requests)/"
    r"[^/]+/message_[0-9]+\.json"
)
MAX_PROFILE_BYTES = 32 * 1024


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate profile fields")
    return result


def _stamp(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_ctime_ns,
        info.st_mtime_ns,
        info.st_size,
        info.st_mode,
        info.st_nlink,
        info.st_uid,
    )


def _matches(db, home, source, cache):
    key = source["import_id"]
    if not re.fullmatch(r"[a-f0-9]{64}", key) or not MESSAGE_PATH.fullmatch(source["member"]):
        return False
    relative = "imports/originals/" + key
    if home.absolute() != home.resolve(strict=True) or source["blob_path"] != str(home / relative):
        return False
    # Open only the content-addressed private original. Pin the descriptor across
    # checked_zip's header preflight and directory validation, even if renamed.
    with Workspace(home).opened(relative) as fd:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size != source["size"]
        ):
            return False
        with checked_zip(Path(f"/proc/self/fd/{fd}")) as archive:
            archive.getinfo(source["member"])
            profiles = [item for item in archive.infolist() if item.filename in PROFILE_PATHS]
            if len(profiles) != 1:
                return False
            profile = profiles[0]
            if (
                profile.file_size > MAX_PROFILE_BYTES
                or profile.compress_size > MAX_PROFILE_BYTES * 2
                or profile.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                return False
            with archive.open(profile) as stream:
                raw = stream.read(MAX_PROFILE_BYTES + 1)
            if len(raw) != profile.file_size or _stamp(info) != _stamp(os.fstat(fd)):
                return False

    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    users = data.get("profile_user") if isinstance(data, dict) else None
    if not isinstance(users, list) or len(users) != 1:
        return False
    name = meta_text(users[0]["string_map_data"]["Name"]["value"])
    if not name.strip() or name != source["author"]:
        return False
    # Recreate this small profile record with the original bounded normalizer.
    # Its content ID and member must still be visible in the same import.
    record = next(iter_json_records(io.BytesIO(raw), profile.filename), None)
    matched = bool(
        record
        and record.platform == "documents"
        and db.execute(
            "SELECT 1 FROM record_origins o JOIN import_records r ON r.id=o.record_id "
            "WHERE o.import_id=? AND o.record_id=? AND o.member=? AND o.locator='$' "
            "AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0 "
            "AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0 LIMIT 1",
            (key, record.id, profile.filename),
        ).fetchone()
    )

    if matched and cache is not None:
        cache["instagram.profile"] = home, relative, _stamp(info)
    return matched


def profile_name_match(db, home, conversations, *, cache=None):
    """Return only positive corroboration. A bounded sample cannot prove absence."""
    # Cache only positive evidence from the same SQLite snapshot. The original
    # is outside SQLite, so reopen it under the usual no-links policy each time.
    previous = cache.get("instagram.profile") if cache is not None else None
    if previous is not None:
        origin, relative, signature = previous
        try:
            workspace = Workspace(home)
            if home == origin and home.absolute() == workspace.root:
                with workspace.opened(relative) as fd:
                    if signature == _stamp(os.fstat(fd)):
                        return True
        except (OSError, RuntimeError, ValueError):
            pass
        del cache["instagram.profile"]
    checked = set()
    for item in islice(conversations, 8):
        # Cap the index walk even if an entire thread was withdrawn or starts
        # with a long sequence of messages by the other sender.
        owner = db.execute(
            "WITH sample AS MATERIALIZED ("
            "SELECT id FROM import_records INDEXED BY records_thread_time "
            "WHERE platform='instagram' AND thread_id=? "
            "ORDER BY julianday(occurred_at),id LIMIT 64) "
            "SELECT r.id,r.author FROM sample s CROSS JOIN import_records r ON r.id=s.id "
            "WHERE r.kind='message' AND r.role='participant' "
            "AND coalesce(json_extract(r.metadata,'$.active_branch'),1)!=0 "
            "AND coalesce(json_extract(r.metadata,'$.withdrawn'),0)=0 "
            f"AND ({CONFIRMED_OWNER_AUTHOR_SQL}) LIMIT 1",
            (item["thread_id"],),
        ).fetchone()
        if owner is None:
            continue
        origins = db.execute(
            "WITH origins AS MATERIALIZED ("
            "SELECT import_id,member FROM record_origins INDEXED BY record_origins_record "
            "WHERE record_id=? LIMIT 4) "
            "SELECT o.import_id,o.member,i.blob_path,i.size,? AS author FROM origins o "
            "CROSS JOIN imports i ON i.id=o.import_id "
            "WHERE i.status IN ('complete','partial') AND lower(i.filename) LIKE '%.zip'",
            (owner["id"], owner["author"]),
        )
        for source in origins:
            pair = source["import_id"], source["author"]
            if pair in checked:
                continue
            if len(checked) >= 3:
                return False
            checked.add(pair)
            try:
                if _matches(db, home, source, cache):
                    return True
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RuntimeError,
                zipfile.BadZipFile,
                zlib.error,
            ):
                # Missing, unsafe or unreadable originals cannot establish a match.
                continue
    return False
