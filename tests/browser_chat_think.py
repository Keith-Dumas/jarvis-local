"""Check one-turn Qwen reasoning at desktop and phone widths with a fake model."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import new_chat, open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis import model_controls, qwen4


def check(browser, width):
    fixture = test_release.WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": width, "height": 800})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
    try:
        model_controls.save_token_budget(fixture.db, 16384, 2048, native=True)
        with (
            patch.object(
                fixture.provider, "models", return_value=[qwen4.ABLITERATED_MODEL, "other"]
            ),
            patch.object(fixture.agent, "ask", return_value="Correct") as ask,
        ):
            page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
            open_workspace(page, "chat")
            think = page.locator("#chat-think")
            select = page.locator("#model")
            expect(think).to_be_hidden()
            select.select_option(qwen4.ABLITERATED_MODEL)
            expect(think).to_be_visible()
            page.locator("#chat-builds").click()
            shelf = page.locator("#build-shelf")
            expect(shelf).to_contain_text("No builds here yet")
            shelf.get_by_role("button", name="Close").click()
            expect(shelf).to_have_count(0)
            think.click()
            expect(think).to_have_attribute("aria-pressed", "true")
            select.select_option("other")
            expect(think).to_be_hidden()
            select.select_option(qwen4.ABLITERATED_MODEL)
            expect(think).to_have_attribute("aria-pressed", "false")
            think.click()
            new_chat(page)
            expect(think).to_have_attribute("aria-pressed", "false")
            think.click()
            for index, want in enumerate([True, False], 1):
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.locator("#prompt").fill("Compare two values")
                with page.expect_response("**/api/chat") as response:
                    page.locator("#send").click()
                assert response.value.status == 202
                expect(think).to_be_enabled()
                expect(think).to_have_attribute("aria-pressed", "false")
                assert ask.call_count == index
                assert ask.call_args.kwargs.get("think", False) is want
            assert not errors, errors
    finally:
        page.close()
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": cache}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width in (1366, 320):
            check(browser, width)
        browser.close()
    print("One-reply Think passed on desktop and mobile.")
