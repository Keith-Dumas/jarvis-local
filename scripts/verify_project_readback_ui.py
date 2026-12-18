"""Browser-check exact project readback against disposable data and no inference."""

import json
import re
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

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
        self.inference_calls = []

    def models(self):
        return ["jarvis-fast:latest", "jarvis-heavy:latest"]

    def embed(self, model, texts):
        self.inference_calls.append("embed")
        raise AssertionError("The readback fixture must never request embeddings")

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.inference_calls.append("chat_stream")
        raise AssertionError("Exact project readback must never call a model")


def open_workspace(page, view):
    button = page.locator(f'#workspace-nav [data-view="{view}"]')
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
            "jarvis-fast:latest",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        tools = ToolExecutor(settings.workspace, db, retriever)
        agent = JarvisAgent(settings, db, provider, retriever, tools)
        imports = ImportService(settings, db)
        path = root / "messages.json"
        path.write_text(
            json.dumps(
                {
                    "title": "Synthetic Cedar discussion",
                    "thread_path": "cedar-fixture",
                    "participants": [{"name": "Rowan"}, {"name": "River"}],
                    "messages": [
                        {
                            "sender_name": sender,
                            "timestamp_ms": 1700000000000 + index * 1000,
                            "content": content,
                        }
                        for index, (sender, content) in enumerate(
                            [
                                ("Rowan", "Cedar should use SQLite and test backup recovery."),
                                ("River", "I can review the next step."),
                                ("RowanOther", "This different sender stays separate."),
                            ]
                        )
                    ],
                }
            )
        )
        imports.import_path(path)
        with db.connect() as connection:
            records = {
                row["author"]: row["id"]
                for row in connection.execute("SELECT id,author FROM import_records")
            }
        projects = ProjectService(db)
        project = projects.create("Cedar", "Synthetic reviewed project")
        projects.pin(project, records["Rowan"])
        original = 'Use SQLite\n"quoted" <img src=x onerror=alert(1)>'
        decision = projects.item(project, "decision", original, records["Rowan"], "use SQLite")
        next_step = projects.item(project, "next_step", "Run a recovery drill")
        other = projects.create("Other")
        projects.item(other, "decision", "UNRELATED PROJECT SENTINEL")
        empty = projects.create("Empty")
        app = WebApp(agent, "synthetic-project-readback-key-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1080})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")

                # Saving confirmed owner names changes attribution only, without a model.
                open_workspace(page, "memory")
                page.locator("#memory-tab-accounts").click()
                expect(page.locator("#owner-aliases")).to_be_visible()
                page.locator("#owner-aliases").fill("Rowan\nRiver")
                page.get_by_role("button", name="Save my names", exact=True).click()
                expect(page.locator("#continuity-notice")).to_contain_text("Your names are saved")
                assert imports.store.record(records["Rowan"])["author_is_self"]
                assert imports.store.record(records["River"])["author_is_self"]
                assert not imports.store.record(records["RowanOther"])["author_is_self"]
                assert db.list_memories() == []
                assert not provider.inference_calls

                # The project action prepares the exact compound but does not send it.
                open_workspace(page, "projects")
                page.locator(f'[data-project-id="{project}"]').click()
                expect(page.locator("#project-detail h2")).to_have_text("Cedar")
                page.get_by_role("button", name="Chat with this project", exact=True).click()
                expect(page.locator("#prompt")).to_have_value(
                    "Show my project decisions and next steps"
                )
                assert db.conversations() == []
                page.locator("#model").select_option("jarvis-heavy:latest")
                # Any provider/model discovery, retrieval or tools during the exact answer fails.
                with (
                    patch.object(provider, "models", side_effect=AssertionError("Ollama offline")),
                    patch.object(retriever, "search", side_effect=AssertionError("No retrieval")),
                    patch.object(tools, "execute", side_effect=AssertionError("No tools")),
                ):
                    page.locator("#send").click()
                    expect(page.locator("#messages .assistant .message-body")).to_contain_text(
                        json.dumps(original)
                    )
                    expect(page.locator("#stop")).to_be_hidden()
                    expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#route")).to_contain_text("Reviewed project state")
                expect(page.locator("#messages .assistant .message-body")).to_contain_text(
                    "Run a recovery drill"
                )
                expect(page.locator("#messages .assistant .message-body")).not_to_contain_text(
                    "UNRELATED PROJECT SENTINEL"
                )
                expect(page.locator("#messages .answer-evidence-summary")).to_have_text(
                    "2 saved sources referenced."
                )
                assert not page.locator("#messages img").count()
                chat = db.conversations()[0]["id"]
                first = db.transcript(chat)["turns"][0]
                assert first["route"]["response_mode"] == "reviewed_project"
                assert first["route"]["model"] is None
                sources = {source["item_id"]: source for source in first["sources"]}
                assert set(sources) == {decision, next_step}
                assert sources[decision]["quote"] == "use SQLite"
                assert sources[decision]["item_revision"] == 1
                assert sources[decision]["context_kind"] == "project_item"
                assert re.fullmatch(r"P[0-9a-f]{32}", sources[decision]["source_id"])

                page.locator(".answer-evidence-button").click()
                dialog = page.locator("#answer-evidence-dialog")
                expect(dialog).to_contain_text("Reviewed project state")
                expect(dialog).to_contain_text("without calling a model")
                expect(dialog).to_contain_text("Reviewed project item snapshot")
                expect(dialog).to_contain_text("does not prove work was performed")
                expect(dialog).to_contain_text(original)
                assert not dialog.locator("img").count()
                page.screenshot(path=str(output / "jarvis-project-readback.png"))
                for width, height in ((390, 844), (768, 1024), (1440, 1080)):
                    page.set_viewport_size({"width": width, "height": height})
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(output / "jarvis-project-readback-mobile.png"))
                dialog.get_by_role("button", name="Close", exact=True).click()
                page.set_viewport_size({"width": 1440, "height": 1080})

                # Editing a reviewed note changes future reads, not saved evidence or exports.
                projects.item(
                    project, "decision", "Corrected user note", item_id=decision, revision=1
                )
                with db.connect() as connection:
                    connection.execute(
                        "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                        (records["Rowan"],),
                    )
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("id=>openConversation(id)", chat)
                expect(page.locator("#route")).to_contain_text("Reviewed project state")
                page.locator(".answer-evidence-button").first.click()
                expect(dialog).to_contain_text(original)
                expect(dialog).not_to_contain_text("Corrected user note")
                dialog.get_by_role("button", name="Close", exact=True).click()
                with page.expect_download() as download_info:
                    page.locator("#export").click()
                exported = root / "project-export.json"
                download_info.value.save_as(exported)
                saved = json.loads(exported.read_text())
                assert saved["turns"][0] == first
                assert saved["project"]["id"] == project
                page.locator("#prompt").fill("Show my project decisions and next steps")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    "Corrected user note"
                )
                expect(page.locator("#stop")).to_be_hidden()
                updated = db.transcript(chat)
                assert updated["turns"][0] == first
                latest = {source["item_id"]: source for source in updated["turns"][-1]["sources"]}
                assert latest[decision]["item_revision"] == 2
                assert latest[decision]["note_basis"] == "user_note"

                # Empty reviewed state must not imply model knowledge or remembered guesses.
                page.evaluate("project=>newConversation(project)", projects.get(empty))
                page.locator("#prompt").fill("Show my project decisions and next steps")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body")).to_contain_text(
                    "No current reviewed open decisions"
                )
                expect(page.locator("#stop")).to_be_hidden()
                page.locator(".answer-evidence-button").click()
                expect(dialog).to_contain_text("without calling a model")
                expect(dialog).not_to_contain_text("model knowledge")
                expect(dialog).not_to_contain_text("saved memories may")
                dialog.get_by_role("button", name="Close", exact=True).click()
                assert not provider.inference_calls
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "exact_compound_project_readback": True,
                "offline_heavy_no_inference_retrieval_or_tools": True,
                "project_source_ids_and_revision_snapshots": True,
                "source_and_user_note_basis_preserved": True,
                "scoped_project_without_unrelated_notes": True,
                "route_and_evidence_copy": True,
                "historical_snapshot_after_edit_and_withdrawal": True,
                "complete_export_preserves_original_turn": True,
                "owner_names_update_exact_sender_attribution_without_facts_or_models": True,
                "empty_project_no_model_knowledge_claim": True,
                "untrusted_html_and_multiline_notes_render_as_text": True,
                "desktop_tablet_mobile": True,
                "javascript_errors": errors,
            }
            (output / "project-readback-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
