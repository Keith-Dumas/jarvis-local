"""Exercise the persistent Projects workspace using disposable synthetic data."""

import json
import re
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database, utc_now
from jarvis.import_service import ImportService
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def __init__(self):
        self.calls = []

    def models(self):
        return ["qwen3.5:4b"]

    def embed(self, model, texts):
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.calls.append(messages)
        yield {"message": {"content": "Synthetic response."}, "done": True}


def workspace(page, name):
    button = page.locator(f'#workspace-nav [data-view="{name}"]')
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def section(page, name):
    page.locator("#project-tab-" + name).click()
    expect(page.locator("#project-section-" + name)).to_be_visible()


def select_project(page, project_id):
    page.locator(f'.project-choice[data-project-id="{project_id}"]').click()


def fixture(root):
    settings = Settings(
        root,
        root / "workspace",
        root / "fixture.sqlite3",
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
    imports, projects = ImportService(settings, db), ProjectService(db)
    for name, text in [
        ("cedar.md", "Cedar recovery evidence. Literal <img src=x onerror=alert(1)> quote."),
        ("old.md", "Withdrawn Cedar evidence."),
        ("other.md", "Other project only sentinel."),
    ]:
        path = root / name
        path.write_text(text)
        imports.import_path(path)
    with db.connect() as c:
        records = dict(c.execute("SELECT title,id FROM import_records"))
    cedar = projects.create("Cedar <img src=x onerror=alert(1)>", "Synthetic project")
    other = projects.create("Other project", "Separate evidence")
    projects.pin(cedar, records["cedar.md"])
    projects.pin(cedar, records["old.md"])
    projects.pin(other, records["other.md"])
    item = projects.item(cedar, "decision", "Keep the literal <svg onload=alert(2)> note")
    projects.item(cedar, "next_step", "Review changed source", records["old.md"], "Cedar evidence")
    for index in range(85):
        conversation = projects.new_conversation(cedar, f"Cedar chat {index:03}")
        db.add_message(conversation, "user", "user-search-needle" if index == 0 else "Hello")
        db.add_message(conversation, "assistant", "assistant-only-needle")
    projects.new_conversation(other, "Other private chat")
    now = utc_now()
    source_versions = {
        source["record_id"]: source
        for source in retriever.search("Cedar", 10, {"project_id": cedar}, semantic=False)
    }
    with db.connect() as c:
        for note_id, status, record in [
            ("current-draft", "draft", records["cedar.md"]),
            ("current-saved", "saved", records["cedar.md"]),
            ("archived-note", "archived", records["cedar.md"]),
            ("withdrawn-note", "saved", records["old.md"]),
        ]:
            source = {
                "source_id": "K" + note_id,
                "record_id": record,
                "title": "Literal <img src=x>",
                "text": "Quoted <script>alert(1)</script>",
                "path": source_versions[record]["path"],
                "sha256": source_versions[record]["sha256"],
            }
            c.execute(
                "INSERT INTO summaries VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    note_id,
                    note_id,
                    "Note <img src=x onerror=alert(3)> [K" + note_id + "]",
                    json.dumps({"query": "", "filters": {"project_id": cedar}}),
                    json.dumps([source]),
                    json.dumps({"excerpts": 1}),
                    "synthetic-model",
                    status,
                    now,
                    now,
                ),
            )
        c.execute(
            "UPDATE import_records SET metadata=json_set(metadata,'$.withdrawn',1) WHERE id=?",
            (records["old.md"],),
        )
    return db, provider, agent, projects, cedar, other, item


