from __future__ import annotations

import csv
import hashlib
import io
import json
import mimetypes
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import PurePosixPath

from ..ingestion import _read_document

CODE_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".go",
    ".rs",
    ".sh",
    ".sql",
    ".css",
    ".scss",
}
MEDIA_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".heic",
    ".mp4",
    ".mov",
    ".mkv",
    ".mp3",
    ".wav",
    ".ogg",
    ".m4a",
    ".pdf",
}
MAX_RECORDS = 50000
MAX_TEXT = 64 * 1024**2


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def timestamp(value, milliseconds=False):
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (float, int)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / (1000 if milliseconds else 1), UTC).isoformat()
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (
                parsed.isoformat()
            )  # Preserve a missing timezone as unknown rather than inventing one.
    except (ValueError, OverflowError, OSError):
        pass
    return None


@dataclass
class Record:
    platform: str
    kind: str
    native_id: str
    thread_id: str
    title: str
    author: str
    role: str
    occurred_at: str | None
    content: str
    locator: str
    metadata: dict = field(default_factory=dict)

    @property
    def id(self):
        return digest(
            [
                self.platform,
                self.kind,
                self.native_id,
                self.thread_id,
                self.author,
                self.role,
                self.occurred_at,
                self.content,
                self.metadata,
            ]
        )

    def data(self):
        return asdict(self)


def bounded_records(records):
    total = 0
    for index, record in enumerate(records):
        if index >= MAX_RECORDS:
            raise ValueError("Export exceeds 50,000 records; split the export into smaller parts")
        total += len(record.content.encode())
        if total > MAX_TEXT:
            raise ValueError("Normalized export text exceeds 64 MiB")
        yield record


def meta_text(value):
    if not isinstance(value, str):
        return ""
    if value.isascii():
        return value
    # Some Meta JSON exports encode UTF-8 bytes as Latin-1 escapes.
    try:
        decoded = value.encode("latin-1").decode("utf-8")
        return decoded
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def chatgpt(data, name, *, start_index=0):
    conversations = data if isinstance(data, list) else data.get("conversations", [data])
    for ci, conversation in enumerate(conversations, start_index):
        if not isinstance(conversation, dict) or not isinstance(conversation.get("mapping"), dict):
            raise ValueError("Invalid ChatGPT conversation mapping")
        mapping = conversation["mapping"]
        native = str(
            conversation.get("conversation_id") or conversation.get("id") or digest(sorted(mapping))
        )
        title = str(conversation.get("title") or "Imported conversation")[:500]
        active = set()
        node = conversation.get("current_node")
        seen = set()
        while node and node in mapping:
            if node in seen:
                raise ValueError("Conversation mapping contains a parent cycle")
            seen.add(node)
            active.add(node)
            if not isinstance(mapping[node], dict):
                raise ValueError("Invalid conversation node")
            node = mapping[node].get("parent")
        for node_id, item in mapping.items():
            if not isinstance(item, dict):
                raise ValueError("Invalid conversation node")
            message = item.get("message")
            if message is None:
                continue
            if not isinstance(message, dict) or not isinstance(message.get("author"), dict):
                raise ValueError("Invalid exported message")
            content = message.get("content") or {}
            if not isinstance(content, dict):
                raise ValueError("Invalid message content")
            parts = content.get("parts", [])
            if not isinstance(parts, list):
                raise ValueError("Invalid message parts")
            text = "\n".join(part for part in parts if isinstance(part, str))
            if not text and isinstance(content.get("text"), str):
                text = content["text"]
            if not text:
                text = "[Non-text message; original export retained]"
            role = str(message["author"].get("role") or "unknown")
            author = str(message["author"].get("name") or role)
            yield Record(
                "chatgpt",
                "message",
                str(message.get("id") or node_id),
                native,
                title,
                author,
                role,
                timestamp(message.get("create_time")),
                text,
                f"conversation[{ci}].mapping[{node_id!r}].message",
                {
                    "active_branch": not active or node_id in active,
                    "content_type": str(content.get("content_type", "text")),
                    "non_text_parts": sum(not isinstance(p, str) for p in parts),
                },
            )


def meta_messages(data, name, *, start_index=0):
    platform = "instagram" if "instagram" in name.lower() else "meta"
    # Keep split message files in the same thread even when an exporter omits thread_path.
    thread_match = re.search(
        r"(?:^|/)(?:inbox|archived_threads|message_requests)/([^/]+)/message_\d+\.json$", name
    )
    thread = str(
        data.get("thread_path")
        or data.get("thread_id")
        or (thread_match.group(0).lstrip("/").rsplit("/", 1)[0] if thread_match else None)
        or digest([data.get("title"), data.get("participants")])
    )
    title = meta_text(data.get("title") or PurePosixPath(name).parent.name)[:500]
    for i, message in enumerate(data["messages"], start_index):
        if not isinstance(message, dict) or not isinstance(message.get("sender_name"), str):
            raise ValueError("Meta message is missing sender_name")
        author = meta_text(message["sender_name"])
        attachments = []
        for kind in ("photos", "videos", "audio_files", "files", "gifs", "sticker"):
            values = message.get(kind)
            if values is None:
                continue
            if isinstance(values, dict):
                values = [values]
            if isinstance(values, list):
                attachments.extend(
                    {"kind": kind, "uri": v.get("uri", "")} for v in values if isinstance(v, dict)
                )
        text = meta_text(message.get("content", ""))
        if not text:
            text = "[Attachment or event; see retained original]"
        occurred = timestamp(message.get("timestamp_ms"), milliseconds=True)
        native = str(
            message.get("id")
            or digest([thread, author, message.get("timestamp_ms"), text, attachments])
        )
        yield Record(
            platform,
            "message",
            native,
            thread,
            title,
            author,
            "participant",
            occurred,
            text,
            f"messages[{i}]",
            {"attachments": attachments},
        )


