"""Exercise pending memory edits and separate approval in a temporary Chromium library."""

import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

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
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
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
        texts = {
            "jarvis": "I want JARVIS to know me through messages and photos. <img src=x onerror=alert(1)>",
            "continuity": "I want JARVIS to keep a shared memory across my platforms.",
            "withdrawal": "My research project uses reviewed local sources.",
        }
        path = root / "conversations.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "id": ident,
                        "title": ident,
                        "current_node": ident,
                        "mapping": {
                            ident: {
                                "parent": None,
                                "message": {
                                    "id": ident,
                                    "author": {"role": "user"},
                                    "content": {"parts": [text]},
                                },
                            }
                        },
                    }
                    for ident, text in texts.items()
                ]
            )
        )
        imports = ImportService(settings, db)
        imports.import_path(path)
        with db.connect() as c:
            records = {row["title"]: row["id"] for row in c.execute("SELECT * FROM import_records")}
        for ident in texts:
            imports.store.propose(
                "projects." + ident,
                "vague " + ident,
                records[ident],
                texts[ident],
                "model_discovery",
            )
        proposals = {row["key"]: row for row in imports.store.proposals()}
        errors = []
        app = WebApp(agent, "synthetic-proposal-token-" * 3)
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
                open_workspace(page, "memory")
                page.locator("#memory-tab-review").click()
                proposal = proposals["projects.jarvis"]
                card = page.locator(f'[data-proposal-id="{proposal["id"]}"]')
                expect(card).to_contain_text("Model suggestion")
                assert not page.locator("#import-proposals img").count()
                card.get_by_role("button", name="Edit suggestion", exact=True).click()
                expect(card.get_by_role("button", name="Save memory", exact=True)).to_be_disabled()
                expect(card.get_by_role("button", name="Reject", exact=True)).to_be_disabled()
                assert not card.locator("form").get_by_role("textbox", name="Source quote").count()
                wording = "JARVIS should know me through my messages and photos."
                card.get_by_role("textbox", name="Suggested wording", exact=True).fill(wording)
                page.locator("#proposal-count").click()
                page.wait_for_timeout(8500)
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(wording)
                open_workspace(page, "library")
                page.locator("#library-tab-imports").click()
                page.locator("#refresh-imports").click()
                open_workspace(page, "memory")
                page.locator("#memory-tab-review").click()
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(wording)
                open_workspace(page, "library")
                open_workspace(page, "memory")
                page.locator("#memory-tab-review").click()
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(wording)
                other = page.locator(
                    f'[data-proposal-id="{proposals["projects.continuity"]["id"]}"]'
                )
                expect(other.get_by_role("button", name="Edit suggestion")).to_be_disabled()
                expect(other.get_by_role("button", name="Save memory", exact=True)).to_be_disabled()
                card.get_by_role("button", name="View evidence", exact=True).click()
                expect(page.locator("#record-text")).to_contain_text(texts["jarvis"])
                page.locator("#proposal-key").fill("preferences.review")
                page.locator("#proposal-value").fill(
                    "Review supporting messages before saving memory."
                )
                page.locator("#proposal-quote").fill(texts["jarvis"])
                page.locator("#proposal-form").get_by_role(
                    "button", name="Add to review queue", exact=True
                ).click()
                expect(page.locator("#proposal-result")).to_contain_text(
                    "Added to the review queue"
                )
                page.locator("#record-close").click()
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(wording)
                page.locator("#proposal-status").select_option("approved")
                expect(page.locator("#proposal-status")).to_have_value("pending")
                expect(card.locator(".proposal-edit-result")).to_contain_text("Save or cancel")
                card.get_by_role("button", name="Save suggestion", exact=True).click()
                expect(card.locator(".proposal-editor")).to_have_count(0)
                expect(card).to_contain_text(wording)
                expect(card).to_contain_text("Edited model suggestion")
                assert not db.list_memories()
                saved = next(
                    row for row in imports.store.proposals() if row["id"] == proposal["id"]
                )
                assert saved["value"] == wording and saved["status"] == "pending"
                assert saved["quote"] == texts["jarvis"]
                assert saved["original_value"] == "vague jarvis"
                card.locator(".proposal-history summary").click()
                expect(card.locator(".proposal-history")).to_contain_text("vague jarvis")
                expect(card.locator(".proposal-history")).to_contain_text(texts["jarvis"])
                assert not card.locator("img").count()
                card.get_by_role("button", name="Save memory", exact=True).click()
                expect(card).to_have_count(0)
                assert db.list_memories()[0]["value"] == wording

                # A competing browser save must preserve this browser's unsaved draft.
                stale = proposals["projects.continuity"]
                card = page.locator(f'[data-proposal-id="{stale["id"]}"]')
                card.get_by_role("button", name="Edit suggestion", exact=True).click()
                local = "Keep a shared memory from my reviewed platform exports."
                remote = "Keep continuity between local sessions."
                card.get_by_role("textbox", name="Suggested wording").fill(local)
                imports.store.edit(stale["id"], stale["key"], remote, stale["review_token"])
                card.get_by_role("button", name="Save suggestion", exact=True).click()
                expect(card.locator(".proposal-edit-result")).to_contain_text("changed since")
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(local)
                expect(card.get_by_role("button", name="Save memory", exact=True)).to_be_disabled()
                card.get_by_role("button", name="Compare latest suggestion", exact=True).click()
                expect(card.locator(".proposal-comparison")).to_contain_text(remote)
                expect(
                    card.get_by_role("button", name="Save suggestion", exact=True)
                ).to_be_disabled()
                card.get_by_role("button", name="Keep my wording", exact=True).click()
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(local)
                card.get_by_role("button", name="Save suggestion", exact=True).click()
                expect(card.locator(".proposal-editor")).to_have_count(0)
                expect(card).to_contain_text(local)
                assert len(db.list_memories()) == 1
                assert imports.store.proposal_history(stale["id"])["total_revisions"] == 2

                # The original quote and revision history remain usable on a narrow viewport.
                page.set_viewport_size({"width": 390, "height": 844})
                card.get_by_role("button", name="Edit suggestion", exact=True).click()
                card.get_by_role("textbox", name="Memory key", exact=True).fill(
                    "projects.shared_memory"
                )
                card.get_by_role("button", name="Save suggestion", exact=True).click()
                expect(card).to_contain_text("projects.shared_memory")
                card.locator(".proposal-history summary").click()
                expect(card.locator(".proposal-history")).to_contain_text("projects.continuity")
                expect(card.locator(".proposal-history")).to_contain_text(remote)
                card.locator(".proposal-history").evaluate(
                    "(element) => element.scrollIntoView({block:'center'})"
                )
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(output / "jarvis-proposal-review-mobile.png"))
                card.locator(".proposal-history summary").click()

                withdrawn = proposals["projects.withdrawal"]
                card = page.locator(f'[data-proposal-id="{withdrawn["id"]}"]')
                card.get_by_role("button", name="Edit suggestion", exact=True).click()
                attempted = "Use only reviewed local research sources."
                card.get_by_role("textbox", name="Suggested wording").fill(attempted)
                with db.connect() as c:
                    c.execute(
                        "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                        (records["withdrawal"],),
                    )
                card.get_by_role("button", name="Save suggestion", exact=True).click()
                expect(card.locator(".proposal-edit-result")).to_contain_text("withdrawn")
                expect(card.get_by_role("textbox", name="Suggested wording")).to_have_value(
                    attempted
                )
                card.get_by_role("button", name="Cancel", exact=True).click()
                expect(card.locator(".proposal-editor")).to_have_count(0)
                card.get_by_role("button", name="Save memory", exact=True).click()
                expect(page.locator("#workspace-notice")).to_contain_text("withdrawn")
                assert len(db.list_memories()) == 1
                card.get_by_role("button", name="Reject", exact=True).click()
                expect(card).to_have_count(0)

                page.reload()
                page.locator("#shell").wait_for(state="visible")
                open_workspace(page, "memory")
                page.locator("#memory-tab-review").click()
                page.locator("#proposal-status").select_option("approved")
                card = page.locator(f'[data-proposal-id="{proposal["id"]}"]')
                expect(card).to_contain_text(wording)
                card.locator(".proposal-history summary").click()
                expect(card.locator(".proposal-history")).to_contain_text("vague jarvis")
                expect(
                    card.get_by_role("button", name="Edit suggestion", exact=True)
                ).to_have_count(0)
                assert len(db.list_memories()) == 1
                page.set_viewport_size({"width": 1440, "height": 1100})
                card.evaluate("(element) => element.scrollIntoView({block:'center'})")
                page.screenshot(path=str(output / "jarvis-proposal-review.png"))
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "draft_save_requires_separate_approval": True,
                "immutable_original_quote_and_wording": True,
                "edit_protected_after_blur_and_refresh": True,
                "stale_draft_preserved_and_compared": True,
                "withdrawn_source_edit_and_approval_blocked": True,
                "history_after_reload_and_approval": True,
                "desktop_mobile": True,
                "javascript_errors": errors,
            }
            (output / "proposal-review-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
