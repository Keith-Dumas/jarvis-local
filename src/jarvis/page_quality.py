"""Offline, aggregate-only checks on pasted HTML. No DOM execution or resource loading."""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote

MAX_BYTES = 512 * 1024
_DEPTH = 128
_MARKUP_LIMIT = 32_768
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_INERT = set("script style template noscript iframe svg math object".split())
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Only elements with required end tags. HTML permits omitted ends for p, li,
# html, body, table sections and several others.
_STRUCTURAL = _HEADINGS | set(
    "article aside blockquote details dialog div dl fieldset figure footer form "
    "header main nav ol section table ul".split()
)
_INVALID = "Use a short HTML page with readable markup."


@dataclass(slots=True)
class _Element:
    tag: str
    skip: bool
    label: _Element | None = None
    target: str | None = None
    text: bool = False


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [_Element("", False)]
        self.markup = False
        self.ids = set()
        self.anchors = set()
        self.links = []
        self.controls = []
        self.labelled = set()
        self.last_heading = 0
        self.counts = dict(
            missing_alt=0,
            missing_labels=0,
            broken_links=0,
            duplicate_ids=0,
            missing_title=1,
            missing_lang=1,
            missing_h1=1,
            missing_viewport=1,
            missing_description=1,
            heading_skips=0,
            unclosed_tags=0,
        )

    def handle_starttag(self, tag, attrs):
        if len(self.stack) > _DEPTH or len(attrs) > 512:
            raise ValueError(_INVALID)
        self.markup = True
        # HTML uses the first occurrence of a repeated attribute.
        a = {k: v or "" for k, v in reversed(attrs)}
        parent = self.stack[-1]
        skip = parent.skip or tag in _INERT or "hidden" in a
        label = parent if parent.tag == "label" and parent.target is None else parent.label
        element = _Element(tag, skip, label)
        if tag not in _VOID:
            self.stack.append(element)
        if skip:
            return
        key = a.get("id", "")
        if key:
            if key in self.ids:
                self.counts["duplicate_ids"] += 1
            self.ids.add(key)
        name = a.get("name", "")
        aria = bool(a.get("aria-label", "").strip())
        if tag == "html" and (a.get("lang") or a.get("xml:lang", "")).strip():
            self.counts["missing_lang"] = 0
        elif tag == "meta" and a.get("content", "").strip():
            kind = name.strip().lower()
            if kind in ("viewport", "description"):
                self.counts["missing_" + kind] = 0
        elif tag in _HEADINGS:
            level = int(tag[1])
            if self.last_heading and level > self.last_heading + 1:
                self.counts["heading_skips"] += 1
            self.last_heading = level
            element.text = aria
        elif tag in ("a", "area"):
            if tag == "a" and name:
                self.anchors.add(name)
            href = a.get("href", "").strip()
            if href.startswith("#") and len(href) > 1:
                fragment = unquote(href[1:])
                # Ignore client routes, link-to-text directives and the built-in top target.
                if (
                    not any(ch in fragment for ch in "/!?=")
                    and ":~:" not in fragment
                    and fragment.lower() != "top"
                ):
                    self.links.append(fragment)
        elif tag == "img":
            # Empty alt is valid on decorative images.
            if "alt" not in a:
                self.counts["missing_alt"] += 1
            if a.get("alt", "").strip() or aria:
                parent.text = True
        elif tag == "label":
            element.target = a.get("for")
            element.text = aria
            element.label = None
        elif tag in ("input", "textarea", "select", "button"):
            kind = a.get("type", "").strip().lower() if tag == "input" else ""
            if aria or kind in ("hidden", "reset", "submit"):
                return
            if kind == "image" and a.get("alt", "").strip():
                return
            if kind == "button" and a.get("value", "").strip():
                return
            self.controls.append(
                (
                    key,
                    label,
                    a.get("aria-labelledby", "").split(),
                    element if tag == "button" else None,
                )
            )

    def handle_data(self, text):
        if not self.stack[-1].skip and text.strip():
            self.stack[-1].text = True

    def _finish(self, unclosed):
        element = self.stack.pop()
        if element.skip:
            return
        tag = element.tag
        if unclosed and tag in _STRUCTURAL:
            self.counts["unclosed_tags"] += 1
        if not element.text:
            return
        if tag == "title":
            self.counts["missing_title"] = 0
        elif tag == "h1":
            self.counts["missing_h1"] = 0
        elif tag == "label" and element.target:
            self.labelled.add(element.target)
        if tag not in ("textarea", "select", "button"):
            self.stack[-1].text = True

    def handle_endtag(self, tag):
        # Bounded search so unmatched closing tags cannot cause quadratic work.
        for index in range(len(self.stack) - 1, 0, -1):
            item = self.stack[index]
            if item.tag == tag:
                while len(self.stack) - 1 > index:
                    self._finish(True)
                self._finish(False)
                return
            if item.tag in _INERT:
                return

    def result(self):
        while len(self.stack) > 1:
            self._finish(True)
        if not self.markup:
            raise ValueError(_INVALID)
        self.counts["broken_links"] = sum(
            target not in self.ids and target not in self.anchors for target in self.links
        )
        for key, label, references, button in self.controls:
            if not (
                key in self.labelled
                or (label and label.text)
                or (button and button.text)
                or any(ref in self.ids for ref in references)
            ):
                self.counts["missing_labels"] += 1
        return self.counts


def check(html: str) -> dict[str, int]:
    """Return static hints, without returning any source text or resolving URLs."""
    if type(html) is not str or len(html) > MAX_BYTES:
        raise ValueError("Use HTML up to 512 KiB.")
    try:
        size = len(html.encode("utf-8"))
    except UnicodeError:
        raise ValueError(_INVALID) from None
    if size > MAX_BYTES:
        raise ValueError("Use HTML up to 512 KiB.")
    if not html.strip() or "\x00" in html or html.count("<") > _MARKUP_LIMIT:
        raise ValueError(_INVALID)
    try:
        page = _Page()
        page.feed(html)
        page.close()
        return page.result()
    except (AssertionError, ValueError, OverflowError, RecursionError):
        raise ValueError(_INVALID) from None