def generic_json(data, name):
    rows = data if isinstance(data, list) else [data]
    for i, row in enumerate(rows):
        text = json.dumps(row, ensure_ascii=False, indent=2)
        platform = (
            "github"
            if isinstance(row, dict)
            and (
                str(row.get("html_url", "")).startswith("https://github.com/")
                or str(row.get("url", "")).startswith(
                    ("https://api.github.com/", "https://github.com/")
                )
            )
            else "documents"
        )
        metadata = {"format": "json"}
        if platform == "github":
            title = str(row.get("title") or row.get("full_name") or row.get("name") or name)
            actor = row.get("user") or row.get("owner") or {}
            author = str(actor.get("login", "unknown")) if isinstance(actor, dict) else "unknown"
            if isinstance(actor, str) and actor.startswith("https://github.com/"):
                author = actor.rstrip("/").rsplit("/", 1)[-1]
            kind = (
                "repository"
                if row.get("type") == "repository" or "full_name" in row
                else "issue"
                if "title" in row
                else "record"
            )
            if row.get("type") == "user" or ("login" in row and "avatar_url" in row):
                kind, author = "profile", str(row.get("login") or "unknown")
                metadata["profile"] = {
                    key: row.get(key) for key in ("login", "name", "location", "company", "blog")
                }
                metadata["profile"]["blog"] = row.get("blog") or row.get("website")
                text = (
                    "\n".join(
                        f"{k}: {v}" for k, v in metadata["profile"].items() if isinstance(v, str)
                    )
                    + "\n\n"
                    + text
                )
            text = "\n".join(
                [title, str(row.get("description") or ""), str(row.get("body") or ""), text]
            )
            native = str(row.get("node_id") or row.get("id") or digest(row))
        else:
            title = f"{PurePosixPath(name).name} · record {i + 1}"
            author = "unknown"
            kind = "record"
            native = digest(row)
        yield Record(
            platform,
            kind,
            native,
            "",
            title[:500],
            author,
            "unknown",
            None,
            text,
            f"$[{i}]" if isinstance(data, list) else "$",
            metadata,
        )


class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.suppressed = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.suppressed += 1
        if not self.suppressed and tag in {
            "p",
            "br",
            "div",
            "li",
            "h1",
            "h2",
            "h3",
            "tr",
            "article",
            "section",
        }:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self.suppressed = max(0, self.suppressed - 1)

    def handle_data(self, data):
        if not self.suppressed:
            self.parts.append(data)


def parse_member(name: str, raw: bytes | None, size: int, raw_hash: str):
    """Return normalized records. Unknown binary formats are inventoried, never executed."""
    path = PurePosixPath(name)
    suffix = path.suffix.lower()
    if raw is None:
        kind = "media" if suffix in MEDIA_EXTENSIONS else "attachment"
        return [
            Record(
                "files",
                kind,
                raw_hash,
                "",
                path.name,
                "unknown",
                "unknown",
                None,
                f"{kind.title()}: {name}\nBytes: {size}\nSHA-256: {raw_hash}\nContent retained in original export; not decoded.",
                "binary",
                {
                    "bytes": size,
                    "sha256": raw_hash,
                    "mime_type": mimetypes.guess_type(name)[0] or "application/octet-stream",
                },
            )
        ]
    if suffix == ".json":
        data = json.loads(raw.decode("utf-8-sig"))
        sample = data[0] if isinstance(data, list) and data else data
        if (isinstance(sample, dict) and "mapping" in sample) or (
            isinstance(data, dict) and isinstance(data.get("conversations"), list)
        ):
            return list(bounded_records(chatgpt(data, name)))
        if (
            isinstance(data, dict)
            and isinstance(data.get("messages"), list)
            and (
                "participants" in data
                or "thread_path" in data
                or any(isinstance(m, dict) and "sender_name" in m for m in data["messages"])
            )
        ):
            return list(bounded_records(meta_messages(data, name)))
        return list(bounded_records(generic_json(data, name)))
    if suffix in {".csv", ".tsv"}:
        reader = csv.DictReader(
            io.StringIO(raw.decode("utf-8-sig")), delimiter="\t" if suffix == ".tsv" else ","
        )
        records = []
        for i, row in enumerate(reader):
            if i >= MAX_RECORDS:
                raise ValueError("CSV exceeds 50,000 rows")
            if None in row:
                raise ValueError("CSV row has more fields than its header")
            text = "\n".join(f"{key}: {value or ''}" for key, value in row.items())
            records.append(
                Record(
                    "documents",
                    "record",
                    digest(row),
                    "",
                    f"{path.name} · row {i + 2}",
                    "unknown",
                    "unknown",
                    None,
                    text,
                    f"row {i + 2}",
                    {"format": "csv"},
                )
            )
        return list(bounded_records(records))
    if suffix in {".html", ".htm"}:
        parser = HTMLText()
        parser.feed(raw.decode("utf-8", errors="replace"))
        text = re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts)).strip()
    elif suffix == ".pdf":
        from pathlib import Path

        text, _ = _read_document(Path(name), raw)
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    kind = "code" if suffix in CODE_EXTENSIONS else "document"
    return [
        Record(
            "documents",
            kind,
            raw_hash,
            "",
            path.name,
            "unknown",
            "unknown",
            None,
            text,
            "extracted text" if suffix in {".pdf", ".html", ".htm"} else "source text",
            {"format": suffix.lstrip(".")},
        )
    ]
