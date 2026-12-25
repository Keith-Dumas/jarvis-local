"""Exercise project workflows in Chromium using a temporary, synthetic library."""

import json
import re
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def __init__(self):
        self.received = []

    def models(self):
        return ["qwen3.5:4b"]

    def embed(self, model, texts):
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.received.append(messages)
        label = re.search(r"[KP][0-9a-f]{16,64}", json.dumps(messages))
        yield {
            "message": {
                "content": "Cedar: test backup recovery"
                + (" [" + label[0] + "]" if label else "")
                + "."
            },
            "done": True,
        }


def open_workspace(page, view):
    button = page.locator(f'#workspace-nav [data-view="{view}"]')
    if not page.locator("#sidebar").is_visible():
        page.locator("#menu").click()
    if not button.is_visible():
        page.locator("#workspace-more").click()
    button.click()


def open_section(page, view, section):
    tab = page.locator(f'#{view}-tools [aria-controls="{view}-section-{section}"]')
    if not tab.is_visible():
        page.locator(f"#{view}-category").select_option(tab.get_attribute("data-category"))
        if tab.get_attribute("aria-selected") == "true":
            expect(tab).to_be_visible()
            return
    tab.click()


def new_chat(page):
    button = page.locator("#new-chat")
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
        service = ImportService(settings, db)
        for name, text in [
            ("cedar.md", "Cedar project: use SQLite. Next step: test backup recovery."),
            ("unrelated.md", "Cedar UNRELATED SENTINEL <img src=x onerror=alert(1)>"),
        ]:
            path = root / name
            path.write_text(text)
            service.import_path(path)
        with db.connect() as c:
            record = c.execute("SELECT id FROM import_records WHERE title='cedar.md'").fetchone()[0]
        app = WebApp(agent, "fixture-key-" * 4)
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
                assert page.request.get(server.origin + "/api/projects/list").status == 403
                open_workspace(page, "projects")
                page.locator("#project-new-name").fill("Cedar")
                page.locator("#project-new-description").fill("Local notes and reliable recovery")
                page.get_by_role("button", name="Create project", exact=True).click()
                expect(page.locator("#project-detail h2")).to_have_text("Cedar")
                page.locator("#project-tab-evidence").click()
                page.get_by_text("Add records from your library", exact=True).click()
                page.locator("#project-library-query").fill("Cedar")
                page.get_by_role("button", name="Find evidence", exact=True).click()
                result = page.locator("#project-library-results .card").filter(
                    has=page.get_by_text("cedar.md", exact=True)
                )
                result.get_by_role("button", name="Pin record", exact=True).click()
                expect(page.locator("#project-timeline article")).to_have_count(1)
                page.locator("#project-tab-items").click()
                page.locator("#project-item-note").fill("Run the backup recovery drill")
                page.locator("#project-item-source").select_option(record)
                page.locator("#project-item-quote").fill("test backup recovery")
                page.get_by_role("button", name="Add reviewed item", exact=True).click()
                expect(page.locator("#project-items details")).to_have_count(1)
                page.locator("#project-tab-evidence").click()
                page.locator("#project-timeline").get_by_role(
                    "button", name="Open record", exact=True
                ).click()
                page.get_by_role("button", name="Pin this record", exact=True).wait_for()
                assert (
                    page.locator("#record-project-actions")
                    .get_by_label("Destination project")
                    .input_value()
                )
                page.locator("#record-close").click()
                page.locator("#project-tab-settings").click()
                page.get_by_role("button", name="Archive project", exact=True).click()
                expect(
                    page.get_by_role("button", name="Chat with this project", exact=True)
                ).to_be_disabled()
                page.locator("#project-tab-settings").click()
                page.get_by_role("button", name="Restore project", exact=True).click()
                expect(
                    page.get_by_role("button", name="Chat with this project", exact=True)
                ).to_be_enabled()
                out = Path(__file__).resolve().parents[1] / "dist"
                out.mkdir(exist_ok=True)
                page.locator("#workspace-view").evaluate("(el)=>el.scrollTop=0")
                page.screenshot(path=str(out / "jarvis-projects.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.screenshot(path=str(out / "jarvis-projects-mobile.png"))
                project = ProjectService(db).list()[0]
                page.get_by_role("button", name="Search / index project", exact=True).click()
                expect(page.locator("#view-label")).to_have_text("Library")
                expect(page.locator("#knowledge-project")).to_have_value(project["id"])
                expect(page.locator("#knowledge-results")).to_contain_text("cedar.md")
                expect(page.locator("#knowledge-results")).not_to_contain_text("UNRELATED SENTINEL")
                open_workspace(page, "activity")
                page.locator("#activity-tab-jobs").click()
                expect(page.locator("#processing-scope")).to_contain_text("Project: Cedar")
                open_workspace(page, "projects")
                page.get_by_role("button", name="Chat with this project", exact=True).click()
                expect(page.locator("#prompt")).to_have_value(
                    "Show my project decisions and next steps"
                )
                page.locator("#prompt").fill(
                    "Explain the current Cedar project evidence and cite its sources."
                )
                page.get_by_role("button", name="Send message", exact=True).click()
                expect(page.locator("#messages .assistant")).to_have_count(1)
                expect(page.locator("#stop")).to_be_hidden(timeout=10000)
                assert provider.received and "UNRELATED SENTINEL" not in json.dumps(
                    provider.received
                )
                project = ProjectService(db).list()[0]
                chats = ProjectService(db).get(project["id"])["conversations"]
                assert len(chats) == 1
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                new_chat(page)
                page.locator("#menu").click()
                page.locator("#conversation-items button").first.click()
                expect(page.locator(".topbar .subtitle")).to_contain_text("Project: Cedar")
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "project_creation": True,
                "record_pinning": True,
                "evidence_note": True,
                "archive_restore": True,
                "source_view_actions": True,
                "project_search_and_index_scope_adapter": True,
                "scoped_chat": True,
                "scope_after_reload": True,
                "mobile": True,
                "javascript_errors": errors,
            }
            (out / "projects-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
