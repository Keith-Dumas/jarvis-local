"""Exercise the People timeline against disposable local text on desktop and mobile."""

import json
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_section
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def inspect(page, server, width):
    errors = []
    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(str(error)))

    def local(route):
        req = route.request
        if req.url.startswith(server.origin + "/") and (
            req.method == "GET"
            or req.url in {server.origin + "/api/people/link", server.origin + "/api/people/unlink"}
        ):
            route.continue_()
        else:
            errors.append("Unexpected request")
            route.abort()

    page.route("**/*", local)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    page.evaluate("selectWorkspace('library')")
    open_section(page, "library", "people")
    panel = page.locator("#people-timeline")
    events = panel.locator("article")
    expect(events).to_have_count(24)
    expect(events.first).to_contain_text("Sample 27")
    events.first.get_by_text("Open source").click()
    expect(page.locator("#record-origins")).to_contain_text("instagram-fixture")
    page.keyboard.press("Escape")
    panel.get_by_text("Next page", exact=True).click()
    expect(events).to_have_count(4)
    panel.get_by_text("Previous", exact=True).click()
    expect(events).to_have_count(24)
    panel.locator("#people-source").select_option("instagram")
    panel.locator("#people-author").fill("Jo")
    expect(panel.locator("#people-senders option")).to_have_count(1)
    panel.locator("#people-author").fill("Jordan")
    panel.get_by_text("Apply", exact=True).click()
    expect(events).to_have_count(14)
    events.first.get_by_text("Link sender").click()
    dialog = page.locator("#people-dialog")
    expect(dialog).to_contain_text("sample-thread")
    dialog.locator("#people-name").fill("<img src=x> Friend")
    dialog.get_by_text("Confirm link").click()
    expect(panel.locator("#people-person option")).to_have_count(2)
    expect(panel.locator("img")).to_have_count(0)
    panel.get_by_text("Reset", exact=True).click()
    expect(events).to_have_count(24)
    events.nth(1).get_by_text("Link sender").click()
    dialog.locator("select").select_option(index=1)
    dialog.get_by_text("Confirm link").click()
    expect(events.nth(1)).to_contain_text("Friend")
    events.first.get_by_text("<img src=x> Friend").click()
    panel.locator("summary").click()
    expect(panel.locator(".pt-link")).to_have_count(2)
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if folder := os.environ.get("JARVIS_PEOPLE_SHOTS"):
        page.screenshot(path=Path(folder) / f"people-{width}.png")
    for remaining in [1, 0]:
        panel.get_by_text("Unlink", exact=True).first.click()
        dialog.get_by_text("Remove link").click()
        expect(panel.locator(".pt-link")).to_have_count(remaining)
        if remaining:
            panel.locator("summary").click()
    expect(panel.locator("#people-person option")).to_have_count(1)
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver:
        root = Path(tmp)
        with (
            patch.dict(os.environ, {"HOME": tmp, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
            driver.chromium.launch() as browser,
        ):
            app = fixture(root)
            db = app.agent.database
            for source, index in [("instagram", 1), ("meta", 0)]:
                path = root / (source + "-fixture.json")
                path.write_text(
                    json.dumps(
                        {
                            "thread_path": "sample-thread",
                            "title": "Weekend plans",
                            "messages": [
                                {
                                    "sender_name": "Jordan" if index else "J.",
                                    "timestamp_ms": 1700000000000 + i * 1000,
                                    "content": f"Sample {i} — <b>Test</b>",
                                }
                                for i in range(index, 28, 2)
                            ],
                        }
                    )
                )
                app.imports.import_path(path)
            with LocalServer(("127.0.0.1", 0), app) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    for width in (1366, 390, 320):
                        with browser.new_context(
                            viewport={"width": width, "height": 840}
                        ) as context:
                            inspect(context.new_page(), server, width)
                finally:
                    server.shutdown()
                    thread.join(2)
            assert not app.agent.ollama.received
            with db.connect() as c:
                assert c.execute("SELECT count(*) FROM people_links").fetchone()[0] == 0
    print(
        "Verified private links, reversal, source citations, sender filters and timeline paging at three widths."
    )


if __name__ == "__main__":
    main()
