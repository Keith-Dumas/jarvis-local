import re
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_release import FakeProvider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def main():
    report = {
        "synthetic_data_only": True,
        "fake_model": True,
        "real_library_access": False,
        "checks": {},
        "javascript_errors": [],
    }
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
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
        db, provider = Database(settings.database), FakeProvider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        other = db.create_conversation("Separate scope")
        db.add_message(other, "user", "Find Cedar user history")
        db.add_message(other, "assistant", "Assistant-only-needle")
        for index in range(100):
            db.create_conversation(f"Synthetic chat {index:03}")
        app = WebApp(agent, "synthetic-chat-history-token-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = report["javascript_errors"]
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                page = context.new_page()
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                page.locator('#workspace-nav [data-view="chat"]').click()
                expect(page.locator("#conversation-items button")).to_have_count(40)
                search_urls = []
                page.on(
                    "request",
                    lambda req: search_urls.append(req.url) if "q=Cedar" in req.url else None,
                )
                cedar_count = [0]

                def hold_search(route):
                    cedar_count[0] += 1
                    if cedar_count[0] == 1:
                        route.abort()
                    else:
                        route.fallback()

                search_pattern = re.compile(r"/api/conversations\?limit=40&q=Cedar$")
                page.route(search_pattern, hold_search)
                page.locator("#conversation-query").fill("Cedar")
                page.locator("#conversation-query").press("Enter")
                page.wait_for_function(
                    "()=>document.getElementById('conversation-items').getAttribute('aria-busy')==='false'"
                )
                more = page.locator("#conversation-more")
                if more.is_visible():
                    more.click()
                    page.wait_for_function(
                        "()=>document.getElementById('conversation-items').getAttribute('aria-busy')==='false'"
                    )
                expect(
                    page.locator("#conversation-items button:has-text('Separate scope')")
                ).to_have_count(1)
                expect(
                    page.locator("#conversation-items button:has-text('Synthetic chat')")
                ).to_have_count(0)
                page.locator("#conversation-query").press("Enter")
                page.wait_for_function(
                    "()=>document.getElementById('conversation-items').getAttribute('aria-busy')==='false'"
                )
                expect(
                    page.locator("#conversation-items button:has-text('Separate scope')")
                ).to_have_count(1)
                expect(
                    page.locator("#conversation-items button:has-text('Synthetic chat')")
                ).to_have_count(0)

                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
    assert not errors, errors


if __name__ == "__main__":
    main()
