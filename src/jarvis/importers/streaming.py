"""Normalize JSON exports without retaining their full arrays in memory.

The input is seekable because Meta places the thread title/path after its messages.
Per-value, token, depth, and event limits bound malformed or unusually large records;
the import service controls aggregate records, text, cancellation, and transactions.
"""

from __future__ import annotations

import re
from itertools import chain

import ijson
from ijson.common import ObjectBuilder

from .formats import chatgpt, generic_json, meta_messages

MAX_VALUE_BYTES = 16 * 1024**2
MAX_VALUE_EVENTS = 300_000
MAX_DEPTH = 128
MAX_TOKEN_BYTES = 16 * 1024**2
MAX_METADATA_BYTES = 1024**2
MAX_ROOT_FIELDS = 10_000
_NON_STRING_TOKEN = re.compile(rb"[^\s,:\[\]{}]{129}")
_META_FIELDS = {"title", "participants", "thread_path", "thread_id"}


class _GuardedReader:
    """Bound individual strings before the JSON parser allocates a complete token."""

    def __init__(self, stream):
        self.stream = stream
        self.in_string = False
        self.string_bytes = 0
        self.trailing_slashes = 0
        self.literal_tail = b""

    def read(self, size=-1):
        if size == 0:
            return b""
        data = self.stream.read(min(size if size > 0 else 65536, 65536))
        if self.literal_tail:
            # A long number can straddle multiple short reads. Only bytes up
            # to the opening quote belong to the previous non-string segment.
            head = data[:128].partition(b'"')[0]
            if _NON_STRING_TOKEN.search(self.literal_tail + head):
                raise ValueError("JSON number or literal exceeds the token limit")
        if not self._simple_block(data):
            self._scan(data)
        self.literal_tail = (
            b"" if self.in_string else (self.literal_tail + data[-128:])[-128:].rpartition(b'"')[2]
        )
        return data

    def _simple_block(self, data):
        # Check the entire block against the remaining string allowance and
        # use the full scanner if any outside run could hold a long number.
        if (
            self.trailing_slashes
            or self.string_bytes + len(data) > MAX_TOKEN_BYTES
            or data.count(b'"') > 8192
        ):
            return False
        # Mask slash pairs first. Only an odd run can escape the next quote.
        # Keep byte offsets intact and always pass the original bytes to ijson.
        masked = data
        if b'\\"' in data:
            masked = data.replace(b"\\\\", b"__").replace(b'\\"', b"\0_")
        runs = masked.split(b'"')
        outside = runs[int(self.in_string) :: 2]
        if max(map(len, outside), default=0) > 128:
            return False
        if masked is not data and b"\0" in b"".join(outside):
            # An escape outside a string is malformed. Preserve scanner behavior.
            return False
        if len(runs) % 2 == 0:
            self.in_string = not self.in_string
        if self.in_string:
            tail = runs[-1]
            self.string_bytes = len(tail) + (self.string_bytes if len(runs) == 1 else 0)
            self.trailing_slashes = len(data) - len(data.rstrip(b"\\"))
        else:
            self.string_bytes = 0
        return True

    def _scan(self, data):
        offset = 0
        while offset < len(data):
            quote = data.find(b'"', offset)
            end = len(data) if quote < 0 else quote
            segment = data[offset:end]
            if self.in_string:
                self.string_bytes += len(segment)
                if self.string_bytes > MAX_TOKEN_BYTES:
                    raise ValueError("JSON string exceeds the 16 MiB per-value limit")
                slashes = len(segment) - len(segment.rstrip(b"\\"))
                if slashes == len(segment):
                    slashes += self.trailing_slashes
                self.trailing_slashes = slashes
                if quote >= 0:
                    if slashes % 2 == 0:
                        self.in_string = False
                    else:
                        self.string_bytes += 1
                    self.trailing_slashes = 0
            else:
                if _NON_STRING_TOKEN.search(segment):
                    raise ValueError("JSON number or literal exceeds the token limit")
                if quote >= 0:
                    self.in_string = True
                    self.string_bytes = 0
                    self.trailing_slashes = 0
            offset = end + 1


def _events(stream):
    stream.seek(0)
    if stream.read(3) != b"\xef\xbb\xbf":
        stream.seek(0)
    depth = 0
    try:
        for item in ijson.parse(_GuardedReader(stream), use_float=True):
            if item[1] in {"start_map", "start_array"}:
                depth += 1
                if depth > MAX_DEPTH:
                    raise ValueError("JSON nesting exceeds 128 levels")
            elif item[1] in {"end_map", "end_array"}:
                depth -= 1
            yield item
    except ijson.JSONError:
        # Parser exceptions include fragments of private message contents; keep reports structural.
        raise ValueError("Invalid or truncated JSON export") from None


