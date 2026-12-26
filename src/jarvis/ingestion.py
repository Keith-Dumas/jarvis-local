from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import tempfile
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
EMBEDDING_SPOOL_BYTES = 1024**2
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


# Preserve str.splitlines() boundaries (including CRLF and Unicode separators)
# without materializing every line and line number for a multi-MiB export.
_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
_LINE_BLOCK = 16 * 1024


def _line_pieces(text, max_chars):
    start = 0
    number = 1
    # Use the native splitter on small blocks. A cut immediately after LF
    # never tears a CRLF pair, even when it straddles a block boundary.
    while start < len(text):
        end = min(start + _LINE_BLOCK, len(text))
        if end < len(text):
            end = text.rfind("\n", start, end) + 1
            if end <= start:
                break
        for line in text[start:end].splitlines():
            if len(line) <= max_chars:
                yield number, line
            else:
                for pos in range(0, len(line), max_chars):
                    yield number, line[pos : pos + max_chars]
            number += 1
        start = end

    if start == len(text):
        return
    # No LF within the block. Stream unusually long lines and files using
    # only other separators without copying an unbounded suffix.
    for match in _LINE_BREAK.finditer(text, start):
        end = match.start()
        for pos in range(start, max(start + 1, end), max_chars):
            yield number, text[pos : min(pos + max_chars, end)]
        number += 1
        start = match.end()
    for pos in range(start, len(text), max_chars):
        yield number, text[pos : pos + max_chars]


def iter_chunks(text: str, max_chars: int = 1400, overlap_lines: int = 2) -> Iterable[dict]:
    """Yield the same cited chunks while retaining just the active window."""
    if max_chars < 1 or overlap_lines < 0:
        raise ValueError("Invalid chunk limits")
    if len(text) < max_chars:
        # Most messages fit in one chunk including the synthetic line terminator.
        lines = text.splitlines()
        if content := "\n".join(lines).strip():
            yield dict(ordinal=0, start_line=1, end_line=len(lines), text=content)
        return

    lines, numbers = [], []
    size = ordinal = 0
    for number, piece in _line_pieces(text, max_chars):
        addition = len(piece) + 1
        while lines and size + addition > max_chars:
            if content := "\n".join(lines).strip():
                yield dict(
                    ordinal=ordinal, start_line=numbers[0], end_line=numbers[-1], text=content
                )
                ordinal += 1
            # A long next line can force more than one overlapping window.
            keep = min(overlap_lines, len(lines) - 1)
            lines = lines[-keep:] if keep else []
            numbers = numbers[-keep:] if keep else []
            size = sum(map(len, lines)) + keep
        lines.append(piece)
        numbers.append(number)
        size += addition
    if content := "\n".join(lines).strip():
        yield dict(ordinal=ordinal, start_line=numbers[0], end_line=numbers[-1], text=content)


def chunk_text(text: str, max_chars: int = 1400, overlap_lines: int = 2) -> list[dict]:
    return list(iter_chunks(text, max_chars, overlap_lines))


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
            # BufferedReader.read(limit) allocates the entire limit even for
            # a tiny note. Size the read from the open handle and check for races.
            size = os.fstat(stream.fileno()).st_size
            if size > 20 * 1024**2:
                raise ValueError("Document exceeds 20 MiB")
            raw = stream.read(size)
            if len(raw) != size or stream.read(1):
                raise ValueError("Document size changed during import. Retry when stable.")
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
        del raw
        chunks = chunk_text(text)
        del text
        # Complete model requests before taking a SQLite write lock. Keep just
        # one batch of vectors in Python and stage larger results privately.
        with tempfile.SpooledTemporaryFile(
            max_size=EMBEDDING_SPOOL_BYTES,
            mode="w+",
            encoding="ascii",
            dir=self.database.path.parent,
        ) as spool:
            embedded = False
            if chunks:
                try:
                    self._stage_embeddings(chunks, spool)
                    spool.seek(0)
                    embedded = True
                except OllamaError:
                    if unchanged:
                        return IngestResult(
                            canonical_path, 0, False, "unchanged; embedding unavailable"
                        )
            if embedded:
                for chunk in chunks:
                    chunk["embedding_model"] = self.embed_model
            self.database.replace_document(
                canonical_path,
                digest,
                mime_type,
                chunks,
                encoded_embeddings=(line.rstrip("\n") for line in spool) if embedded else None,
            )
        return IngestResult(canonical_path, len(chunks), embedded, "ingested")

    def _stage_embeddings(self, chunks, spool):
        encode = json.JSONEncoder(separators=(",", ":")).encode
        for offset in range(0, len(chunks), 16):
            texts = [chunk["text"] for chunk in chunks[offset : offset + 16]]
            vectors = self.ollama.embed(self.embed_model, texts)
            if len(vectors) != len(texts):
                raise OllamaError("Unexpected embedding count")
            for vector in vectors:
                spool.write(encode(vector))
                spool.write("\n")
            del vectors
