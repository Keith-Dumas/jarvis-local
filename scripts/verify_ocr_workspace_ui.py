"""Synthetic OCR workspace navigation, draft protection, and responsive review."""

import base64
import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def open_workspace(page, view):
    button = page.locator(f'#workspace-nav [data-view="{view}"]')
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            "qwen3.5:4b",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        imports = ImportService(settings, db)
        source = root / "synthetic-scan.png"
        source.write_bytes(b"synthetic fixture; decoder is mocked")
        batch = imports.import_path(source)
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        app = WebApp(agent, "synthetic-ocr-workspace-token-" * 3)
        ocr = app.background.ocr
        preview = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aEioAAAAASUVORK5CYII="
        )
        errors = []
        checks = []
        with (
            patch.object(
                ocr.engine,
                "doctor",
                return_value={
                    "available": True,
                    "languages": ["eng"],
                    "detail": "Synthetic local OCR ready",
                },
            ),
            patch.object(ocr.engine, "pages", return_value=2),
            patch.object(
                ocr.engine,
                "extract",
                return_value={
                    "text": "Cedar synthetic OCR original",
                    "preview": preview,
                    "method": "tesseract",
                    "confidence": 95.0,
                },
            ),
        ):
            job_id = app.background.enqueue("ocr", {"record_id": record}, {"last_page": 2})
            for _ in range(2):
                app.background.step(next(j for j in app.background.list() if j["id"] == job_id))
            extracted = {item["page"]: item for item in ocr.pages(status="all")["pages"]}
            server = LocalServer(("127.0.0.1", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(server.origin + "/#token=" + app.token)
                    page.locator("#shell").wait_for(state="visible")
                    open_workspace(page, "library")
                    page.locator("#open-ocr").click()
                    expect(page.locator("#ocr-status")).to_contain_text("OCR ready")
                    assert page.locator("#ocr-dialog").evaluate("el=>el.tagName") == "SECTION"
                    page.locator("#ocr-pages .record-link").filter(has_text="page 1").click()
                    expect(page.locator("#ocr-text")).to_have_value("Cedar synthetic OCR original")
                    expect(page.locator("#ocr-image-pane")).to_be_visible()
                    expect(page.locator("#ocr-text-pane")).to_be_visible()
                    checks.append("inline desktop image and text review")

                    draft = "Cedar unsaved draft <script>text remains inert</script>"
                    page.locator("#ocr-text").fill(draft)
                    page.locator("#ocr-close").click()
                    expect(page.locator("#ocr-dialog")).to_be_hidden()
                    page.locator("#open-ocr").click()
                    expect(page.locator("#ocr-text")).to_have_value(draft)
                    page.locator("#ocr-pages .record-link").filter(has_text="page 2").click()
                    expect(page.locator("#ocr-notice")).to_contain_text("Save your draft")
                    expect(page.locator("#ocr-text")).to_have_value(draft)
                    page.locator("#ocr-candidates .record-link").click()
                    expect(page.locator("#ocr-text")).to_have_value(draft)
                    checks.append("draft survives navigation and blocks page or source replacement")

                    locked_review = []

                    def check_review_lock(route):
                        assert page.locator("#ocr-text").is_disabled()
                        assert page.get_by_role(
                            "button", name="Save draft", exact=True
                        ).is_disabled()
                        locked_review.append(True)
                        route.continue_()

                    page.route(server.origin + "/api/ocr/review", check_review_lock, times=1)
                    page.get_by_role("button", name="Save draft", exact=True).click()
                    expect(page.locator("#ocr-notice")).to_have_text("Review saved.")
                    expect(page.locator("#ocr-text")).to_be_enabled()
                    assert locked_review == [True]
                    assert ocr.page(extracted[1]["id"])["text"] == draft
                    checks.append(
                        "explicit save locks edits until the authenticated review API completes"
                    )

                    delayed_draft = "Typed while another page was loading"

                    def delayed_page(route):
                        response = route.fetch()
                        page.locator("#ocr-text").fill(delayed_draft)
                        route.fulfill(response=response)

                    second_page_url = server.origin + "/api/ocr/page?id=" + extracted[2]["id"]
                    page.route(second_page_url, delayed_page, times=1)
                    page.locator("#ocr-pages .record-link").filter(has_text="page 2").click()
                    expect(page.locator("#ocr-text")).to_have_value(delayed_draft)
                    page.get_by_role("button", name="Revert unsaved edits", exact=True).click()
                    expect(page.locator("#ocr-text")).to_have_value(draft)
                    checks.append("late page response cannot replace newly typed text")

                    page.set_viewport_size({"width": 390, "height": 844})
                    expect(page.locator("#ocr-show-image")).to_be_visible()
                    expect(page.locator("#ocr-text-pane")).to_be_visible()
                    expect(page.locator("#ocr-image-pane")).to_be_hidden()
                    page.locator("#ocr-show-image").click()
                    expect(page.locator("#ocr-image-pane")).to_be_visible()
                    expect(page.locator("#ocr-text-pane")).to_be_hidden()
                    page.locator("#ocr-show-text").click()
                    expect(page.locator("#ocr-text")).to_have_value(draft)
                    assert page.locator("#ocr-dialog").evaluate(
                        "el=>el.scrollWidth<=el.clientWidth+1"
                    )
                    checks.append(
                        "mobile Image/Text switch uses preserved review DOM without overflow"
                    )

                    page.get_by_role("button", name="View original source", exact=True).click()
                    expect(page.locator("#record-dialog")).to_be_visible()
                    page.get_by_role(
                        "button", name="Extract text from this source", exact=True
                    ).click()
                    expect(page.locator("#record-dialog")).to_be_hidden()
                    expect(page.locator("#ocr-dialog")).to_be_visible()
                    checks.append("source action closes modal before opening inline OCR")
                    browser.close()
                assert not errors, errors
                report = {
                    "synthetic_data_only": True,
                    "mocked_decoder": True,
                    "real_server_and_review_api": True,
                    "checks": checks,
                    "javascript_errors": errors,
                }
                output = Path(__file__).resolve().parents[1] / "dist"
                output.mkdir(exist_ok=True)
                (output / "v095-ocr-workspace-ui.json").write_text(
                    json.dumps(report, indent=2) + "\n"
                )
                print(json.dumps(report))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)


if __name__ == "__main__":
    main()
