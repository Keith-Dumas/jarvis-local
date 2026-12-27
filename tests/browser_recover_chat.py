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
        app = WebApp(agent, "synthetic-chat-history-token-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = report["javascript_errors"]
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 1580})
                page = context.new_page()
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                page.locator('#workspace-nav [data-view="chat"]').click()
                page.evaluate("id=>openConversation(id)", other)
                auto = page.locator("#chat-auto-web")
                if auto.get_attribute("aria-pressed") == "true":
                    auto.click()
                expect(auto).to_have_attribute("aria-pressed", "false")
                delta_pattern = re.compile(rf"/api/conversations/{other}\?limit=80&after=2$")
                aborted = {"count": 0}

                def abort_first_delta(route, request):
                    aborted["count"] += 1
                    route.abort()

                page.route(delta_pattern, abort_first_delta, times=1)
                page.locator("#prompt").fill("Amber first lantern")
                page.locator("#send").click()
                page.wait_for_function("()=>!state.busy")
                page.locator("#prompt").fill("Amber first lantern")
                page.locator("#send").click()
                page.wait_for_function("()=>!state.busy")
                expect(page.locator(".message.user .message-body")).to_have_text(
                    [
                        "Find Cedar user history",
                        "Amber first lantern",
                        "Amber first lantern",
                    ]
                )
                assert aborted["count"] == 1
                page.locator("#new-chat").click()
                page.evaluate("id=>openConversation(id)", other)
                expect(page.locator(".message.user .message-body")).to_have_text(
                    [
                        "Find Cedar user history",
                        "Amber first lantern",
                        "Amber first lantern",
                    ]
                )
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
    assert not errors, errors


if __name__ == "__main__":
    main()