class _BoundedBuilder:
    def __init__(self, max_bytes=MAX_VALUE_BYTES):
        self.builder = ObjectBuilder()
        self.size = 0
        self.events = 0
        self.max_bytes = max_bytes

    def add(self, event, value):
        self.events += 1
        self.size += 32 + (len(value.encode("utf-8")) if isinstance(value, str) else 0)
        if self.size > self.max_bytes or self.events > MAX_VALUE_EVENTS:
            raise ValueError("JSON record exceeds the bounded per-record limit")
        self.builder.event(event, value)

    @property
    def value(self):
        return self.builder.value


def _value(events, first):
    builder = _BoundedBuilder()
    depth = 0
    for _, event, value in chain([first], events):
        builder.add(event, value)
        if event in {"start_map", "start_array"}:
            depth += 1
        elif event in {"end_map", "end_array"}:
            depth -= 1
        if depth == 0:
            return builder.value
    raise ValueError("Incomplete JSON value")


def _items(events, prefix):
    for item in events:
        if item[0] == prefix and item[1] not in {"end_map", "end_array", "map_key"}:
            yield _value(events, item)


def _scan_object(events, first):
    """Collect bounded root metadata, skipping all message/conversation arrays."""
    root = _BoundedBuilder()
    metadata = {}
    field_builder = None
    field_name = None
    field_depth = 0
    flags = set()
    root_fields = 0
    for prefix, event, value in chain([first], events):
        if prefix == "" and event == "map_key":
            root_fields += 1
            if root_fields > MAX_ROOT_FIELDS:
                raise ValueError("JSON object exceeds 10,000 root fields")
        if prefix in {"messages", "conversations"} and event == "start_array":
            flags.add(prefix)
            root = None
        if prefix == "mapping" and event == "start_map":
            flags.add("mapping")
        if prefix == "messages.item.sender_name" and event == "string":
            flags.add("sender_name")
        if root is not None:
            try:
                root.add(event, value)
            except ValueError:
                root = None
        if (
            field_builder is None
            and prefix in _META_FIELDS
            and event not in {"end_map", "end_array", "map_key"}
        ):
            field_builder = _BoundedBuilder(MAX_METADATA_BYTES)
            field_name = prefix
            field_depth = 0
        if field_builder is not None:
            field_builder.add(event, value)
            if event in {"start_map", "start_array"}:
                field_depth += 1
            elif event in {"end_map", "end_array"}:
                field_depth -= 1
            if field_depth == 0:
                metadata[field_name] = field_builder.value
                field_builder = None
    return root.value if root is not None else None, metadata, flags


def _generic_row(row, name, *, index=None, locator=None):
    record = next(generic_json([row] if index is not None else row, name))
    if index is not None:
        record.locator = f"$[{index}]"
        if record.platform == "documents":
            record.title = record.title.rsplit(" · record ", 1)[0] + f" · record {index + 1}"
    if locator is not None:
        record.locator = locator
    return record


def _split_object(stream, name):
    """Use root fields and array rows for generic objects too big for one record."""
    events = iter(_events(stream))
    next(events)
    for prefix, event, key in events:
        if prefix != "" or event != "map_key":
            continue
        first = next(events)
        if first[1] == "start_array":
            index = 0
            for item in events:
                if item[0] == key and item[1] == "end_array":
                    break
                row = _value(events, item)
                yield _generic_row({key: row}, name, locator=f"$[{key!r}][{index}]")
                index += 1
            if not index:
                yield _generic_row({key: []}, name, locator=f"$[{key!r}]")
        else:
            yield _generic_row({key: _value(events, first)}, name, locator=f"$[{key!r}]")


def iter_json_records(stream, name):
    """Yield bounded records from a seekable binary JSON stream.

    ``name`` may include the original archive filename to identify Instagram exports.
    IDs match the existing normalizers for supported small exports. Limits apply to
    individual values, not the number of records or total export size.
    """
    events = iter(_events(stream))
    first = next(events, None)
    if first is None:
        raise ValueError("Empty JSON export")
    if first[1] == "start_array":
        chat = None
        for index, row in enumerate(_items(events, "item")):
            if chat is None:
                chat = isinstance(row, dict) and "mapping" in row
            if chat:
                yield from chatgpt([row], name, start_index=index)
            else:
                yield _generic_row(row, name, index=index)
        return
    if first[1] != "start_map":
        yield _generic_row(_value(events, first), name)
        # Exhaust the parser so trailing junk is rejected as well.
        for _ in events:
            pass
        return
    root, metadata, flags = _scan_object(events, first)
    if "conversations" in flags:
        for index, row in enumerate(_items(iter(_events(stream)), "conversations.item")):
            yield from chatgpt([row], name, start_index=index)
    elif "messages" in flags and (
        "participants" in metadata or "thread_path" in metadata or "sender_name" in flags
    ):
        # Resolve the thread and decode the title once for the entire stream.
        rows = _items(iter(_events(stream)), "messages.item")
        yield from meta_messages({**metadata, "messages": rows}, name)
    elif root is not None:
        yield from chatgpt(root, name) if "mapping" in flags else generic_json(root, name)
    elif "mapping" in flags:
        raise ValueError("ChatGPT conversation exceeds the bounded per-conversation limit")
    else:
        yield from _split_object(stream, name)
