"""Bounded, on-demand workspace structure. No source execution or persistent index."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import threading
import time
import tokenize
from collections import OrderedDict
from operator import itemgetter
from pathlib import Path

from . import build_shelf

_SUPPORTED = {"Python", "Rust", "JavaScript", "TypeScript"}
_FILES = 96
_PER_FILE = 128 * 1024
_TOTAL = 2 * 1024 * 1024
_ENTRIES = 128
_RESULTS = 8
_CHARS = 3800
_EXCLUDE = re.compile(
    r"(?:^|[/:. _-])(?:secrets?|credentials?|passwords?|tokens?|keys?|api[_-]?keys?|"
    r"private|local[_-]?settings|env|dotenv|jarvisinbox)(?:$|[/:. _-])",
    re.I,
)
_CACHE = OrderedDict()
_LOCK = threading.Lock()


def _include(path):
    return len(str(path)) <= 320 and all(
        part.isprintable()
        and not part.startswith(".")
        and part not in build_shelf._SKIP
        and not _EXCLUDE.search(part)
        for part in path.parts
    )


def _python(text):
    """Use the lexer so strings, comments and defaults stay out of the map."""
    # Skip data-only modules and long tails after the last possible declaration.
    # Use a logical NEWLINE so we finish any continued or parenthesized import.
    last = max(text.rfind("def"), text.rfind("class"), text.rfind("import"))
    if last < 0:
        return
    last_line = text.count("\n", 0, last) + 1
    state = ""
    module = ""
    imported = ""
    start = 0
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            kind, word = token.type, token.string
            if imported:
                if word == "." or (kind == tokenize.NAME and imported.endswith(".")):
                    imported = (imported + word)[:96]
                    continue
                yield "imports", imported, start
                imported = ""
            if kind == tokenize.NEWLINE or word == ";":
                if kind == tokenize.NEWLINE and token.start[0] >= last_line:
                    return
                state = module = ""
            elif kind == tokenize.NAME:
                if word in ("def", "class"):
                    state = "definition"
                elif word == "from":
                    state, module = "from", ""
                elif word == "import":
                    state = "import"
                elif state == "definition":
                    yield "symbols", word, token.start[0]
                    state = ""
                elif state == "from":
                    module = (module + word)[:96]
                elif state == "import":
                    imported = module + ("." if module and not module.endswith(".") else "") + word
                    start = token.start[0]
                    state = "alias"
            elif state == "from" and word == ".":
                module = (module + ".")[:96]
            elif state == "alias" and word == ",":
                state = "import"
    except (tokenize.TokenError, SyntaxError):
        # An incomplete file may still have useful declarations above the edit.
        return


# Light lexical hints for common declarations. Never send whole matching lines.
_RUST = re.compile(
    r"^\s*(?:pub(?:\(\w+\))?\s+)?(?:(?:async|unsafe|const)\s+)*"
    r"(?:(?:fn|struct|enum|trait|type|mod)\s+(\w+)|use\s+([\w:]+))"
)
_JS = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(?:(?:function\*?|class|interface|enum|type)\s+(\w+)|"
    r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|\w+\s*=>))"
)
_MODULE = re.compile(
    r"""^\s*(?:(import|export)\b(?:[^;]*?\b(from)\b)?\s*|"""
    r"""(?:const|let|var)\b[^;]*?=\s*(require)\(\s*)['"]([./@\w-]{1,96})['"]"""
)
_MASK = re.compile(
    r"""//[^\n]*|/\*.*?(?:\*/|\Z)|\x60(?:\\.|[^\x60\\])*(?:\x60|\\?\Z)|"""
    r""""(?:\\.|[^"\\])*(?:"|\\?\Z)|'(?:\\.|[^'\n\\])*(?:'|(?=\n)|\\?\Z)""",
    re.S,
)


def _blank(match):
    text = match[0]
    if "\n" not in text:
        return " " * len(text)
    return "\n".join(" " * len(line) for line in text.split("\n"))


def _braces(text, rust):
    # Preserve line numbers and columns, including across multiline comments.
    clean = _MASK.sub(_blank, text)
    for number, (original, line) in enumerate(zip(text.split("\n"), clean.split("\n")), 1):
        if len(line) > 1024:
            continue
        if rust:
            if match := _RUST.match(line):
                if match[1]:
                    yield "symbols", match[1], number
                else:
                    yield "imports", match[2].rstrip(":"), number
        else:
            if match := _JS.match(line):
                yield "symbols", match[1] or match[2], number
            if line.lstrip().startswith(("import ", "export ", "const ", "let ", "var ")):
                if match := _MODULE.match(original):
                    # A fake 'from' or 'require' inside a string or comment is
                    # blanked in the lexical view. Never return its payload.
                    marker = max(match.start(1), match.start(2), match.start(3))
                    if line[marker] != " ":
                        yield "imports", match[4], number


def _parse(raw, language):
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ValueError("Binary source")
    entries = _python(text) if language == "Python" else _braces(text, language == "Rust")
    names = []
    for kind, name, line in entries:
        if name and len(name) <= 80 and name.isprintable() and not _EXCLUDE.search(name):
            if len(names) == _ENTRIES:
                return tuple(names), True
            names.append((kind, name, line))
    return tuple(names), False


def _read(files, path, language, budget, visible):
    """Cache names only. Re-check access and the complete file identity on every hit."""
    with files.opened(path) as fd:
        info = os.fstat(fd)
        key = build_shelf._key(path, info)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > min(_PER_FILE, budget["bytes"])
            or (visible is not None and visible.get(path) != key)
        ):
            raise ValueError("Unsupported or changed source")
        # Charge invalid, raced and cached entries against the same budget.
        budget["bytes"] -= info.st_size
        with _LOCK:
            cached = _CACHE.get(key)
            if cached is not None:
                _CACHE.move_to_end(key)
        if cached is None:
            raw = os.pread(fd, info.st_size, 0)
            if len(raw) != info.st_size:
                raise ValueError("Source changed")
            cached = _parse(raw, language)
        with files.opened(path) as current:
            if build_shelf._key(path, os.fstat(current)) != key:
                raise ValueError("Source changed")
        with _LOCK:
            _CACHE[key] = cached
            if len(_CACHE) > _FILES:
                _CACHE.popitem(last=False)
        return cached


