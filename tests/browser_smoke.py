"""Optional real Chromium UI test. Uses only a temporary database and fake model."""

import json
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
from test_release import FakeProvider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.routing import MODELS
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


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
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        workspace = root / "workspace"
        workspace.mkdir()
        settings = Settings(
            root,
            workspace,
            root / "test.sqlite3",
            "http://unused",
            MODELS[0],
            "test-embed",
            4,
            30,
            auto_route=False,
        )
        db = Database(settings.database)
        provider = FakeProvider()
        retriever = Retriever(db, provider, "test-embed")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(workspace, db, retriever)
        )
        app = WebApp(agent, "browser-test-token-12345678901234567890")
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin)
                expect(page.locator("#login")).to_be_visible()
                page.fill("#access-key", "invalid-browser-test-key")
                page.click("#login-form button")
                expect(page.locator("#login-error")).not_to_be_empty()
                expect(page.locator("#shell")).to_be_hidden()
                assert page.evaluate("sessionStorage.getItem('jarvis-token')") is None
                page.fill("#access-key", app.token)
                page.click("#login-form button")
                expect(page.locator("#shell")).to_be_visible()
                expect(page.locator("#connection")).to_have_text("Connected to Ollama")
                new_chat(page)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                Path("dist").mkdir(exist_ok=True)
                page.screenshot(path="dist/jarvis-desktop.png", full_page=True)
                page.fill("#prompt", "hello")
                page.click("#send")
                expect(page.locator("#messages")).to_contain_text("Hello, Robin.")
                expect(page.locator("#send")).to_be_enabled()
                assert page.locator("#messages img").count() == 0
                open_workspace(page, "memory")
                page.fill("#memory-key", "editor")
                page.fill("#memory-value", "VS Code")
                page.click("#memory-form button")
                expect(page.locator("#memories")).to_contain_text("VS Code")
                page.get_by_role("textbox", name="Correct editor", exact=True).fill("Vim")
                page.locator("#memories").get_by_role(
                    "button", name="Save correction", exact=True
                ).click()
                expect(page.locator("#memories")).to_contain_text("Vim")
                page.click('#memories button:has-text("Delete")')
                expect(page.locator("#memories")).to_contain_text("No durable memories")
                open_workspace(page, "chat")
                page.click("#rename")
                page.fill("#rename-title", "Browser verification")
                page.click('#rename-form button[type="submit"]')
                expect(page.locator("#title")).to_have_text("Browser verification")
                with page.expect_download() as download:
                    page.click("#export")
                assert download.value.suggested_filename.endswith(".json")
                page.fill("#prompt", "write a note")
                page.click("#send")
                expect(page.locator("#approval")).to_be_visible()
                assert not (workspace / "approved.txt").exists()
                page.click("#deny")
                expect(page.locator("#send")).to_be_enabled()
                assert not (workspace / "approved.txt").exists()
                page.fill("#prompt", "write a note")
                page.click("#send")
                expect(page.locator("#approval")).to_be_visible()
                pending = page.evaluate("({job:state.job, approval:state.approval})")
                running = app.jobs[pending["job"]]
                page.reload()
                expect(page.locator("#shell")).to_be_visible()
                new_chat(page)
                assert running.done.wait(5), "Reload left the pending write active"
                assert not (workspace / "approved.txt").exists()
                decision = {
                    "id": pending["approval"]["id"],
                    "digest": pending["approval"]["digest"],
                    "allow": True,
                }
                response = page.request.post(
                    server.origin + "/api/approve",
                    data=decision,
                    headers={"Authorization": "Bearer " + app.token},
                )
                assert response.status == 400, "Reloaded approval remained usable"
                page.click('#conversations button:has-text("Browser verification")')
                expect(page.locator("#notice")).to_contain_text("cancelled")
                page.fill("#prompt", "write a note")
                page.click("#send")
                expect(page.locator("#approval")).to_be_visible()
                page.click("#allow")
                expect(page.locator("#send")).to_be_enabled()
                assert (workspace / "approved.txt").read_text() == "exact content"
                open_workspace(page, "activity")
                page.locator("#activity-tab-audit").click()
                expect(page.locator("#audit")).to_contain_text("write_file")
                new_chat(page)
                page.fill("#prompt", "slow")
                page.click("#send")
                expect(page.locator("#messages .message.assistant")).to_contain_text(".")
                page.click("#stop")
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#notice")).to_contain_text("cancelled")
                new_chat(page)
                page.click('#conversations button:has-text("Browser verification")')
                expect(page.locator("#messages")).to_contain_text("Tool result received.")
                open_workspace(page, "library")
                open_section(page, "library", "imports")
                expect(page.locator("#inbox-path")).to_have_text(str(settings.inbox))
                export = [
                    {
                        "type": "user",
                        "url": "https://github.com/fixture",
                        "login": "fixture",
                        "name": "Robin",
                        "bio": "<img src=x onerror=alert(1)>",
                    }
                ]
                page.locator("#import-file").set_input_files(
                    {
                        "name": "github.json",
                        "mimeType": "application/json",
                        "buffer": json.dumps(export).encode(),
                    }
                )
                page.click("#upload-button")
                expect(page.locator("#import-summary")).to_contain_text("1 record", timeout=20000)
                open_workspace(page, "memory")
                page.locator("#memory-tab-accounts").click()
                expect(page.locator("#account-matching")).to_have_attribute("open", "")
                page.click('#import-authors button:has-text("This is me")')
                page.locator("#memory-tab-review").click()
                expect(page.locator("#import-proposals")).to_contain_text("accounts.github")
                assert db.list_memories() == []
                page.locator("#import-proposals .card").filter(has_text="accounts.github").locator(
                    'button:has-text("Save memory")'
                ).click()
                page.locator("#memory-tab-approved").click()
                expect(page.locator("#memories")).to_contain_text("fixture")
                page.locator("#memory-tab-review").click()
                page.locator("#import-proposals .card").filter(has_text="profile.name").locator(
                    'button:has-text("Reject")'
                ).click()
                expect(page.locator("#import-proposals")).to_contain_text("No memories")
                open_workspace(page, "library")
                open_section(page, "library", "search")
                expect(page.locator("#record-browser")).to_have_attribute("open", "")
                page.click("#import-records .record-link")
                expect(page.locator("#record-dialog")).to_be_visible()
                expect(page.locator("#record-text")).to_contain_text("<img src=x")
                assert page.locator("#record-text img").count() == 0
                page.fill("#proposal-key", "profile.website")
                page.fill("#proposal-value", "https://github.com/fixture")
                page.fill("#proposal-quote", "https://github.com/fixture")
                page.click("#proposal-form button")
                expect(page.locator("#proposal-result")).to_contain_text(
                    "Added to the review queue"
                )
                page.click("#record-close")
                open_section(page, "library", "imports")
                page.click('#imports summary:has-text("Import history")')
                with page.expect_download() as download:
                    page.click('#import-batches button:has-text("Download original")')
                assert download.value.suggested_filename == "github.json"
                page.screenshot(path="dist/jarvis-imports.png", full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.screenshot(path="dist/jarvis-mobile.png", full_page=True)
                page.click("#menu")
                expect(page.locator("#sidebar")).to_be_visible()
                page.set_viewport_size({"width": 1440, "height": 1000})
                (workspace / "approved.txt").unlink()
                open_workspace(page, "chat")
                page.fill("#prompt", "write a note")
                page.click("#send")
                expect(page.locator("#approval")).to_be_visible()
                pending = page.evaluate("({job:state.job, approval:state.approval})")
                running = app.jobs[pending["job"]]
                page.click("#lock")
                expect(page.locator("#login")).to_be_visible()
                expect(page.locator("#shell")).to_be_hidden()
                assert running.done.wait(5), "Lock left the pending write active"
                assert not (workspace / "approved.txt").exists()
                assert page.evaluate("sessionStorage.getItem('jarvis-token')") is None
                page.reload()
                expect(page.locator("#login")).to_be_visible()
                page.fill("#access-key", app.token)
                page.click("#login-form button")
                expect(page.locator("#shell")).to_be_visible()
                expect(page.locator("#approval")).to_be_hidden()
                assert not errors, errors
                browser.close()
                (Path("dist") / "core-browser-verification.json").write_text(
                    json.dumps(
                        {
                            "synthetic_data_only": True,
                            "fake_model": True,
                            "login_and_invalid_credentials": True,
                            "streaming_and_cancellation": True,
                            "memory_crud": True,
                            "rename_export_resume": True,
                            "approval_deny_allow": True,
                            "reload_revokes_pending_approval": True,
                            "lock_cancels_pending_write_and_clears_session": True,
                            "desktop_and_mobile": True,
                            "upload_and_import": True,
                            "identity_and_memory_review": True,
                            "record_evidence_and_original_download": True,
                            "source_escaping": True,
                            "javascript_errors": errors,
                        },
                        indent=2,
                    )
                    + "\n"
                )
                print(
                    "Browser smoke passed: login/invalid credentials, streaming, XSS text handling, memory CRUD, rename/export, deny/allow, cancellation, resume, reload approval revocation, lock cancellation/session removal, desktop/mobile layout, upload, automatic import, identity confirmation, review approval/rejection, record evidence and original download."
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            for job in app.jobs.values():
                job.cancel.set()
                job.done.wait(2)


if __name__ == "__main__":
    main()
