from __future__ import annotations

import hashlib
import io
import mimetypes
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .database import Database
from .ollama import OllamaClient, OllamaError

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".scss",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".csv",
    ".tsv",
    ".sql",
    ".sh",
    ".ps1",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".go",
    ".rs",
}
IGNORED_DIRECTORIES = {".git", ".venv", "venv", "node_modules", "__pycache__"}


@dataclass
class IngestResult:
    path: str
    chunks: int
    embedded: bool
    status: str


def _read_document(path: Path, raw: bytes | None = None) -> tuple[str, str]:
    raw = raw if raw is not None else path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError("PDF support requires `pip install pypdf`") from exc
        reader = PdfReader(io.BytesIO(raw))
        if len(reader.pages) > 1000:
            raise ValueError("PDF exceeds 1000 pages")
        pages = []
        for index, page in enumerate(reader.pages, start=1):
            pages.append(f"[Page {index}]\n{page.extract_text() or ''}")
            if sum(map(len, pages)) > 20 * 1024**2:
                raise ValueError("Extracted PDF text exceeds 20 MiB")
        return "\n\n".join(pages), "application/pdf"
    if suffix not in TEXT_EXTENSIONS:
        raise ValueError(f"Unsupported file type: {suffix or '(none)'}")
    return raw.decode("utf-8", errors="replace"), (
        mimetypes.guess_type(path.name)[0] or "text/plain"
    )


def chunk_text(text: str, max_chars: int = 1400, overlap_lines: int = 2) -> list[dict]:
    if max_chars < 1 or overlap_lines < 0:
        raise ValueError("Invalid chunk limits")
    lines, numbers = [], []
    for number, line in enumerate(text.splitlines(), 1):
        for offset in range(0, max(1, len(line)), max_chars):
            lines.append(line[offset : offset + max_chars])
            numbers.append(number)
    chunks: list[dict] = []
    start = 0
    ordinal = 0
    while start < len(lines):
        end = start
        size = 0
        while end < len(lines):
            addition = len(lines[end]) + 1
            if end > start and size + addition > max_chars:
                break
            size += addition
            end += 1
        content = "\n".join(lines[start:end]).strip()
        if content:
            chunks.append(
                {
                    "ordinal": ordinal,
                    "start_line": numbers[start],
                    "end_line": numbers[end - 1],
                    "text": content,
                }
            )
            ordinal += 1
        if end >= len(lines):
            break
        start = max(start + 1, end - overlap_lines)
    return chunks


def discover_files(path: Path) -> Iterable[Path]:
    if path.is_file():
        yield path
        return
    for base, directories, files in os.walk(path, followlinks=False):
        directories[:] = sorted(
            d
            for d in directories
            if d not in IGNORED_DIRECTORIES and not (Path(base) / d).is_symlink()
        )
        for name in sorted(files):
            candidate = Path(base) / name
            if not candidate.is_symlink() and candidate.suffix.lower() in TEXT_EXTENSIONS | {
                ".pdf"
            }:
                yield candidate


class Ingester:
    def __init__(self, database: Database, ollama: OllamaClient, embed_model: str):
        self.database = database
        self.ollama = ollama
        self.embed_model = embed_model

    def ingest(self, path: Path, force: bool = False) -> list[IngestResult]:
        resolved = path.expanduser().resolve()
        if not resolved.exists():
            raise FileNotFoundError(resolved)
        results = []
        for file_path in discover_files(resolved):
            try:
                results.append(self._ingest_file(file_path, force))
            except Exception as exc:
                # Extractors have their own exception families. A bad file must not
                # abort the remaining directory; KeyboardInterrupt still propagates.
                results.append(IngestResult(str(file_path), 0, False, f"error: {exc}"))
        return results

    def _ingest_file(self, file_path: Path, force: bool) -> IngestResult:
        with file_path.open("rb") as stream:
            raw = stream.read(20 * 1024**2 + 1)
        if len(raw) > 20 * 1024**2:
            raise ValueError("Document exceeds 20 MiB")
        digest = hashlib.sha256(raw).hexdigest()
        canonical_path = str(file_path.resolve())
        unchanged = self.database.document_hash(canonical_path) == digest
        if (
            not force
            and unchanged
            and self.database.embeddings_complete(canonical_path, self.embed_model)
        ):
            return IngestResult(canonical_path, 0, True, "unchanged")
        text, mime_type = _read_document(file_path, raw)
        chunks = chunk_text(text)
        embedded = False
        if chunks:
            try:
                vectors = []
                for offset in range(0, len(chunks), 16):
                    vectors.extend(
                        self.ollama.embed(
                            self.embed_model, [c["text"] for c in chunks[offset : offset + 16]]
                        )
                    )
                if len(vectors) != len(chunks):
                    raise OllamaError("Unexpected embedding count")
                for chunk, vector in zip(chunks, vectors, strict=True):
                    chunk["embedding"] = vector
                    chunk["embedding_model"] = self.embed_model
                embedded = True
            except OllamaError:
                if unchanged:
                    return IngestResult(
                        canonical_path, 0, False, "unchanged; embedding unavailable"
                    )
        self.database.replace_document(canonical_path, digest, mime_type, chunks)
        return IngestResult(canonical_path, len(chunks), embedded, "ingested")
