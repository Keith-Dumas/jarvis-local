"""Discovery, review and recovery warnings in Chromium using a temporary library."""

import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from jarvis import qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def models(self):
        return ["jarvis-fast:latest", "qwen3.5:4b"]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        evidence = json.loads(messages[-1]["content"])
        row = evidence[0]
        proposal = {
            "record_id": row["record_id"],
            "key": "preferences.editor",
            "value": "Neovim",
            "quote": row["text"],
        }
        yield {"message": {"content": json.dumps({"proposals": [proposal]})}, "done": True}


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
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        path = root / "conversations.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "id": "one",
                        "title": "Editor",
                        "current_node": "one",
                        "mapping": {
                            "one": {
                                "parent": None,
                                "message": {
                                    "id": "one",
                                    "author": {"role": "user"},
                                    "content": {
                                        "parts": [
                                            "I prefer Neovim for editing code. <img src=x onerror=alert(1)>"
                                        ]
                                    },
                                },
                            }
                        },
                    }
                ]
            )
        )
        imports = ImportService(settings, db)
        imports.import_path(path)
        with db.connect() as c:
            c.execute(
                "INSERT INTO imports VALUES ('interrupted','recovery.txt','unused',0,'interrupted','{}','then','then')"
            )
        errors = []
        with patch(
            "jarvis.health.shutil.disk_usage",
            return_value=SimpleNamespace(free=1024**3, total=10 * 1024**3),
        ):
            app = WebApp(agent, "synthetic-token-" * 3)
            server = LocalServer(("127.0.0.1", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1100})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(server.origin + "/#token=" + app.token)
                    page.locator("#shell").wait_for(state="visible")
                    page.locator("#open-home").click()
                    expect(page.locator("#home-content")).to_contain_text("less than 5 GiB")
                    expect(page.locator("#home-content")).to_contain_text("interrupted imports")
                    page.locator("#home-dialog").get_by_role(
                        "button", name="Open chat", exact=True
                    ).click()
                    open_workspace(page, "library")
                    page.locator("#open-knowledge").click()
                    page.locator("#library-options > summary").click()
                    page.locator("#knowledge-platform").fill("chatgpt")
                    open_workspace(page, "activity")
                    page.locator("#activity-tab-jobs").click()
                    page.locator("#discovery-limit").fill("501")
                    page.locator("#discover-memory").click()
                    expect(page.locator("#continuity-notice")).to_contain_text(
                        "limit must be between"
                    )
                    page.locator("#discovery-limit").fill("1")
                    page.locator("#discover-memory").click()
                    page.wait_for_function(
                        "() => document.querySelector('#background-jobs').textContent.includes('Memory discovery · complete')",
                        timeout=15000,
                    )
                    assert not db.list_memories()
                    expect(page.locator("#background-jobs")).to_contain_text(
                        "1 suggestions created"
                    )
                    expect(page.locator("#health-status")).to_contain_text("less than 5 GiB")
                    output = Path(__file__).resolve().parents[1] / "dist"
                    page.locator("#discover-memory").evaluate(
                        "(element) => element.scrollIntoView({block:'center'})"
                    )
                    page.screenshot(path=str(output / "jarvis-memory-discovery.png"))
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.locator("#discover-memory").evaluate(
                        "(element) => element.scrollIntoView({block:'center'})"
                    )
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.screenshot(path=str(output / "jarvis-memory-discovery-mobile.png"))
                    open_workspace(page, "memory")
                    with patch.object(
                        qwen4, "installed_models", return_value=[qwen4.ABLITERATED_MODEL]
                    ):
                        page.locator("#memory-tab-review").click()
                        check = page.locator("#inbox-memory")
                        expect(check.locator("summary")).to_contain_text("Off")
                        check.locator("summary").click()
                        menu = check.locator("select")
                        menu.select_option(qwen4.ABLITERATED_MODEL)
                        check.locator("#inbox-memory-save").click()
                        expect(check.locator("summary")).to_contain_text("On")
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                        menu.select_option("")
                        check.locator("#inbox-memory-save").click()
                        expect(check.locator("summary")).to_contain_text("Off")
                        check.locator("summary").click()
                    expect(page.locator("#import-proposals")).to_contain_text("Model suggestion")
                    assert not page.locator("#import-proposals img").count()
                    page.locator("#import-proposals").get_by_role(
                        "button", name="Save memory", exact=True
                    ).click()
                    page.wait_for_function(
                        "() => document.querySelector('#import-proposals').textContent.includes('No memories')"
                    )
                    assert db.list_memories()[0]["value"] == "Neovim"
                    page.reload()
                    page.locator("#shell").wait_for(state="visible")
                    assert db.list_memories()[0]["value"] == "Neovim"
                    browser.close()
                assert not errors, errors
                report = {
                    "synthetic_data_only": True,
                    "bounded_job": True,
                    "suggestions_require_review": True,
                    "review_persists": True,
                    "safe_quotes": True,
                    "storage_and_recovery_warnings": True,
                    "desktop_mobile": True,
                    "javascript_errors": errors,
                }
                (output / "memory-discovery-browser-verification.json").write_text(
                    json.dumps(report, indent=2) + "\n"
                )
                print(json.dumps(report))
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    main()
