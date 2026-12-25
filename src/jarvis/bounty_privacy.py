"""Best-effort masking for short, user-supplied case notes and their local export.

Detection is heuristic. Inspect the result before sharing. This module never
resolves a URL, opens a referenced file or adds fields from the environment.
"""

import re

MASK = "[redacted]"

# A clipped paste can end in the middle of a private key. Hide the remaining
# material in that field, without consuming any subsequent report fields.
_PEM = re.compile(
    r"-----BEGIN (?:[A-Z0-9-]+ ){0,4}PRIVATE KEY(?: BLOCK)?-----"
    r".*?(?:-----END (?:[A-Z0-9-]+ ){0,4}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.I | re.S,
)
# Keep a quoted value together, including spaces, escaped quotes and a
# truncated final line. The alternatives consume distinct initial characters.
_QUOTED = r"""(?:"(?:[^"\\\r\n]|\\[^\r\n]?)*+"?|'(?:[^'\\\r\n]|\\[^\r\n]?)*+'?)"""
_HEADER = re.compile(
    r"""(?P<label>(?<![\w-])(?:proxy-authorization|authorization|(?:set-)?cookies?)"""
    r"""["']?[ \t]*[:=][ \t]*)(?P<value>"""
    + _QUOTED
    + r"|[^\r\n]+|(?=\r?\n[ \t]))(?:\r?\n[ \t][^\r\n]*)*",
    re.I,
)
_URL = re.compile(
    r"""(?P<scheme>(?:[a-z][a-z0-9.+-]{0,31}:)?//|/"""
    r"""|(?<![\w.-])(?:[\w-]{1,63}\.){1,8}[a-z]{2,63}(?=[?#]))"""
    r"""(?P<rest>[^\s<>"`]+)""",
    re.I,
)
_BEARER = re.compile(r"(?i)\b(bearer[ \t]+)[^\s,;]+")
_FIELD = re.compile(
    r"""(?P<label>(?<![\w.-])(?:[\w.-]{1,48}[-_.])?"""
    r"""(?:pass(?:word|wd|phrase)|pwd|(?:access|refresh|auth|id|session|csrf)?[-_ ]?token"""
    r"""|(?:api|private|secret|access|signing)[-_ ]?key|(?:client|api)?[-_ ]?secret"""
    r"""|session(?:[-_ ]?id)?|jsessionid)["']?[ \t]*[:=][ \t]*)"""
    r"""(?P<value>""" + _QUOTED + r"|[^\s,;]+)",
    re.I,
)
_KEY = re.compile(
    r"(?<![\w-])(?:sk-(?:proj-|ant-)?|(?:sk|rk)_(?:live|test)_|gh[pousr]_|github_pat_"
    r"|glpat-|hf_|xox[baprs]-|AKIA|ASIA|AIza)[a-zA-Z0-9_-]{8,}"
    r"|\beyJ[\w-]+\.eyJ[\w-]+\.[\w-]+"
)
_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[\w-]+(?:\.[\w-]+)+")
_FIELDS = (
    ("title", "Title"),
    ("program", "Program"),
    ("scope", "Scope"),
    ("contact", "Contact"),
    ("valid_until", "Valid until"),
    ("status", "Status"),
    ("observed", "Observed behavior"),
    ("impact", "Impact"),
    ("evidence", "Evidence"),
    ("mitigation", "Mitigation"),
)


def _mask(match):
    value = match["value"]
    quote = value[:1] if value[:1] in ("'", '"') else ""
    return match["label"] + quote + MASK + quote


def _url(match):
    scheme = match["scheme"]
    # Preserve punctuation outside links. An apostrophe can also be part
    # of userinfo or a query, so never use it to cut a URL in the middle.
    raw = match["rest"]
    body = raw.rstrip(".,;:!')}")
    path, fragment, fragment_value = body.partition("#")
    path, query, query_value = path.partition("?")
    if scheme.endswith("//"):
        authority, slash, tail = path.partition("/")
        _, at, host = authority.rpartition("@")
        if at:
            path = MASK + at + host + slash + tail
    if query_value:
        query += MASK
    if fragment_value:
        fragment += MASK
    return scheme + path + query + fragment + raw[len(body) :]


def redact(text: str) -> str:
    """Mask recognizable credentials and contact details in a bounded report field."""
    text = _PEM.sub(MASK, text)
    # Masking adjacent material can expose a new token boundary. A second
    # bounded pass makes saving a report and then exporting it consistent.
    for _ in range(2):
        before = text
        text = _HEADER.sub(_mask, text)
        text = _URL.sub(_url, text)
        text = _BEARER.sub(r"\1" + MASK, text)
        text = _FIELD.sub(_mask, text)
        text = _KEY.sub(MASK, text)
        text = _EMAIL.sub(MASK, text)
        if text == before:
            break
    return text


def markdown(record: dict) -> str:
    """Export only public case fields as literal blocks with fixed headings."""
    lines = ["# Security report", ""]
    for name, label in _FIELDS:
        value = record.get(name)
        text = redact(value) if isinstance(value, str) else ""
        # Indent *every* line. Pasted Markdown fences, HTML or image links
        # cannot close an indented literal block or inject another heading.
        lines.extend(["## " + label, ""])
        lines.extend("    " + part for part in (text.splitlines() or ["—"]))
        lines.append("")
    return "\n".join(lines)
