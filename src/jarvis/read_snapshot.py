"""Bounded, reader-owned memoization for expensive local SQLite views.

Only reuse entries while SQLite reports the same committed database. Keep
the observer connection open so data_version values remain comparable, but
keep no read transaction open between calls. Callers own cache size limits.
"""

import os
import sqlite3
import threading
from contextlib import contextmanager
from weakref import WeakKeyDictionary, finalize

from .search_query import SearchLimit

_readers = WeakKeyDictionary()
_lock = threading.Lock()


class _Reader:
    def __init__(self):
        self.lock = threading.Lock()
        self.connection = self.close = self.identity = self.version = None
        self.cache = {}

    def open(self, path):
        info = path.stat()
        # Reopen on replacement or changed file access, even with the same
        # SQLite version. A long-lived descriptor must not bypass chmod.
        identity = (
            os.getpid(),
            path,
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
        )
        if self.identity != identity:
            if self.close is not None:
                self.close()
            self.identity = self.version = None
            self.cache.clear()
            connection = sqlite3.connect(
                path.absolute().as_uri() + "?mode=ro", uri=True, check_same_thread=False, timeout=30
            )
            self.close = finalize(self, connection.close)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            self.connection, self.identity = connection, identity
        return self.connection


@contextmanager
def snapshot(database, view="instagram", *, timeout=None):
    """Hold a consistent read snapshot and a per-view lock during a cache lookup.

    Use fixed view names, never user inputs. Cache only bounded view data,
    never a cursor, connection, database, or message body. Return fresh
    containers to callers so no mutations escape back into cached state.
    """
    with _lock:
        readers = _readers.setdefault(database, {})
        if view not in readers:
            readers[view] = _Reader()
        reader = readers[view]
    if not reader.lock.acquire(timeout=-1 if timeout is None else timeout):
        raise SearchLimit()
    try:
        connection = reader.open(database.path)
        if timeout is not None:
            connection.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        with connection:
            connection.execute("BEGIN")
            # Pin a snapshot before comparing data_version. A concurrent writer
            # after this point becomes visible on the next request.
            connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            version = connection.execute("PRAGMA data_version").fetchone()[0]
            if version != reader.version:
                reader.cache.clear()
                reader.version = version
            try:
                yield connection, reader.cache
            except BaseException:
                reader.cache.clear()
                raise
    finally:
        reader.lock.release()
