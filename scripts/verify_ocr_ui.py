"""Real native OCR, authenticated API and browser review on a synthetic library."""

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.ocr_engine import OcrEngine
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_ocr import FIXTURES  # noqa: E402
from verify_projects_ui import Provider  # noqa: E402


def open_workspace(page, view):
    button = page.locator(f'#workspace-nav [data-view="{view}"]')
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def new_chat(page):
    button = page.locator("#new-chat")
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def main():
    os.environ.setdefault(
        "JARVIS_OCR_RUNTIME", str(Path.home() / ".local/share/jarvis/ocr-runtime")
    )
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
        engine = OcrEngine(settings)
        assert engine.doctor()["available"]
        engine.run(["/usr/bin/python3", "-I", "-c", FIXTURES], root, threading.Event())
        imports = ImportService(settings, db)
        batch = imports.import_path(root / "scan.pdf")
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        projects = ProjectService(db)
        project = projects.create("Cedar scans")
        projects.pin(project, record)
        app = WebApp(agent, "synthetic-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        app.background.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1100})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                assert page.request.get(server.origin + "/api/ocr/pages").status == 403
                assert (
                    page.request.post(
                        server.origin + "/api/ocr/review",
                        data={"id": "x", "revision": 1, "action": "publish"},
                    ).status
                    == 403
                )
                open_workspace(page, "library")
                page.locator("#open-ocr").click()
                expect(page.locator("#ocr-status")).to_contain_text("Local OCR ready")
                page.locator("#ocr-query").fill("scan.pdf")
                page.get_by_role("button", name="Find files", exact=True).click()
                page.locator("#ocr-candidates").get_by_role(
                    "button", name="scan.pdf", exact=True
                ).click()
                page.locator("#ocr-last").fill("2")
                page.locator("#ocr-enqueue").click()
                expect(page.locator("#ocr-jobs")).to_contain_text("complete", timeout=30000)
                expect(page.locator("#ocr-pages .record-link")).to_have_count(2, timeout=10000)
                assert not retriever.search("7429", semantic=False)
                page.locator("#ocr-pages").get_by_role(
                    "button", name="scan.pdf · page 1", exact=True
                ).click()
                expect(page.locator("#ocr-text")).to_have_value(__import__("re").compile("7429"))
                assert page.locator("#ocr-preview").evaluate(
                    "(image)=>image.complete && image.naturalWidth>0"
                )
                page.locator("#ocr-text").fill(
                    "Cedar CORRECTED7429: Test backup recovery. <img src=x onerror=alert(1)>"
                )
                page.get_by_role("button", name="Save draft", exact=True).click()
                expect(page.locator("#ocr-notice")).to_have_text("Review saved.")
                out = Path(__file__).resolve().parents[1] / "dist"
                out.mkdir(exist_ok=True)
                page.locator("#ocr-editor").scroll_into_view_if_needed()
                page.screenshot(path=str(out / "jarvis-ocr.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                page.locator("#ocr-editor").evaluate("el=>el.scrollIntoView({block:'start'})")
                expect(page.locator("#ocr-show-text")).to_have_attribute("aria-pressed", "true")
                expect(page.locator("#ocr-text-pane")).to_be_visible()
                expect(page.locator("#ocr-image-pane")).to_be_hidden()
                page.screenshot(path=str(out / "jarvis-ocr-mobile.png"))
                page.locator("#ocr-show-image").click()
                expect(page.locator("#ocr-image-pane")).to_be_visible()
                expect(page.locator("#ocr-text-pane")).to_be_hidden()
                assert page.locator("#ocr-preview").evaluate(
                    "(image)=>image.complete && image.naturalWidth>0"
                )
                page.locator("#ocr-show-text").click()
                expect(page.locator("#ocr-text")).to_have_value(
                    "Cedar CORRECTED7429: Test backup recovery. <img src=x onerror=alert(1)>"
                )
                assert page.locator("#ocr-dialog").evaluate(
                    "(el)=>el.scrollWidth<=el.clientWidth+1"
                )
                page.get_by_role("button", name="Add page to knowledge", exact=True).click()
                expect(page.locator("#ocr-notice")).to_contain_text("Page added")
                results = retriever.search(
                    "CORRECTED7429", filters={"project_id": project}, semantic=False
                )
                assert len(results) == 1
                source = imports.store.record(results[0]["record_id"])
                assert "page 1" in source["origins"][0]["locator"]
                page.get_by_role("button", name="View searchable page", exact=True).click()
                expect(page.locator("#record-text")).to_contain_text("CORRECTED7429")
                expect(
                    page.get_by_role("button", name="View page image and extraction", exact=True)
                ).to_be_visible()
                assert page.locator("#record-text img").count() == 0
                page.locator("#record-close").click()
                page.get_by_role("button", name="Withdraw page to correct it", exact=True).click()
                expect(page.locator("#ocr-notice")).to_contain_text("withdrawn")
                assert not retriever.search("CORRECTED7429", semantic=False)
                page.locator("#ocr-text").fill("Cedar REVISED9517: Verified backup recovery.")
                page.get_by_role("button", name="Add page to knowledge", exact=True).click()
                expect(page.locator("#ocr-notice")).to_contain_text("Page added")
                assert retriever.search(
                    "REVISED9517", filters={"project_id": project}, semantic=False
                )
                assert "CORRECTED7429" in imports.store.record(source["id"])["content"]
                page.locator("#ocr-close").click()
                open_workspace(page, "activity")
                page.locator("#activity-tab-jobs").click()
                page.locator("#verify-library").click()
                expect(page.locator("#health-status")).to_contain_text(
                    "search index passed", timeout=20000
                )
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                open_workspace(page, "library")
                page.locator("#open-ocr").click()
                page.locator("#ocr-review-filter").select_option("indexed")
                expect(page.locator("#ocr-pages")).to_contain_text("page 1")
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "native_scanned_pdf_ocr": True,
                "preview_before_index": True,
                "correct_and_publish": True,
                "withdraw_and_republish": True,
                "database_verification": True,
                "project_scoped_search": True,
                "page_provenance": True,
                "auth_guard": True,
                "escaped_source_text": True,
                "persistence_after_reload": True,
                "desktop_and_mobile": True,
                "mobile_image_text_switch": True,
                "inline_library_and_activity_navigation": True,
                "javascript_errors": errors,
            }
            (out / "ocr-browser-verification.json").write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report))
        finally:
            app.background.stop()
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
