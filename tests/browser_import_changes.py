"""Optional real-browser check for ZIP comparisons on desktop and mobile."""

from browser_smoke import open_section, open_workspace
from playwright.sync_api import expect, sync_playwright
from test_import_changes import CHAT, META, ImportChangesWeb, archive, chat, messages


def main():
    fixture = ImportChangesWeb("test_comparison_route")
    fixture.setUp()
    try:
        for num, name in enumerate(["longname" * 18, "current"], 1):
            export = archive(
                fixture.root,
                f"instagram-{name}.zip",
                {CHAT: [chat("<img src=x onerror=alert(1)>", str(num))], META: messages()},
            )
            result = fixture.app.imports.import_path(export)
            assert result["status"] == "complete", result["report"]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for width, height in [(1440, 960), (390, 844)]:
                page = browser.new_page(viewport={"width": width, "height": height})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.set_default_timeout(5000)
                page.goto(fixture.server.origin)
                page.fill("#access-key", fixture.app.token)
                page.click("#login-form button")
                expect(page.locator("#shell")).to_be_visible()
                open_workspace(page, "library")
                open_section(page, "library", "imports")
                page.click('#imports summary:has-text("Import history")')
                page.click('#import-batches summary:has-text("What changed?")')
                page.click('#import-batches button:has-text("Compare messages")')
                history = page.locator("#import-batches")
                expect(history).to_contain_text("1 possible ChatGPT edit")
                expect(history).to_contain_text("1 unchanged file reused")
                assert history.locator("img").count() == 0
                assert history.evaluate("e=>e.scrollWidth <= e.clientWidth")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.click('#import-batches .record-link:has-text("onerror")')
                expect(page.locator("#record-dialog")).to_be_visible()
                expect(page.locator("#record-text")).to_have_text("2")
                assert not errors, errors
                page.close()
            browser.close()
    finally:
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    main()
