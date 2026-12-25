"""Local Chromium integration checks for Chat and Build here. No model or personal data."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import new_chat, open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import agents
from jarvis.routing import MODELS


def exercise(page, fixture, builder):
    errors = []
    page.set_default_timeout(5000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    path = fixture.workspace / "demo.txt"
    original = "first\nOLD PRIVATE VALUE\nlast\n"
    proposed = "first\n<img src=x>\u202e\nlast\n"
    path.write_text(original)
    args = dict(path=path.name, content=proposed, overwrite=True)
    calls = iter(
        [
            {"tool_calls": [{"function": {"name": "write_file", "arguments": args}}]},
            {"content": "Saved."},
            {"content": "No more changes."},
        ]
    )

    def answer(*args, **kw):
        yield {"message": next(calls), "done": True}

    with (
        patch("jarvis.web.qwen4.assets", return_value=True),
        patch("jarvis.routing.available_memory_gib", return_value=48),
        patch.object(fixture.provider, "models", return_value=[agents.MODEL, *MODELS]),
        patch.object(fixture.provider, "chat_stream", side_effect=answer),
    ):
        if builder:
            open_workspace(page, "agents")
            page.locator("#agent-prompt").fill("Update demo.txt with the new text.")
            page.locator("#agent-build-here").click()
            page.get_by_role("button", name="Start build").click()
        else:
            new_chat(page)
            page.fill("#prompt", "write a note")
            page.click("#send")
        box = page.locator("#write-review")
        expect(box).to_be_visible()
        expect(box.locator("strong")).to_have_text("Replace file")
        expect(box.locator(".wr-line.wr-delete")).to_contain_text("OLD PRIVATE VALUE")
        expect(box.locator(".wr-line.wr-add")).to_contain_text(r"<img src=x>\u202e")
        expect(box.locator(".wr-line.wr-context")).to_have_count(2)
        expect(box.locator("img")).to_have_count(0)
        expect(box).to_contain_text("+1 added")
        expect(box).to_contain_text("−1 removed")
        assert box.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
        assert path.read_text() == original
        box.locator("summary").click()
        raw = page.locator("#approval-arguments")
        expect(raw).to_be_visible()
        assert json.loads(raw.text_content()) == args
        expect(page.locator("#allow")).to_be_enabled()
        if not builder:
            path.write_text("manual edit")
        page.locator("#allow").click()
        expect(box).to_have_count(0)
        if builder:
            expect(
                page.locator("#agent-builder").get_by_role("button", name="Close", exact=True)
            ).to_be_visible()
        else:
            expect(page.locator("#send")).to_be_enabled()
        assert path.read_text() == (proposed if builder else "manual edit")
        if builder:
            page.locator("#agent-builder").get_by_role("button", name="My builds").click()
            unlisted = page.locator("#build-shelf .shelf-unlisted")
            unlisted.locator("summary").click()
            expect(unlisted).to_contain_text("demo.txt")
            expect(unlisted).not_to_contain_text(proposed)
        assert "OLD PRIVATE VALUE" not in str(fixture.db.recent_audit())
        assert "OLD PRIVATE VALUE" not in page.locator("body").text_content()
        assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        fixture = WebTests()
        fixture.setUp()
        try:
            browser = p.chromium.launch()
            for w, h in [(1440, 900), (320, 640)]:
                for builder in (False, True):
                    page = browser.new_page(viewport=dict(width=w, height=h))
                    exercise(page, fixture, builder)
                    page.close()
            browser.close()
        finally:
            fixture.tearDown()
            fixture.doCleanups()
    print("Verified local overwrite previews in desktop and narrow Chat and Build here.")


if __name__ == "__main__":
    main()
