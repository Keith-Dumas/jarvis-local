"""Check the first library import and search using a disposable local server."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_continuity_ui import Provider, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def check_layout(page, name):
    for width in (320, 390, 768, 1280):
        page.set_viewport_size({"width": width, "height": 880})
        container = page.locator("#workspace-view")
        assert container.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1"), (name, width)
        output = os.environ.get("JARVIS_PREVIEW_DIR")
        if output:
            page.screenshot(path=str(Path(output) / f"library-{name}-{width}.png"))


def exercise(page, server):
    errors, writes = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "request",
        lambda req: (
            writes.append(req.url) if req.method == "POST" and "/api/import-" in req.url else None
        ),
    )
    page.set_default_timeout(6000)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#shell")).to_be_visible()
    open_workspace(page, "library")
    welcome = page.locator(".library-welcome")
    expect(welcome).to_be_visible()
    check_layout(page, "first")
    welcome.get_by_role("button", name="Try a sample note").click()
    selected = page.locator("#import-file")
    expect(page.locator("#import-status")).to_contain_text("Scan inbox now")
    expect(page.locator("#library-upload-note")).to_contain_text("Fictional note")
    assert selected.evaluate("el=>el.files[0].name") == "fernlight-trail.txt"
    assert not writes and not any(server.app.agent.settings.inbox.iterdir())
    check_layout(page, "sample")

    page.get_by_role("button", name="Clear selection").click()
    expect(page.locator("#upload-button")).to_be_disabled()
    page.locator(".library-drop").evaluate("""drop=>{
        const dataTransfer = new DataTransfer();
        dataTransfer.items.add(new File(['Synthetic'], 'other.txt'));
        drop.dispatchEvent(new DragEvent('drop', {dataTransfer,cancelable:true,bubbles:true}));
    }""")
    assert selected.evaluate("el=>el.files[0].name") == "other.txt"
    page.evaluate("()=>stageLibrarySample()")
    assert selected.evaluate("el=>el.files[0].name") == "other.txt"
    expect(page.locator("#library-upload-note")).to_contain_text("still selected")
    assert not writes
    page.get_by_role("button", name="Clear selection").click()
    page.get_by_role("button", name="Try a sample note").click()
    page.locator("#upload-button").click()
    expect(page.locator("#library-upload-note")).to_contain_text("saved to the inbox")
    assert len(writes) == 1 and server.app.imports.store.summary()["records"] == 0
    # Simulate navigating away before the first document has finished indexing.
    # Keep the real scan and search endpoints, but control the completion order.
    resume = threading.Event()
    scan = server.app.imports.scan
    queries = []
    page.on(
        "request",
        lambda req: queries.append(req.url) if req.url.endswith("/api/continuity/search") else None,
    )
    held = []
    with patch.object(server.app.imports, "scan", lambda: resume.wait(15) and scan()):
        try:
            page.locator("#scan-inbox").click()
            expect(page.locator("#imports")).to_contain_text("Scan queued")
            page.locator("#imports").get_by_role("button", name="Search library").click()
            query = page.locator("#knowledge-query")
            query.fill("Fernlight")
            query.press("Enter")
            expect(page.locator(".library-empty")).to_be_visible()
            # A second search started before the scan can finish after it.
            page.route("**/api/continuity/search", lambda route: held.append(route), times=1)
            with page.expect_request("**/api/continuity/search"):
                query.press("Enter")
            expect(page.locator(".library-empty")).to_be_hidden()
        finally:
            resume.set()
        expect(page.locator("#import-records")).to_contain_text("fernlight-trail", timeout=15000)
    expect(welcome).to_be_hidden()
    expect(query).to_have_value("Fernlight")
    expect(page.locator("#library-index-status")).to_contain_text("Search again")
    expect(page.locator(".library-empty")).to_be_hidden()
    assert len(queries) == 2
    with page.expect_response("**/api/continuity/search"):
        held.pop().fulfill(json=[])
    expect(page.locator("#library-index-status")).to_contain_text("Search again")
    expect(page.locator(".library-empty")).to_be_hidden()
    query.press("Enter")
    expect(page.locator("#knowledge-results")).to_contain_text("blue footbridge")
    expect(page.locator("#library-index-status")).to_be_hidden()
    assert len(queries) == 3
    query.clear()
    page.locator("#library-add-files").click()
    expect(page.locator("#import-summary")).to_contain_text("1 record")
    page.get_by_role("button", name="Search for Fernlight").click()
    expect(page.locator("#knowledge-results")).to_contain_text("blue footbridge")
    expect(welcome).to_be_hidden()
    check_layout(page, "found")
    page.locator("#knowledge-query").fill("UnknownSampleFixture")
    page.locator("#knowledge-query").press("Enter")
    expect(page.locator(".library-empty")).to_be_visible()
    page.locator("#library-add-files").click()
    expect(selected).to_be_visible()
    page.get_by_role("button", name="Search for Fernlight").click()
    expect(page.locator("#knowledge-query")).to_have_value("UnknownSampleFixture")
    page.locator("#library-options > summary").click()
    page.locator("#knowledge-author").fill("Test")
    page.get_by_role("button", name="Clear filters").click()
    expect(page.locator("#knowledge-author")).to_have_value("")
    expect(page.locator("#knowledge-query")).to_have_value("UnknownSampleFixture")
    page.locator("#theme-toggle").click()
    check_layout(page, "filters-light")
    page.locator("#library-add-files").click()
    page.route(
        "**/api/imports",
        lambda route: route.fulfill(
            json={
                **route.fetch().json(),
                "inbox": "/synthetic/" + "a" * 280,
                "watching": True,
                "paused": True,
            }
        ),
    )
    page.locator("#refresh-imports").click()
    expect(page.locator("#import-status")).to_contain_text("resume automatic imports")
    check_layout(page, "paused-light")
    assert len(writes) == 2
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        settings = Settings(
            home,
            home / "workspace",
            home / "library.db",
            "http://unused",
            "fixture",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        tools = ToolExecutor(settings.workspace, db, retriever)
        app = WebApp(
            JarvisAgent(settings, db, provider, retriever, tools), "synthetic-library-" * 3
        )
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                exercise(browser.new_page(viewport={"width": 1280, "height": 880}), server)
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
    print(
        "Verified sample staging, separate local upload, inbox scan, search, pause and narrow screens."
    )


if __name__ == "__main__":
    main()
