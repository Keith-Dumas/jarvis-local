"""Check on-demand comparison on a synthetic, temporary library in Chromium."""

import sys
import threading
from dataclasses import replace
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_instagram_matches import ComparisonTests
from verify_projects_ui import open_workspace

from jarvis.web import LocalServer, WebApp


def main():
    fixture = ComparisonTests()
    fixture.setUp()
    try:
        candidate = "<b>new label</b>"
        fixture.export("Robin", "1", handle="same_person")
        fixture.export(candidate, "2", handle="same_person")
        fixture.agent.settings = replace(fixture.settings, import_watch=False)
        app = WebApp(fixture.agent, "synthetic-comparison-token-" * 2)
        with LocalServer(("127.0.0.1", 0), app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1280, "height": 900})
                    errors = []
                    requests = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on("request", lambda request: requests.append(request.url))
                    page.goto(server.origin + "/#token=" + app.token)
                    open_workspace(page, "memory")
                    page.locator("#memory-tab-accounts").click()
                    pane = page.locator("#instagram-comparison")
                    row = page.locator("#import-authors .card").filter(has_text=candidate)
                    expect(row).to_be_visible()
                    assert not any("instagram-people/matches" in url for url in requests)
                    compare = pane.get_by_role("button", name="Compare Instagram exports")
                    compare.click()
                    expect(pane.get_by_role("heading", name=candidate)).to_be_visible()
                    expect(pane.locator("b")).to_have_count(0)
                    expect(pane).to_contain_text("Same username in 2 export profiles")
                    expect(pane).to_contain_text("4 identical messages")
                    expect(pane).not_to_contain_text("same_person")
                    expect(pane).not_to_contain_text("synthetic private")
                    for label, sender in (("confirmed", "Robin"), ("candidate", candidate)):
                        pane.get_by_role("button", name=f"Open {label} example").click()
                        expect(page.locator("#record-attribution")).to_contain_text(sender)
                        page.locator("#record-close").click()
                    page.set_viewport_size({"width": 375, "height": 812})
                    assert pane.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                    pane.get_by_role("button", name="Show in sender list").click()
                    expect(row).to_be_focused()
                    expect(row.get_by_role("button", name="This is me")).to_be_visible()
                    with fixture.db.connect() as c:
                        assert (
                            c.execute("SELECT count(*) FROM import_identities").fetchone()[0] == 0
                        )
                    row.get_by_role("button", name="This is me").click()
                    expect(pane.locator("article")).to_have_count(0)
                    expect(row).to_contain_text("Confirmed as your account")
                    compare.click()
                    expect(pane).to_contain_text("No additional match")
                    assert not errors, errors
                    browser.close()
            finally:
                server.shutdown()
                thread.join(3)
    finally:
        fixture.tearDown()
    print(
        "Instagram comparison passed on-demand review, literal rendering, source links, explicit ownership and mobile layout."
    )


if __name__ == "__main__":
    main()
