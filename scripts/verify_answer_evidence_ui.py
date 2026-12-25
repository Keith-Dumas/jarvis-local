"""Verify historical answer evidence with disposable data and no model inference."""

import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.citations import labels
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def __init__(self):
        self.inference_calls = []

    def models(self):
        return ["jarvis-fast:latest"]

    def embed(self, model, texts):
        self.inference_calls.append("embed")
        raise AssertionError("This historical evidence check must not embed")

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.inference_calls.append("chat_stream")
        raise AssertionError("This historical evidence check must not infer")


def save_turn(db, title, answer, sources, route=None):
    cid = db.create_conversation(title)
    turn = db.start_turn(cid, route or {"model": "synthetic-model"}, sources)
    db.add_message(cid, "user", "Synthetic evidence request", turn_id=turn)
    db.add_message(cid, "assistant", answer, turn_id=turn)
    db.finish_turn(turn, "complete")
    return cid


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    checks = []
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
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        imports = ImportService(settings, db)
        path = root / "evidence.txt"
        original_text = "Cedar used SQLite. <img src=x onerror=alert(1)>\nHistorical quote."
        saved_excerpt = original_text.splitlines()[0]
        path.write_text(original_text)
        batch = imports.import_path(path)
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        base = {
            "path": str(path),
            "start_line": 1,
            "end_line": 2,
            "title": "Literal <img src=x onerror=alert(1)>",
            "text": original_text,
        }
        memory, project, imported, user_note, summary, nearby, unknown = (
            "M" + "1" * 16,
            "P" + "2" * 32,
            "K" + "3" * 16,
            "P" + "4" * 32,
            "K" + "5" * 16,
            "R" + "6" * 16,
            "K" + "7" * 16,
        )
        sources = [
            {
                **base,
                "source_id": memory,
                "context_kind": "personal_memory",
                "title": "preferred_editor",
                "text": "Vim",
                "recorded_by": "Explicit synthetic approval",
                "memory_updated_at": "2026-01-01T00:00:00Z",
            },
            {
                **base,
                "source_id": project,
                "context_kind": "project_item",
                "title": "Cedar · decision",
                "note": "Use SQLite; this is a reviewed note.",
                "quote": "Cedar used SQLite.",
                "text": "Use SQLite; this is a reviewed note.\nSupporting quote: Cedar used SQLite.",
                "note_basis": "sourced_note",
                "record_id": record,
                "item_revision": 3,
                "item_status": "open",
                "item_kind": "decision",
                "item_updated_at": "2026-01-02T00:00:00Z",
                "project_revision": 5,
                "project_status": "active",
                "evidence_current": True,
            },
            {
                **base,
                "source_id": imported,
                "record_id": record,
                "text": saved_excerpt,
                "end_line": 1,
                "excerpt_truncated": True,
                "original_excerpt_chars": len(original_text),
            },
            {
                **base,
                "source_id": user_note,
                "title": "Cedar · question",
                "context_kind": "project_item",
                "note_basis": "user_note",
                "note": "Which recovery target should we set?",
                "quote": "",
                "text": "Which recovery target should we set?",
                "item_revision": 2,
                "item_status": "open",
            },
            {
                **base,
                "source_id": summary,
                "available_via": "saved_summary",
                "summary_title": "Saved <script>unsafe()</script> continuity",
                "text": "Summary-linked original evidence excerpt.",
            },
            {
                **base,
                "source_id": nearby,
                "text": "A nearby message, not proof of agreement.",
                "line_basis": "nearby imported message excerpt",
                "platform": "synthetic",
                "author": "River",
                "role": "user",
                "text_truncated": True,
            },
            {
                **base,
                "source_id": "P" + "8" * 32,
                "path": "project:historical",
                "title": "Older project note",
                "text": "Historical P snapshot without revision fields.",
                "line_basis": "user-maintained project note",
                "record_id": None,
            },
            {
                **base,
                "source_id": imported,
                "available_via": "saved_summary",
                "text": "Short duplicate must not replace direct snapshot.",
            },
        ]
        tool_excerpt = {
            **base,
            "source_id": imported,
            "record_id": record,
            "occurred_at": "2026-01-03T00:00:00Z",
            "line_basis": "imported message excerpt",
        }
        sources.extend(
            [
                {**sources[2], "rank": 0.7, "sha256": "ignored-display-hash", "mime": "text/plain"},
                tool_excerpt,
                {
                    **dict(reversed(list(tool_excerpt.items()))),
                    "score": 0.8,
                    "search_limited": True,
                },
            ]
        )
        answer = (
            f"Exact answer <img src=x onerror=alert(1)> [{memory}, {project}; {nearby}].\n"
            f"The longer saved excerpt also says: Historical quote.\n"
            f"Bare ID: {imported}. Unknown: [{unknown}]."
        )
        cid = save_turn(
            db,
            "Evidence categories",
            answer,
            sources,
            {
                "model": "synthetic-model",
                "retrieval": {
                    "mode": "follow_up",
                    "query": "Cedar backup plan <script>unsafe()</script>",
                    "origin_turn_id": "a" * 32,
                },
            },
        )
        plain = save_turn(db, "No saved references", "Plain exact answer.", [])
        # Only the second turn has imported evidence supplied directly. A
        # workspace K and a history-only source must not inflate its count.
        mixed = save_turn(
            db,
            "Workspace and Inbox",
            "A file and a saved note.",
            [{**base, "source_id": "K" + "b" * 16}, {**sources[4], "record_id": record}],
        )
        second = db.start_turn(
            mixed,
            {"model": "synthetic-model", "task": "inbox"},
            [{**tool_excerpt, "partial_match": True}],
        )
        db.add_message(mixed, "user", "Check this single excerpt.", turn_id=second)
        db.add_message(mixed, "assistant", "One saved source.", turn_id=second)
        db.finish_turn(second, "complete")
        approved = save_turn(
            db,
            "No matching approved fact",
            "No matching approved fact is available.",
            [],
            {"response_mode": "approved_memory", "model": None},
        )
        snapshot = db.transcript(cid)
        app = WebApp(agent, "synthetic-answer-evidence-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1100})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("id=>openConversation(id)", cid)
                body = page.locator("#messages .assistant .message-body")
                assert body.inner_text() == answer
                opener = page.locator(".answer-evidence-button")
                opener.click()
                dialog = page.locator("#answer-evidence-dialog")
                expect(dialog).to_be_visible()
                assert dialog.get_attribute("aria-labelledby") == "answer-evidence-title"
                expect(dialog.locator(".evidence-counts dd")).to_have_text(["3", "1", "3", "1"])
                coverage = dialog.locator(".answer-import-coverage")
                expect(coverage).to_have_text(
                    "The local library index supplied 2 excerpts (1 direct, 1 nearby message) "
                    "for this reply. Some text was shortened. Search coverage was limited."
                )
                checks.append("per_turn_imported_excerpt_counts_and_shortening")
                expect(dialog.locator('.answer-source-card[data-reference="cited"]')).to_have_count(
                    3
                )
                expect(dialog.locator('.answer-source-card[data-reference="bare"]')).to_have_count(
                    1
                )
                expect(
                    dialog.locator('.answer-source-card[data-reference="available"]')
                ).to_have_count(3)
                expect(dialog).to_contain_text("Unverified citation: " + unknown)
                expect(dialog).to_contain_text("not a truth score")
                checks.append("distinct_known_cited_bare_available_and_unknown")

                expect(
                    dialog.locator(".answer-source-card > .evidence-tags > .evidence-kind")
                ).to_have_text(
                    [
                        "Approved memory",
                        "Project note",
                        "Imported evidence",
                        "Imported evidence",
                        "Project note",
                        "Saved continuity note",
                        "Project note",
                    ]
                )
                expect(dialog).to_contain_text("Memory saved: 2026-01-01T00:00:00Z")
                expect(dialog).to_contain_text("Recorded by: Explicit synthetic approval")
                expect(dialog).to_contain_text("Item revision: 3")
                expect(dialog).to_contain_text("Item status: open")
                expect(dialog).to_contain_text("Project revision: 5")
                expect(dialog).to_contain_text("Project status: active")
                source_card = dialog.locator(f'[data-source-id="{project}"]')
                expect(source_card.locator("h4")).to_have_text(
                    ["Saved project note", "Supporting quote saved with the note"]
                )
                expect(source_card.locator("pre")).to_have_text(
                    ["Use SQLite; this is a reviewed note.", "Cedar used SQLite."]
                )
                expect(dialog.locator(f'[data-source-id="{user_note}"]')).to_contain_text(
                    "User project note · no imported supporting quote."
                )
                expect(dialog).to_contain_text("Current eligibility has not been checked here")
                imported_card = dialog.locator(f'[data-source-id="{imported}"]')
                expect(imported_card).to_contain_text(
                    "This saved snapshot is shortened. Open the original record to read more."
                )
                expect(imported_card.locator(":scope > pre")).to_have_text(saved_excerpt)
                expect(imported_card.locator(":scope > pre")).not_to_contain_text(
                    "Historical quote."
                )
                expect(dialog.locator(f'[data-source-id="{nearby}"]')).to_contain_text(
                    "This saved snapshot is shortened; it does not contain the full source."
                )
                checks.append("snapshot_revision_status_source_quote_and_user_note")
                legacy = dialog.locator('[data-source-id="P' + "8" * 32 + '"]')
                expect(legacy).to_contain_text("Project note")
                expect(legacy).to_contain_text("does not include an item revision or status")
                expect(legacy).not_to_contain_text("Item revision:")
                checks.append("legacy_project_snapshot_keeps_type_without_invented_revision")
                expect(dialog).to_contain_text("machine-generated and explicitly saved")
                expect(dialog).to_contain_text("Saved <script>unsafe()</script> continuity")
                expect(dialog).to_contain_text("A nearby message, not proof of agreement")
                expect(dialog).to_contain_text("Searched current evidence again for this topic")
                expect(dialog).to_contain_text("Cedar backup plan <script>unsafe()</script>")
                expect(dialog).not_to_contain_text("Short duplicate must not replace")
                assert not dialog.locator("img,script").count()
                checks.append("summary_provenance_literal_content_and_direct_snapshot_priority")

                other_excerpts = imported_card.locator(".answer-source-variants")
                expect(other_excerpts.locator("summary")).to_have_text(
                    "Other saved excerpts for this source"
                )
                expect(other_excerpts.locator(".answer-source-variant")).to_have_count(1)
                expect(other_excerpts.locator("pre")).not_to_be_visible()
                other_excerpts.locator("summary").click()
                expect(other_excerpts.locator("pre")).to_be_visible()
                expect(other_excerpts.locator("pre")).to_have_text(original_text)
                expect(other_excerpts).to_contain_text("Source date: 2026-01-03T00:00:00Z")
                expect(other_excerpts).to_contain_text("reference counts count this source once")
                expect(dialog.locator(".evidence-counts dd")).to_have_text(["3", "1", "3", "1"])
                assert body.inner_text() == answer
                variant_counts = page.evaluate(
                    """id=>{
                        const source={source_id:id,text:'same excerpt',path:'saved.txt',
                            occurred_at:'2026-01-01',item_revision:1};
                        return [
                            {...source,rank:0.5,score:0.7,sha256:'hash',mime:'text/plain'},
                            {...source,text:'different excerpt'},
                            {...source,occurred_at:'2026-01-02'},
                            {...source,item_revision:2},
                            {...source,item_revision:undefined,project_item_revision:1}
                        ].map(other=>(answerEvidence({sources:[source,other]},id).variants.get(id)||[]).length);
                    }""",
                    imported,
                )
                assert variant_counts == [0, 1, 1, 1, 0]
                checks.append("distinct_direct_excerpt_variants_preserve_counts_and_dedupe")

                known = "K1234567890abcdef"
                parser_cases = [
                    "Plain answer",
                    known,
                    known + " " + known,
                    "[" + known + ", M0000000000000000]",
                    "prefix" + known,
                    "é" + known,
                    "中" + known,
                    "_" + known,
                    known + "é",
                    known + "中",
                    known + "_",
                    known + "g",
                    known + "0",
                    "[K" + "a" * 65 + "]",
                    "[K" + "a" * 15 + "]",
                    "[" + known + "0]",
                    "[" + known + "] " + known,
                    "[" + known + "\\n]",
                    "[" + known + "\n]",
                    "(" + known + ")",
                    "[MABCDEF1234567890]",
                    "[Kabcdef1234567890, P" + "f" * 32 + "]",
                    "[[" + known + "]]",
                    "[é" + known + "]",
                    "[" + known + "-suffix]",
                    "[" + known + "/next]",
                ]
                actual = page.evaluate(
                    "cases=>cases.map(text=>({cited:[...answerEvidence({sources:[]},text).cited].sort(),"
                    "all:answerSourceLabels(text)}))",
                    parser_cases,
                )
                for text, result in zip(parser_cases, actual, strict=True):
                    assert result["cited"] == sorted(labels(text)), (text, result)
                classification = page.evaluate(
                    """id=>[id+'0','é'+id,id+'é',id+'g','K'+'a'.repeat(65),
                       '['+id+'] '+id].map(answer=>{
                       const e=answerEvidence({sources:[{source_id:id}]},answer);
                       return {known:e.knownCited.length+e.knownBare.length,
                           unknown:e.unknown.length,bare:e.knownBare.length};})""",
                    known,
                )
                assert classification == [
                    {"known": 0, "unknown": 1, "bare": 0},
                    {"known": 0, "unknown": 0, "bare": 0},
                    {"known": 0, "unknown": 0, "bare": 0},
                    {"known": 0, "unknown": 0, "bare": 0},
                    {"known": 0, "unknown": 0, "bare": 0},
                    {"known": 1, "unknown": 0, "bare": 0},
                ]
                checks.append("26_parser_cases_match_backend_and_reject_substrings")

                interrupted = page.evaluate(
                    r"""id=>{
                      const text='['.repeat(12000)+id+'\n[Maabbccddeeff0011]';
                      const e=answerEvidence({sources:[{source_id:id}]},text);
                      return {bare:e.knownBare,cited:[...e.cited]};
                    }""",
                    known,
                )
                assert interrupted == {"bare": [known], "cited": ["Maabbccddeeff0011"]}
                checks.append("unterminated_brackets_do_not_swallow_next_line")

                for width, height in ((1440, 1100), (768, 1024), (390, 844), (320, 740)):
                    page.set_viewport_size({"width": width, "height": height})
                    assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    if width in (1440, 390):
                        dialog.evaluate("el=>el.scrollTop=0")
                        page.screenshot(
                            path=str(
                                output
                                / f"jarvis-answer-evidence-{'desktop' if width == 1440 else 'mobile'}.png"
                            )
                        )
                    for _ in range(5):
                        page.keyboard.press("Tab")
                        assert page.evaluate(
                            "document.activeElement===document.body||document.querySelector('#answer-evidence-dialog').contains(document.activeElement)"
                        )
                    page.locator("#prompt").evaluate("el=>el.focus()")
                    assert not page.locator("#prompt").evaluate("el=>el===document.activeElement")
                page.keyboard.press("Escape")
                expect(dialog).not_to_be_visible()
                expect(opener).to_be_focused()
                assert body.inner_text() == answer
                checks.append("four_responsive_widths_modal_keyboard_and_exact_answer")
                page.set_viewport_size({"width": 1440, "height": 1100})

                with db.connect() as connection:
                    connection.execute(
                        "UPDATE import_records SET content=?, metadata=json_set(metadata,'$.withdrawn',json('true')) WHERE id=?",
                        ("CURRENT RECORD CORRECTION", record),
                    )
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("id=>openConversation(id)", cid)
                opener.click()
                expect(dialog).to_contain_text(saved_excerpt)
                expect(dialog).not_to_contain_text("CURRENT RECORD CORRECTION")
                expect(dialog).to_contain_text("Opens the current imported record")
                dialog.locator(f'[data-source-id="{imported}"]').locator(":scope > button").click()
                expect(page.locator("#record-dialog")).to_contain_text("CURRENT RECORD CORRECTION")
                expect(page.locator("#record-dialog")).to_contain_text("WITHDRAWN EVIDENCE")
                page.locator("#record-close").click()
                expect(dialog).to_be_visible()
                expect(dialog).to_contain_text(saved_excerpt)
                dialog.get_by_role("button", name="Close", exact=True).click()
                with page.expect_download() as download_info:
                    page.locator("#export").click()
                exported = root / "evidence-export.json"
                download_info.value.save_as(exported)
                saved = json.loads(exported.read_text())
                assert saved["turns"] == snapshot["turns"]
                assert saved["messages"] == snapshot["messages"]
                assert db.transcript(cid) == snapshot
                checks.append("history_survives_correction_withdrawal_reload_and_full_export")
                checks.append("current_record_opens_separately_from_saved_excerpt")

                page.evaluate("id=>openConversation(id)", mixed)
                page.locator(".answer-evidence-button").last.click()
                expect(coverage).to_have_text(
                    "The local Inbox index supplied 1 direct excerpt for this reply. "
                    "Some excerpts matched only part of the query."
                )
                dialog.get_by_role("button", name="Close", exact=True).click()
                page.locator(".answer-evidence-button").first.click()
                expect(dialog).to_be_visible()
                expect(coverage).to_have_count(0)
                dialog.get_by_role("button", name="Close", exact=True).click()
                checks.append("no_history_only_or_workspace_counts_across_turns")

                page.evaluate("id=>openConversation(id)", plain)
                page.locator(".answer-evidence-button").click()
                expect(dialog).to_contain_text("No source snapshots were saved for this turn")
                expect(coverage).to_have_count(0)
                expect(dialog).to_contain_text("conversation history or model knowledge")
                dialog.get_by_role("button", name="Close", exact=True).click()
                page.evaluate("id=>openConversation(id)", approved)
                page.locator(".answer-evidence-button").click()
                expect(dialog).to_contain_text("No matching approved fact")
                expect(coverage).to_have_count(0)
                expect(dialog).not_to_contain_text("model knowledge")
                expect(dialog).not_to_contain_text("Unknown model")
                dialog.get_by_role("button", name="Close", exact=True).click()
                checks.append("empty_generated_and_approved_memory_have_distinct_copy")

                # The new deterministic route must remain understandable with no
                # model available and after reopening the saved conversation.
                page.evaluate("()=>newConversation()")
                page.locator("#prompt").fill("continue")
                page.locator("#send").click()
                expect(page.locator("#send")).to_be_enabled(timeout=10000)
                expect(page.locator("#route")).to_contain_text("Topic needed · no model used")
                expect(page.locator("#route")).not_to_contain_text("Unknown model")
                page.locator(".answer-evidence-button").click()
                expect(dialog).to_contain_text("No model, source search or tool was used")
                expect(dialog).not_to_contain_text("model knowledge")
                expect(dialog.locator(".evidence-counts dd")).to_have_text(["0", "0", "0", "0"])
                dialog.get_by_role("button", name="Close", exact=True).click()
                current = db.conversations()[0]["id"]
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("id=>openConversation(id)", current)
                expect(page.locator("#route")).to_contain_text("Topic needed · no model used")
                page.locator(".answer-evidence-button").click()
                expect(dialog).to_contain_text("No model, source search or tool was used")
                assert not provider.inference_calls
                checks.append("offline_topic_clarification_live_and_after_reload")
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "checks": checks,
                "groups_passed": len(checks),
                "parser_cases": len(parser_cases),
                "responsive_widths": [1440, 768, 390, 320],
                "model_inference_calls": provider.inference_calls,
                "javascript_errors": errors,
            }
            (output / "answer-evidence-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