def main():
    out = Path(__file__).resolve().parents[1] / "dist"
    out.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "fake_model": True,
        "checks": {},
        "javascript_errors": [],
    }
    checks = report["checks"]
    with tempfile.TemporaryDirectory() as directory:
        db, provider, agent, projects, cedar, other, item = fixture(Path(directory))
        app = WebApp(agent, "synthetic-project-workspace-token-" * 2)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                workspace(page, "projects")
                select_project(page, cedar)
                expect(page.locator("#project-detail h2")).to_contain_text("Cedar <img")
                expect(page.locator("#project-section-overview")).to_contain_text(
                    "withdrawn evidence"
                )
                expect(page.locator("#project-section-overview")).not_to_contain_text(
                    "withdrawn-note ["
                )
                assert (
                    page.locator(
                        "#projects-dialog img, #projects-dialog svg, #projects-dialog script"
                    ).count()
                    == 0
                )
                checks["reviewed_overview_excludes_changed_sources_and_renders_literal_text"] = True

                section(page, "settings")
                page.locator("#project-edit-description").fill("Unsaved settings draft")
                section(page, "items")
                page.locator("#project-item-note").fill("Independent unsaved next step")
                workspace(page, "home")
                workspace(page, "projects")
                expect(page.locator("#project-item-note")).to_have_value(
                    "Independent unsaved next step"
                )
                page.get_by_role("button", name="Refresh", exact=True).click()
                expect(page.locator("#projects-notice")).to_contain_text("Save or cancel")
                select_project(page, other)
                expect(page.locator("#project-detail h2")).to_contain_text("Cedar")
                section(page, "settings")
                expect(page.locator("#project-edit-description")).to_have_value(
                    "Unsaved settings draft"
                )
                page.get_by_role("button", name="Save settings", exact=True).click()
                expect(page.locator("#projects-notice")).to_contain_text("other unsaved")
                section(page, "items")
                expect(page.locator("#project-item-note")).to_have_value(
                    "Independent unsaved next step"
                )
                page.get_by_role("button", name="Cancel new item", exact=True).click()
                expect(page.locator("#project-item-note")).to_have_value("")
                section(page, "settings")
                page.locator("#project-edit-description").fill("Cancel this revision")
                page.get_by_role("button", name="Cancel settings", exact=True).click()
                expect(page.locator("#project-edit-description")).to_have_value(
                    "Unsaved settings draft"
                )
                checks["drafts_survive_sections_views_refresh_switch_and_saving_other_form"] = True
                checks["cancel_restores_original_form_values"] = True

                section(page, "items")
                editor = page.locator(f'[data-item-id="{item}"]')
                editor.locator("summary").click()
                editor.locator("textarea").fill("Edited literal decision")
                section(page, "settings")
                page.locator("#project-edit-description").fill("Second retained settings draft")
                section(page, "items")
                editor.get_by_role("button", name="Save item", exact=True).click()
                expect(page.locator("#projects-notice")).to_contain_text("other unsaved")
                section(page, "settings")
                expect(page.locator("#project-edit-description")).to_have_value(
                    "Second retained settings draft"
                )
                page.get_by_role("button", name="Cancel settings", exact=True).click()
                section(page, "items")
                page.locator("#project-item-filter").fill("changed source")
                expect(page.locator("#project-item-count")).to_contain_text("1 of 2")
                page.locator("#project-item-filter").fill("")
                checks["saving_item_preserves_dirty_settings_and_board_filters_work"] = True

                section(page, "notes")
                expect(page.locator("#project-notes > article")).to_have_count(4)
                withdrawn = page.locator('[data-note-id="withdrawn-note"]')
                expect(withdrawn).to_contain_text("excluded from recall")
                withdrawn.get_by_role("button", name="Archive note", exact=True).click()
                expect(
                    withdrawn.get_by_role("button", name="Save for future chats", exact=True)
                ).to_be_disabled()
                archived = page.locator('[data-note-id="archived-note"]')
                archived.get_by_role("button", name="Save for future chats", exact=True).click()
                expect(archived.locator("h3").first).to_contain_text("saved")
                page.locator('[data-note-id="current-draft"]').get_by_text(
                    "Review source excerpts", exact=True
                ).click()
                expect(page.locator('[data-note-id="current-draft"]')).to_contain_text(
                    "Quoted <script>"
                )
                assert page.locator("#project-notes img, #project-notes script").count() == 0
                checks["all_note_statuses_current_source_review_and_archive_restore"] = True

                section(page, "chats")
                expect(page.locator("#project-chats .project-chat-choice")).to_have_count(40)
                page.locator("#project-chat-more").click()
                expect(page.locator("#project-chats .project-chat-choice")).to_have_count(80)
                ids = page.locator("#project-chats .project-chat-choice").evaluate_all(
                    "items=>items.map(item=>item.dataset.conversationId)"
                )
                assert len(ids) == len(set(ids))
                page.locator("#project-chat-more").click()
                expect(page.locator("#project-chats .project-chat-choice")).to_have_count(85)
                expect(page.locator("#project-chat-more")).to_be_hidden()
                page.locator("#project-chat-query").fill("user-search-needle")
                page.locator("#project-chat-query").press("Enter")
                expect(page.locator("#project-chats .project-chat-choice")).to_have_count(1)
                expect(page.locator("#project-chats")).to_contain_text("Cedar chat 000")
                page.locator("#project-chat-query").fill("assistant-only-needle")
                page.locator("#project-chat-query").press("Enter")
                expect(page.locator("#project-chats")).to_contain_text("No project chats match")
                page.locator("#project-chat-query").fill("Other private chat")
                page.locator("#project-chat-query").press("Enter")
                expect(page.locator("#project-chats")).to_contain_text("No project chats match")
                checks["85_chat_cursor_pages_unique_and_literal_user_search_is_project_scoped"] = (
                    True
                )

                # An older chat search, including an error, cannot replace a newer search.
                held = []
                pattern = re.compile(r"/api/projects/chats\?.*q=Delayed&")
                page.route(pattern, lambda route: held.append(route))
                for status in [200, 500]:
                    page.locator("#project-chat-query").fill("Delayed")
                    page.locator("#project-chat-query").press("Enter")
                    page.wait_for_function("()=>projectChats.query==='Delayed'")
                    page.locator("#project-chat-query").fill("user-search-needle")
                    page.locator("#project-chat-query").press("Enter")
                    expect(page.locator("#project-chats .project-chat-choice")).to_have_count(1)
                    assert held
                    held.pop().fulfill(
                        status=status,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "items": [{"id": 999, "title": "STALE CHAT"}],
                                "has_more": False,
                                "next_before": None,
                            }
                            if status == 200
                            else {"error": "STALE ERROR"}
                        ),
                    )
                    expect(page.locator("#project-chats")).not_to_contain_text("STALE")
                    expect(page.locator("#projects-notice")).not_to_contain_text("STALE")
                page.unroute(pattern)
                checks["stale_chat_search_success_and_failure_are_discarded"] = True

                section(page, "evidence")
                page.get_by_text("Add records from your library", exact=True).click()
                held = []

                def hold_evidence(route):
                    if route.request.post_data_json.get("query") == "Delayed":
                        held.append(route)
                    else:
                        route.continue_()

                page.route("**/api/continuity/search", hold_evidence)
                for status in [200, 500]:
                    page.locator("#project-library-query").fill("Delayed")
                    page.locator("#project-library-query").press("Enter")
                    page.wait_for_timeout(100)
                    assert held
                    page.locator("#project-library-query").fill("Cedar")
                    page.locator("#project-library-query").press("Enter")
                    expect(page.locator("#project-library-results")).to_contain_text("cedar.md")
                    held.pop().fulfill(
                        status=status,
                        content_type="application/json",
                        body='[{"record_id":"stale","title":"STALE EVIDENCE","text":"stale"}]'
                        if status == 200
                        else '{"error":"STALE EVIDENCE ERROR"}',
                    )
                    expect(page.locator("#project-library-results")).not_to_contain_text("STALE")
                    expect(page.locator("#projects-notice")).not_to_contain_text("STALE")
                page.unroute("**/api/continuity/search", hold_evidence)
                checks["stale_evidence_search_success_and_failure_are_discarded"] = True

                for status in [200, 500]:
                    held = []
                    pattern = re.compile(r"/api/projects/get\?id=" + other)
                    page.route(pattern, lambda route: held.append(route))
                    select_project(page, other)
                    expect(page.locator("#project-detail")).to_contain_text("Loading project")
                    select_project(page, cedar)
                    expect(page.locator("#project-detail h2")).to_contain_text("Cedar")
                    assert held
                    held.pop().fulfill(
                        status=status,
                        content_type="application/json",
                        body='{"name":"STALE PROJECT"}'
                        if status == 200
                        else '{"error":"STALE GET ERROR"}',
                    )
                    expect(page.locator("#project-detail h2")).to_contain_text("Cedar")
                    expect(page.locator("#projects-notice")).not_to_contain_text("STALE")
                    expect(page.locator('.project-choice[aria-current="true"]')).to_have_attribute(
                        "data-project-id", cedar
                    )
                    page.unroute(pattern)
                checks[
                    "stale_project_switch_success_failure_and_picker_selection_are_discarded"
                ] = True

                pattern = re.compile(r"/api/projects/get\?id=" + other)
                page.route(
                    pattern,
                    lambda route: route.fulfill(
                        status=500,
                        content_type="application/json",
                        body='{"error":"Synthetic current project load failure"}',
                    ),
                )
                select_project(page, other)
                expect(page.locator("#projects-notice")).to_contain_text("Synthetic current")
                expect(page.get_by_role("button", name="Retry project", exact=True)).to_be_visible()
                page.unroute(pattern)
                page.get_by_role("button", name="Retry project", exact=True).click()
                expect(page.locator("#project-detail h2")).to_have_text("Other project")
                select_project(page, cedar)
                expect(page.locator("#project-detail h2")).to_contain_text("Cedar")
                checks["current_project_load_failure_explains_error_and_retry_recovers"] = True

                # Keep a pending request from the old project and resolve it after a switch.
                for endpoint, status in [
                    ("notes", 200),
                    ("notes", 500),
                    ("timeline", 200),
                    ("timeline", 500),
                ]:
                    held = []
                    pattern = re.compile(r"/api/projects/" + endpoint + r"\?id=" + cedar)
                    page.route(pattern, lambda route: held.append(route))
                    if endpoint == "notes":
                        section(page, "notes")
                        page.get_by_role("button", name="Refresh notes", exact=True).click()
                    else:
                        section(page, "evidence")
                        page.evaluate("void refreshProjectTimeline()")
                    page.wait_for_timeout(100)
                    assert held
                    select_project(page, other)
                    expect(page.locator("#project-detail h2")).to_have_text("Other project")
                    while held:
                        held.pop().fulfill(
                            status=status,
                            content_type="application/json",
                            body='{"items":[{"title":"STALE PROJECT NOTE"}],"records":[{"title":"STALE PROJECT RECORD"}]}'
                            if status == 200
                            else '{"error":"STALE PROJECT ERROR"}',
                        )
                    expect(page.locator("#projects-notice")).not_to_contain_text("STALE PROJECT")
                    page.unroute(pattern)
                    select_project(page, cedar)
                    expect(page.locator("#project-detail h2")).to_contain_text("Cedar")
                checks["old_project_notes_and_timeline_success_and_failure_are_discarded"] = True

                section(page, "settings")
                page.get_by_role("button", name="Archive project", exact=True).click()
                expect(
                    page.get_by_role("button", name="Chat with this project", exact=True)
                ).to_be_disabled()
                section(page, "notes")
                expect(page.locator("#project-notes > article")).to_have_count(4)
                expect(
                    page.locator("#project-notes button").filter(has_text="Save for future chats")
                ).to_have_count(0)
                section(page, "settings")
                page.get_by_role("button", name="Restore project", exact=True).click()
                expect(
                    page.get_by_role("button", name="Chat with this project", exact=True)
                ).to_be_enabled()
                checks["archived_project_remains_inspectable_and_restores"] = True

                page.locator("#project-tab-overview").focus()
                page.keyboard.press("End")
                expect(page.locator("#project-tab-settings")).to_be_focused()
                page.keyboard.press("Home")
                expect(page.locator("#project-tab-overview")).to_be_focused()
                page.keyboard.press("ArrowRight")
                expect(page.locator("#project-tab-evidence")).to_be_focused()
                checks["tabs_support_roving_focus_arrows_home_end"] = True

                for width in [1440, 1180, 768, 390, 320]:
                    page.set_viewport_size({"width": width, "height": 900})
                    for name in ["overview", "evidence", "items", "notes", "chats", "settings"]:
                        section(page, name)
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                            width,
                            name,
                        )
                checks["30_section_reflow_states_without_document_overflow"] = True
                expect(page.locator("#project-creator")).not_to_have_attribute("open", "")
                page.locator("#project-creator > summary").click()
                page.locator("#project-new-name").fill("Retain this creator draft")
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.locator("#project-new-name")).to_be_visible()
                expect(page.locator("#project-new-name")).to_have_value("Retain this creator draft")
                page.get_by_role("button", name="Clear new project", exact=True).click()
                checks["mobile_creator_collapses_only_when_clean_and_retains_drafts"] = True
                page.set_viewport_size({"width": 1440, "height": 1000})
                section(page, "overview")
                page.screenshot(path=str(out / "project-workspace-desktop.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(out / "project-workspace-mobile.png"))
                page.get_by_role("button", name="Chat with this project", exact=True).click()
                expect(page.locator("#view-label")).to_have_text("Chat")
                expect(page.locator("#prompt")).to_have_value(
                    "Show my project decisions and next steps"
                )
                assert page.evaluate("state.project.id") == cedar
                assert not provider.calls
                checks["scoped_chat_prepares_prompt_without_sending_or_creating_conversation"] = (
                    True
                )
                browser.close()
            assert not report["javascript_errors"], report["javascript_errors"]
            (out / "project-workspace-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
