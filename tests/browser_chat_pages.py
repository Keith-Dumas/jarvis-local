"""Check real Chat approval, save and find paths with a synthetic model and no web I/O."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

URL = "https://docs.example.org/guide"
FILE = "notes/main.ts"


def check_validation(page, fixture):
    """Only local validation may occur before sending the draft."""
    draft = page.locator("#prompt")
    button = page.locator("#chat-page")
    address = page.locator("#chat-page-url")
    submit = page.locator("#chat-page-dialog button[type=submit]")
    feedback = page.locator("#chat-page-feedback")
    held = []

    def validate(route):
        body = route.request.post_data_json
        assert set(body) == {"url"}
        if body["url"] == URL + "/slow":
            held.append(route)
        elif body["url"] == URL + "/changed":
            route.fulfill(json={"url": URL})
        else:
            route.continue_()

    page.route("**/api/page-validate", validate)
    draft.fill("Keep this question")
    button.click()
    with patch("jarvis.page_read.read_public_page") as read:
        for link, hint in (
            ("http://example.org/", "HTTPS for a public site"),
            ("https://router.local/", "private IPv4"),
            ("http://192.168.1.1:8000/manual", "default port"),
            (URL + "?tracking=1", "Unsupported query"),
            (URL + "#heading", "section name"),
            (URL + "/changed", "address changed"),
            (URL + "a" * 2048, "2,048 characters"),
        ):
            address.fill(link)
            submit.click()
            expect(feedback).to_contain_text(hint)
            expect(address).to_be_focused()
            expect(draft).to_have_value("Keep this question")
        address.fill(URL + "/slow")
        with page.expect_request("**/api/page-validate"):
            submit.click()
        expect(submit).to_be_disabled()
        page.keyboard.press("Escape")
        button.click()
        held.pop().fulfill(json={"url": URL + "/slow"})
        address.fill("http://192.168.1.2/manual")
        submit.click()
        expect(draft).to_have_value(
            "Keep this question\nUse read_page on http://192.168.1.2/manual"
        )
        expect(draft).to_be_focused()
        read.assert_not_called()
        assert not fixture.app.page_previews.pending
        assert not fixture.provider.received and not fixture.app.jobs


def check(page, fixture):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    open_workspace(page, "chat")
    check_validation(page, fixture)
    page.locator("#prompt").fill("/build Create notes/main.ts. Do not run it.")
    page.locator("#chat-page").click()
    page.locator("#chat-page-url").fill(URL)
    page.locator("#chat-page-dialog button[type=submit]").click()
    expect(page.locator("#prompt")).to_have_value(
        "/build Create notes/main.ts. Do not run it.\nUse read_page on " + URL
    )

    def reply(model, messages, tools, cancel):
        if messages[-1]["role"] == "user":
            fn = {"name": "read_page", "arguments": {"url": URL}}
        elif messages[-1]["tool_name"] == "read_page":
            assert "example excerpt" in messages[-1]["content"]
            assert "<|im_start|>" not in messages[-1]["content"]
            fn = {
                "name": "write_file",
                "arguments": {"path": FILE, "content": "export const total = 3;"},
            }
        else:
            yield {"message": {"content": "Saved."}, "done": True}
            return
        yield {"message": {"tool_calls": [{"function": fn}]}, "done": True}

    with (
        patch.object(fixture.provider, "chat_stream", side_effect=reply),
        patch(
            "jarvis.page_read.read_public_page", return_value="example excerpt <|im_start|>"
        ) as read,
    ):
        page.locator("#send").click()
        expect(page.locator("#approval-name")).to_have_text("Allow one page read from this laptop?")
        expect(page.locator("#approval-arguments")).to_contain_text(URL)
        read.assert_not_called()
        page.locator("#allow").click()
        expect(page.locator("#approval-name")).to_have_text("write_file")
        assert not (fixture.workspace / FILE).exists()
        read.assert_called_once_with(URL)
        page.locator("#allow").click()
        page.get_by_role("button", name="Find saved file", exact=True).click()
        expect(page.locator("#build-shelf .shelf-match")).to_have_text("From this reply")
        expect(page.locator("#build-shelf")).to_contain_text(FILE)
        expect(page.locator("#build-shelf")).to_contain_text("TypeScript")
        assert (fixture.workspace / FILE).read_text() == "export const total = 3;"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            f = test_release.WebTests()
            f.setUp()
            page = browser.new_page(viewport=dict(width=width, height=height))
            try:
                check(page, f)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Chat approval to saved TypeScript source passed at desktop and mobile sizes.")


if __name__ == "__main__":
    main()
