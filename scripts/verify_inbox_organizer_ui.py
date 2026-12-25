"""Exercise the real inbox organizer and message ratings with a disposable local library."""

import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider, new_chat, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        settings = Settings(
            root,
            root / "workspace",
            root / "db",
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
        app = WebApp(agent, "fixture-organizer-" * 3)
        folder = settings.inbox / "Incoming"
        folder.mkdir()
        sample = folder / "cedar.md"
        sample.write_text("A seed record for the organizer test.")
        original = sample.read_bytes()
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 1000})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                page.get_by_role("button", name="Organize inbox files").click()
                expect(page.get_by_role("tab", name="Inbox organizer")).to_have_attribute(
                    "aria-selected", "true"
                )
                org = page.get_by_role("tabpanel", name="Inbox organizer").locator(
                    ".inbox-organizer"
                )
                expect(org.locator('[data-field="inbox"]')).to_have_text(str(settings.inbox))
                expect(org.locator('[data-field="watch"]')).to_have_text("Manual ingestion")
                org.get_by_role("button", name="Open Incoming").click()
                org.get_by_role("button", name="Preview cedar.md").click()
                expect(org.locator(".organizer-facts")).to_contain_text("SHA-256")
                assert sample.read_bytes() == original and not (settings.inbox / "Sorted").exists()
                destination = org.locator("dt", has_text="Move to").locator("+ dd").inner_text()
                org.get_by_role("button", name="Move file").click()
                expect(org.locator('[data-field="notice"]')).to_contain_text("Moved to")
                assert (
                    settings.inbox / destination
                ).read_bytes() == original and not sample.exists()
                org.get_by_text("Move history & undo", exact=True).click()
                org.get_by_role("button", name="Undo move").click()
                expect(org.locator('[data-field="notice"]')).to_contain_text("Restored")
                assert sample.read_bytes() == original
                org.get_by_role("button", name="Preview cedar.md").click()
                org.get_by_role("button", name="Ingest file").click()
                expect(org.locator('[data-field="manifest"]')).to_contain_text(
                    "cedar.md", timeout=15000
                )
                org.get_by_role("button", name="Preview cedar.md").click()
                expect(org.get_by_role("button", name="Ingest file")).to_be_disabled()
                copy = folder / "cedar-copy.md"
                copy.write_bytes(original)
                org.get_by_role("button", name="Refresh inbox").click()
                org.get_by_role("button", name="Preview cedar-copy.md").click()
                org.get_by_role("button", name="Index file location").click()
                expect(org.locator('[data-field="manifest"]')).to_contain_text(
                    "cedar-copy.md", timeout=15000
                )
                org.locator("#organizer-query").fill("nonexistent")
                org.get_by_role("button", name="Search manifest").click()
                expect(org.locator('[data-field="manifest"]')).to_have_text("No matching files.")
                org.get_by_role("button", name="Preview inbox sorting").click()
                expect(org.locator('[data-field="batch-progress"]')).to_contain_text(
                    "Ready for review", timeout=10000
                )
                assert sample.read_bytes() == original
                org.get_by_role("checkbox", name="Include Incoming/cedar-copy.md").uncheck()
                org.get_by_role("button", name="Apply selected moves (1)").click()
                expect(org.locator('[data-field="batch-progress"]')).to_contain_text(
                    "Apply finished", timeout=10000
                )
                assert (settings.inbox / destination).read_bytes() == original
                assert copy.read_bytes() == original and not sample.exists()
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.get_by_role("button", name="Organize inbox files").click()
                org.get_by_role("button", name="Undo batch moves").click()
                expect(org.locator('[data-field="batch-progress"]')).to_contain_text(
                    "Undo finished", timeout=10000
                )
                assert sample.read_bytes() == original and copy.read_bytes() == original
                org.get_by_text("Background processing", exact=True).click()
                org.get_by_label("Files per check").fill("5")
                auto_sort = org.get_by_label("Automatic moves")
                expect(auto_sort).to_have_value("off")
                auto_sort.select_option("new")
                org.get_by_role("button", name="Save limits").click()
                expect(org.locator('[data-field="notice"]')).to_have_text(
                    "Background limits saved."
                )
                headers = {"Authorization": "Bearer " + app.token}
                state_url = server.origin + "/api/organizer/state"
                assert page.request.get(state_url).status == 403
                assert (
                    page.request.get(state_url, headers=headers).json()["limits"]["files_per_poll"]
                    == 5
                )
                assert (
                    page.request.get(state_url, headers=headers).json()["limits"]["auto_sort"]
                    is True
                )
                assert (
                    page.request.get(state_url, headers=headers).json()["limits"]["auto_sort_scope"]
                    == "new"
                )
                for width in (390, 320):
                    page.set_viewport_size({"width": width, "height": 850})
                    assert org.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                page.set_viewport_size({"width": 1280, "height": 1000})
                new_chat(page)
                page.locator("#prompt").fill("Answer this synthetic question.")
                page.locator("#send").click()
                group = page.get_by_role("group", name="Rate this reply")
                good = group.get_by_role("button", name="Good reply")
                bad = group.get_by_role("button", name="Needs work")
                good.click()
                expect(good).to_have_attribute("aria-pressed", "true")
                bad.click()
                expect(bad).to_have_attribute("aria-pressed", "true")
                expect(good).to_have_attribute("aria-pressed", "false")
                convo = db.conversations()[0]["id"]
                page.reload()
                open_workspace(page, "chat")
                page.locator(f'[data-conversation="{convo}"]').click()
                expect(bad).to_have_attribute("aria-pressed", "true")
                bad.click()
                expect(group.get_by_role("status")).to_have_text("Rating cleared")
                transcript = db.transcript(convo)
                assert "rating" not in transcript["messages"][-1]["metadata"]
                user = next(m["id"] for m in transcript["messages"] if m["role"] == "user")
                response = page.request.post(
                    server.origin + "/api/learning/feedback",
                    headers=headers,
                    data={"message_id": user, "rating": "good"},
                )
                assert response.status == 400
                assert not errors, errors
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    print(
        "Verified single and bulk organizer preview, move, undo, ingestion, search, limits, auth, mobile layout and ratings."
    )


if __name__ == "__main__":
    main()