def _score(name, terms):
    text = name.casefold()
    if len(terms) == 1:
        return 3 if terms[0] == text else int(terms[0] in text)
    return sum(3 if term == text else 1 for term in terms if term in text)


def _path_score(path, terms):
    if not terms or not (score := _score(path, terms)):
        return 0
    source = Path(path)
    return max(score, _score(source.name, terms), _score(source.stem, terms))


def _rank(path, language, entries, terms, priority):
    result = {"path": path, "language": language, "symbols": [], "imports": []}
    limited = False
    for kind, name, line in entries:
        if terms:
            if match := _score(name, terms):
                result[kind].append((match, name, line))
        elif len(result[kind]) == 6:
            limited = True
        else:
            result[kind].append({"name": name, "line": line})
    if terms:
        for kind, weight in (("symbols", 3), ("imports", 2)):
            hits = result[kind]
            if not hits:
                continue
            # Rank before clipping so a late exact definition remains clickable.
            # Python's stable sort retains source order within a score.
            hits.sort(key=itemgetter(0), reverse=True)
            priority = max(priority, weight * hits[0][0])
            limited |= len(hits) > 6
            result[kind] = [{"name": name, "line": line} for _, name, line in hits[:6]]
    return priority, result, limited


def lookup(tools, *, path=".", query="", cancel=None, settings=None, visible=None):
    """Search an explicit folder or file. Browser callers supply current shelf identities."""
    deadline = time.monotonic() + 2

    def check():
        if cancel is not None and cancel.is_set():
            raise ValueError("Code search cancelled")
        if time.monotonic() > deadline:
            raise ValueError("Code search timed out. Try a smaller folder.")

    check()
    if type(query) is not str or len(query) > 120 or not query.isprintable():
        raise ValueError("Enter a symbol, import or file name up to 120 characters.")
    terms = query.casefold().split()
    if type(path) is not str or not path or len(path) > 320 or Path(path).is_absolute():
        raise ValueError("Choose a relative workspace folder or source file.")
    files = tools.files
    base = Path(files.relative(path))
    if settings is None:
        settings = getattr(getattr(tools.inbox, "service", None), "settings", None)
    protected = {tools.database.path, tools.database.path.parent}
    inbox = settings.inbox if settings else Path.home() / "JarvisInbox"
    protected.add(inbox)
    if settings:
        protected.add(settings.home)
    if (
        not _include(base)
        or files.root.is_relative_to(inbox)
        or files.root in protected
        or any(
            folder.is_relative_to(files.root) and (files.root / base).is_relative_to(folder)
            for folder in protected
        )
    ):
        raise PermissionError("Choose an ordinary source folder separate from private data.")

    limited = False
    if visible is not None:
        candidates = [
            (0, entry, build_shelf._LANGUAGES.get(Path(entry).suffix.lower()))
            for entry in visible
            if _include(Path(entry))
        ]
    else:
        try:
            with files.opened(str(base), os.O_PATH) as fd:
                is_file = stat.S_ISREG(os.fstat(fd).st_mode)
        except OSError:
            raise ValueError("Choose an accessible workspace folder or source file.") from None
        if is_file:
            language = build_shelf._LANGUAGES.get(base.suffix.lower())
            if language not in _SUPPORTED:
                raise ValueError("Choose Python, Rust, JavaScript or TypeScript source.")
            candidates = [(0, str(base), language)]
        else:
            candidates, _, limited = build_shelf._scan(
                files, protected, base, include=_include, check=check
            )

    ranked = []
    budget = {"bytes": _TOTAL, "files": _FILES}
    scanned = 0
    # Read matching filenames first so older files survive the scan budget.
    # Preserve recency for tied paths and for a blank overview.
    sources = [
        (_path_score(entry, terms), entry, language)
        for _, entry, language in candidates
        if language in _SUPPORTED
    ]
    if terms:
        sources.sort(key=itemgetter(0), reverse=True)
    for priority, entry, language in sources:
        check()
        if not budget["files"] or not budget["bytes"]:
            limited = True
            break
        budget["files"] -= 1
        try:
            entries, clipped = _read(files, entry, language, budget, visible)
        except (ValueError, OSError):
            limited = True
            continue
        scanned += 1
        priority, result, partial = _rank(entry, language, entries, terms, priority)
        limited |= clipped or partial
        if priority or not terms:
            if visible is not None:
                result["id"] = visible[entry]
            ranked.append((priority, result))

    results = []
    budget = _CHARS
    for _, item in sorted(ranked, key=lambda pair: -pair[0]):
        budget -= len(json.dumps(item, ensure_ascii=False))
        if len(results) == _RESULTS or budget < 0:
            limited = True
            break
        results.append(item)
    check()
    return {"path": str(base), "files": results, "scanned": scanned, "limited": limited}
