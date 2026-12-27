"""Check bounded history, full exports and stale-response guards using synthetic data."""

import json
import re
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_chat_paging import populate_history
from test_release import FakeProvider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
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
        large = db.create_conversation("Large synthetic history")
        populate_history(db, large)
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
                page.locator("#conversation-more").click()
                expect(page.locator("#conversation-items button")).to_have_count(80)
                ids = page.locator("#conversation-items button").evaluate_all(
                    "buttons=>buttons.map(button=>button.dataset.conversation)"
                )
                assert len(ids) == len(set(ids))
                report["checks"]["conversation_list_bounded_and_cursor_paged"] = True

                # Opening an older result used to re-fetch page one, losing
                # the selected chat and every page that had been appended.
                sidebar_reads = []

                def record_sidebar(req):
                    if "/api/conversations?" in req.url:
                        sidebar_reads.append(req.url)

                page.on("request", record_sidebar)
                page.locator("#conversation-items button").last.click()
                selected = page.locator("#conversation-items button.selected")
                expect(selected).to_have_attribute("data-conversation", ids[-1])
                expect(page.locator("#conversation-items button")).to_have_count(80)
                page.locator("#new-chat").click()
                expect(selected).to_have_count(0)
                expect(page.locator("#conversation-items button")).to_have_count(80)
                page.remove_listener("request", record_sidebar)
                assert not sidebar_reads, sidebar_reads
                report["checks"]["open_and_new_keep_loaded_pages_without_refetch"] = True

                page.locator("#conversation-query").fill("Cedar user")
                page.locator("#conversation-query").press("Enter")
                expect(page.locator("#conversation-items button")).to_have_count(1)
                expect(page.locator("#conversation-items button")).to_have_text("Separate scope")
                page.locator("#conversation-query").fill("Assistant-only-needle")
                page.locator("#conversation-query").press("Enter")
                expect(page.locator("#conversation-items")).to_contain_text("No chats match")
                page.locator("#conversation-query").fill("Large synthetic")
                page.locator("#conversation-query").press("Enter")
                expect(page.locator("#conversation-items button")).to_have_text(
                    "Large synthetic history"
                )
                page.locator("#conversation-items button").click()
                page.wait_for_function("()=>!state.transcriptLoading && state.transcript!==null")
                expect(page.locator("#messages .message")).to_have_count(80)
                expect(page.locator("#messages")).to_contain_text("assistant message 9999")
                expect(page.locator("#messages .partial")).to_have_count(2)
                assert page.locator("#messages img").count() == 0
                report["checks"]["initial_10000_message_history_loads_only_80"] = True
                report["checks"]["cancelled_turn_retains_partial_marker"] = True

                page.locator("#messages").evaluate("element=>element.scrollTop=0")
                page.locator("#transcript-older").focus()
                page.locator("#transcript-older").press("Enter")
                expect(page.locator("#messages .message")).to_have_count(160)
                ids = page.locator("#messages .message").evaluate_all(
                    "messages=>messages.map(message=>Number(message.dataset.message))"
                )
                assert ids == list(range(9841, 10001))
                assert page.locator("#messages").evaluate("element=>element.scrollTop") > 0
                assert page.locator("#transcript-older").evaluate(
                    "element=>element===document.activeElement"
                )
                report["checks"]["older_page_keyboard_prepend_preserves_order_and_scroll"] = True

                page.locator(".answer-evidence-button").first.click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("Saved quote 4920")
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("<img src=x>")
                assert page.locator("#answer-evidence-dialog img").count() == 0
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                report["checks"]["older_turn_exact_literal_evidence_snapshot"] = True

                with page.expect_download() as download:
                    page.locator("#export").click()
                export = root / "export.json"
                download.value.save_as(export)
                data = json.loads(export.read_text())
                assert len(data["messages"]) == 10000
                assert data == {**db.transcript(large), "project": None}
                report["checks"]["export_includes_all_10000_messages_and_5000_turns"] = True

                # A slower search cannot replace the results of a later query.
                search_held = []
                search_pattern = re.compile(r"/api/conversations\?limit=40&q=Delayed$")

                def hold_search(route):
                    search_held.append(route)
                    page.evaluate("window.chatSearchHeld=true")

                page.route(search_pattern, hold_search)
                page.locator("#conversation-query").fill("Delayed")
                page.locator("#conversation-query").press("Enter")
                page.wait_for_function("()=>window.chatSearchHeld")
                page.locator("#conversation-query").fill("Large synthetic")
                page.locator("#conversation-query").press("Enter")
                page.wait_for_function(
                    "()=>document.getElementById('conversation-items').getAttribute('aria-busy')==='false'"
                )
                search_held.pop().fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "items": [{"id": other, "title": "STALE result"}],
                            "has_more": False,
                            "next_before": None,
                            "search": "Delayed",
                        }
                    ),
                )
                page.wait_for_timeout(100)
                expect(page.locator("#conversation-items button")).to_have_text(
                    "Large synthetic history"
                )
                page.unroute(search_pattern, hold_search)
                report["checks"]["delayed_search_cannot_replace_later_results"] = True

                # An older-page reply must not overwrite a newly opened conversation.
                held = []
                older_pattern = re.compile(rf"/api/conversations/{large}\?limit=80&before=\d+$")

                def hold_older(route):
                    held.append(route)
                    page.evaluate("window.chatOlderHeld=true")

                page.route(older_pattern, hold_older)
                page.locator("#messages").evaluate("element=>element.scrollTop=0")
                page.locator("#transcript-older").click()
                page.wait_for_function("()=>window.chatOlderHeld")
                page.evaluate("id=>{void openConversation(id)}", other)
                page.wait_for_function(
                    "id=>state.conversation===id && !state.transcriptLoading", arg=other
                )
                held.pop().continue_()
                page.wait_for_timeout(100)
                expect(page.locator("#title")).to_have_text("Separate scope")
                expect(page.locator("#messages .message")).to_have_count(2)
                page.unroute(older_pattern, hold_older)
                report["checks"]["delayed_older_page_cannot_cross_conversation"] = True

                # A stale open failure must not replace the new-chat title, draft or notice.
                open_pattern = re.compile(rf"/api/conversations/{large}\?limit=80$")

                def hold_open(route):
                    held.append(route)
                    page.evaluate("window.chatOpenHeld=true")

                page.route(open_pattern, hold_open)
                page.evaluate("id=>{void openConversation(id)}", large)
                page.wait_for_function("()=>window.chatOpenHeld")
                page.locator("#new-chat").click()
                page.locator("#prompt").fill("Unsaved synthetic draft")
                held.pop().fulfill(
                    status=400, content_type="application/json", body='{"error":"stale failure"}'
                )
                page.wait_for_timeout(100)
                expect(page.locator("#title")).to_have_text("New conversation")
                expect(page.locator("#prompt")).to_have_value("Unsaved synthetic draft")
                expect(page.locator("#notice")).to_be_empty()
                expect(page.locator("#send")).to_be_enabled()
                page.unroute(open_pattern, hold_open)
                report["checks"]["delayed_open_failure_cannot_replace_new_chat_or_draft"] = True

                expect(page.locator("#conversation-query")).to_have_value("")
                expect(page.locator("#conversation-items button")).to_have_count(40)
                recent = page.locator("#conversation-items button").first
                recent_id = recent.get_attribute("data-conversation")
                recent.click()
                expect(selected).to_have_attribute("data-conversation", recent_id)
                expect(page.locator("#prompt")).to_have_value("")
                # Restore a chat older than the first page after clearing a filter.
                # It should stay selected without fetching the rest of the list.
                # Preserve the matching-turn completion lock while bounded evidence refresh waits.
                page.evaluate("id=>openConversation(id)", large)
                expect(page.locator("#prompt")).to_have_value("")
                expect(selected).to_have_attribute("data-conversation", str(large))
                expect(page.locator("#conversation-items button")).to_have_count(41)
                # Keep the history test local. "latest" can also trigger Auto web.
                auto = page.locator("#chat-auto-web")
                if auto.get_attribute("aria-pressed") == "true":
                    auto.click()
                expect(auto).to_have_attribute("aria-pressed", "false")
                # The user already has messages up to 10000, so only fetch the delta.
                delta_pattern = re.compile(rf"/api/conversations/{large}\?limit=80&after=10000$")
                page.route(delta_pattern, hold_open)
                page.evaluate("window.chatOpenHeld=false")
                page.on("request", record_sidebar)
                previous = page.locator(".answer-evidence-button").count()
                page.locator("#prompt").fill("Synthetic latest question")
                expect(page.locator("#chat-web-preview")).to_be_hidden()
                page.locator("#send").click()
                page.wait_for_function("()=>window.chatOpenHeld && state.job===null && state.busy")
                expect(page.locator("#send")).to_be_disabled()
                expect(page.locator("#new-chat")).to_be_disabled()
                expect(page.locator(".answer-evidence-button")).to_have_count(previous)
                held.pop().continue_()
                page.wait_for_function("()=>!state.busy")
                expect(page.locator(".answer-evidence-button")).to_have_count(previous + 1)
                turn = db.transcript(large)["turns"][-1]
                assert page.evaluate("()=>state.transcript.turns.at(-1).id") == turn["id"]
                assert page.evaluate("()=>state.transcript.messages.length") == 82
                assert page.evaluate("()=>state.transcript.page.has_older") is True
                page.unroute(delta_pattern, hold_open)
                page.remove_listener("request", record_sidebar)
                assert not sidebar_reads, sidebar_reads
                expect(selected).to_have_attribute("data-conversation", str(large))
                report["checks"]["listed_chat_reply_skips_repeating_history_search"] = True
                report["checks"]["new_turn_uses_exact_cursor_and_keeps_history"] = True
                report["checks"]["matching_turn_evidence_lock_survives_bounded_refresh"] = True

                page.locator("#conversation-more").click()
                expect(page.locator("#conversation-items button")).to_have_count(81)
                page.locator("#conversation-more").click()
                rows = page.locator("#conversation-items button")
                expect(rows).to_have_count(102)
                expect(rows.last).to_have_attribute("data-conversation", str(large))
                expect(selected).to_have_count(1)
                assert (
                    rows.evaluate_all(
                        "rows => new Set(rows.map(row => row.dataset.conversation)).size"
                    )
                    == 102
                )
                report["checks"]["restored_older_selection_rejoins_exact_page_once"] = True

                # Keep both tabs on the same chat. The first tab's next incremental
                # response contains two complete turns, only one of which it streamed.
                second = context.new_page()
                second.set_default_timeout(10000)
                second.on("pageerror", lambda error: errors.append(str(error)))
                second.goto(server.origin + "/#token=" + app.token)
                second.locator("#shell").wait_for(state="visible")
                second.locator('#workspace-nav [data-view="chat"]').click()
                second.evaluate("id=>openConversation(id)", large)
                second.locator("#prompt").fill("Question from the other tab")
                second.locator("#send").click()
                second.wait_for_function("()=>!state.busy")
                second.close()
                reads = []

                def record_transcript(req):
                    if f"/api/conversations/{large}?" in req.url:
                        reads.append(req.url)

                page.on("request", record_transcript)
                page.locator("#prompt").fill("Question from the first tab")
                page.locator("#send").click()
                page.wait_for_function("()=>!state.busy")
                assert len(reads) == 1 and "&after=" in reads[0]
                expect(page.locator("#messages .message")).to_have_count(86)
                expect(page.locator("#messages .user").nth(-2)).to_contain_text(
                    "Question from the other tab"
                )
                expect(page.locator("#messages .user").last).to_contain_text(
                    "Question from the first tab"
                )
                assert page.evaluate("()=>state.transcript.messages.length") == 86
                latest = db.transcript_page(large, limit=4)["messages"]
                for row in latest:
                    article = page.locator(f'#messages [data-message="{row["id"]}"]')
                    expect(article).to_have_count(1)
                    if row["role"] == "assistant":
                        expect(article.locator(".response-feedback")).to_have_count(1)
                        expect(article.locator(".answer-evidence-button")).to_have_count(1)
                report["checks"]["second_tab_turn_visible_without_refetch_or_lost_history"] = True

                # An overflow is already a bounded tail. The existing before cursor
                # must still reach the missed rows with no duplicate request.
                with db.connect() as connection:
                    connection.executemany(
                        "INSERT INTO messages(conversation_id,role,content,created_at) "
                        "VALUES (?,'user',?,'now')",
                        [(large, f"Concurrent message {i}") for i in range(82)],
                    )
                reads.clear()
                page.locator("#prompt").fill("Question after many new messages")
                page.locator("#send").click()
                page.wait_for_function("()=>!state.busy")
                assert len(reads) == 1 and "&after=" in reads[0]
                expect(page.locator("#messages .message")).to_have_count(80)
                expect(page.locator("#messages .user").first).to_contain_text(
                    "Concurrent message 4"
                )
                page.locator("#transcript-older").click()
                expect(page.locator("#messages .message")).to_have_count(160)
                expect(page.locator("#messages")).to_contain_text("Concurrent message 0")
                ids = page.locator("#messages .message").evaluate_all(
                    "messages=>messages.map(message=>Number(message.dataset.message))"
                )
                assert ids == [m["id"] for m in db.transcript_page(large, limit=160)["messages"]]
                report["checks"]["overflow_tail_reuses_delta_and_preserves_paging"] = True

                # Sending in a saved thread must not discard an unfinished
                # first message parked before the user opened that thread.
                page.locator("#chat-fresh").click()
                page.get_by_role("button", name="Restore draft").click()
                expect(page.locator("#prompt")).to_have_value("Unsaved synthetic draft")
                expect(page.locator("#title")).to_have_text("New conversation")
                report["checks"]["unrelated_send_keeps_first_message"] = True

                for width in (390, 736, 1024, 1440):
                    page.set_viewport_size({"width": width, "height": 1000})
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                report["checks"]["history_ui_has_no_horizontal_overflow"] = True
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
    assert not errors, errors
    report["checks"]["no_javascript_errors"] = True
    destination = output / "chat-paging-ui-verification.json"
    destination.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
