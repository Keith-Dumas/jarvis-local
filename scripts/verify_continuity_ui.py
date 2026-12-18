"""Real Chromium smoke check with synthetic data in an isolated temporary home."""

import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def models(self):
        return ["qwen3.5:4b"]

    def embed(self, model, texts):
        return [[1.0, 0.0] for _ in texts]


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
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        settings = Settings(
            home,
            home / "workspace",
            home / "db.sqlite3",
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
        source = home / "notes.txt"
        source.write_text(
            "Cedar project: decided to keep a local database. Next step: verify backup recovery. <img src=x onerror=alert(1)>"
        )
        ImportService(settings, db).import_path(source)
        db.upsert_memory("project", "Cedar", "fixture")
        app = WebApp(agent, "test-token-" * 4)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                open_workspace(page, "library")
                page.locator("#open-knowledge").click()
                page.locator("#knowledge-query").fill("Cedar")
                page.locator("#library-options > summary").click()
                page.locator("#knowledge-platform").fill("documents")
                page.locator("#continuity-search button[type=submit]").count()
                page.get_by_role("button", name="Search", exact=True).last.click()
                page.locator("#knowledge-results .card").first.wait_for()
                assert "local database" in page.locator("#knowledge-results").inner_text()
                assert page.locator("#knowledge-results img").count() == 0
                open_workspace(page, "activity")
                page.locator("#activity-tab-jobs").click()
                assert "documents" in page.locator("#processing-scope").inner_text()
                page.get_by_role("button", name="Index current search scope").click()
                page.locator("#background-jobs .card").wait_for()
                page.get_by_role("button", name="Pause automatic inbox imports").click()
                page.get_by_role("button", name="Resume automatic inbox imports").wait_for()
                open_workspace(page, "memory")
                page.locator("#memory-tab-approved").click()
                page.get_by_label("Correct project").fill("Cedar revised")
                page.get_by_role("button", name="Save correction").click()
                page.wait_for_function(
                    "() => document.querySelector('#memories').textContent.includes('Cedar revised')"
                )
                assert db.list_memories()[0]["value"] == "Cedar revised"
                out = Path(__file__).resolve().parents[1] / "dist"
                out.mkdir(exist_ok=True)
                page.locator("#memory-view").evaluate("(el) => el.scrollIntoView({block:'start'})")
                page.screenshot(path=str(out / "jarvis-knowledge.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(out / "jarvis-knowledge-mobile.png"))
                browser.close()
            assert not errors, errors
            print(
                json.dumps(
                    {
                        "browser": "Chromium",
                        "search": True,
                        "safe_text": True,
                        "index_job": True,
                        "inbox_pause": True,
                        "profile_correction": True,
                        "mobile": True,
                        "javascript_errors": errors,
                    }
                )
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
