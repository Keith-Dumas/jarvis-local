"""Exercise approved-memory readback in Chromium on a disposable synthetic library."""

import json
import re
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.ollama import OllamaError
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    def __init__(self):
        self.calls = []
        self.offline = False

    def models(self):
        if self.offline:
            raise OllamaError("Synthetic Ollama offline")
        return ["qwen3.5:4b", "jarvis-fast:latest", "jarvis-heavy:latest"]

    def embed(self, model, texts):
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.calls.append({"model": model, "messages": messages})
        yield {"message": {"content": "General model response."}, "done": True}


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
        original_name = 'Rowan\n"quoted" <img src=x onerror=alert(1)>'
        serialized_name = json.dumps(original_name, ensure_ascii=False)
        db.upsert_memory("name", original_name, "synthetic_test")
        db.upsert_memory("preferred_editor", "Vim", "synthetic_test")
        app = WebApp(agent, "synthetic-recall-token-" * 3)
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
                new_chat(page)
                page.locator("#prompt").fill("What is my name?")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body")).to_contain_text(
                    serialized_name
                )
                expect(page.locator("#send")).to_be_enabled()
                assert not provider.calls
                expect(page.locator("#route")).to_contain_text("Approved memory")
                assert not page.locator("#messages img").count()
                expect(page.locator("#messages .answer-evidence-summary")).to_have_text(
                    "1 saved source referenced."
                )
                conversation = db.conversations()[0]["id"]
                transcript = db.transcript(conversation)
                first_turn = transcript["turns"][0]
                assert first_turn["route"]["response_mode"] == "approved_memory"
                assert first_turn["route"]["model"] is None
                source = first_turn["sources"][0]
                assert source["text"] == original_name
                assert source["context_kind"] == "personal_memory"
                assert re.fullmatch(r"M[0-9a-f]{16}", source["source_id"])
                first_answer = next(
                    message["content"]
                    for message in transcript["messages"]
                    if message["role"] == "assistant"
                )
                assert "[" + source["source_id"] + "]" in first_answer
                assert first_turn["status"] == "complete"

                page.locator(".answer-evidence-button").click()
                dialog = page.locator("#answer-evidence-dialog")
                expect(dialog).to_contain_text("Approved memory")
                expect(dialog).to_contain_text("without calling a model")
                expect(dialog).to_contain_text("Personal memory snapshot")
                expect(dialog).to_contain_text(original_name)
                assert not dialog.locator("img").count()
                page.screenshot(path=str(output / "jarvis-memory-recall.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                page.screenshot(path=str(output / "jarvis-memory-recall-mobile.png"))
                dialog.get_by_role("button", name="Close", exact=True).click()

                # A missing approved fact must not be guessed from general model knowledge.
                page.locator("#prompt").fill("What is my website?")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    re.compile("approved", re.IGNORECASE)
                )
                expect(page.locator("#send")).to_be_enabled()
                assert not provider.calls
                missing = db.transcript(conversation)["turns"][-1]
                assert missing["route"]["response_mode"] == "approved_memory"
                assert missing["sources"] == []
                page.locator(".answer-evidence-button").last.click()
                expect(dialog).to_contain_text("No matching approved fact")
                expect(dialog).not_to_contain_text("model knowledge")
                dialog.get_by_role("button", name="Close", exact=True).click()

                # Competing approved aliases expose both snapshots instead of choosing a fact.
                db.upsert_memory("preferences.editor", "VS Code", "synthetic_test")
                page.locator("#prompt").fill("What editor do I prefer?")
                page.locator("#send").click()
                answer = page.locator("#messages .assistant .message-body").last
                expect(answer).to_contain_text("Vim")
                expect(answer).to_contain_text("VS Code")
                expect(answer).to_contain_text(re.compile("disagree", re.IGNORECASE))
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#messages .answer-evidence-summary").last).to_have_text(
                    "2 saved sources referenced."
                )
                assert not provider.calls
                conflict = db.transcript(conversation)["turns"][-1]
                assert {snapshot["text"] for snapshot in conflict["sources"]} == {
                    "Vim",
                    "VS Code",
                }
                assert conflict["route"]["response_mode"] == "approved_memory"

                # Correcting today's memory must retain yesterday's evidence snapshot.
                db.upsert_memory("name", "Rowan corrected", "synthetic_test")
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("(id)=>openConversation(id)", conversation)
                expect(page.locator("#route")).to_contain_text("Approved memory")
                expect(page.locator("#messages .assistant .message-body").first).to_contain_text(
                    serialized_name
                )
                page.locator(".answer-evidence-button").first.click()
                expect(dialog).to_contain_text(original_name)
                expect(dialog).not_to_contain_text("Rowan corrected")
                dialog.get_by_role("button", name="Close", exact=True).click()
                page.set_viewport_size({"width": 1440, "height": 1100})

                # Conversation exports preserve the response mode and its original snapshot.
                with page.expect_download() as download_info:
                    page.locator("#export").click()
                exported = root / "export.json"
                download_info.value.save_as(exported)
                saved = json.loads(exported.read_text())
                assert saved["turns"][0]["route"]["response_mode"] == "approved_memory"
                assert saved["turns"][0]["route"]["model"] is None
                assert saved["turns"][0]["sources"][0]["text"] == original_name

                # Readback also works when Ollama is offline and Heavy is selected.
                provider.offline = True
                page.locator("#model").select_option("jarvis-heavy:latest")
                page.locator("#prompt").fill("What is my name?")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    "Rowan corrected"
                )
                expect(page.locator("#send")).to_be_enabled()
                assert not provider.calls
                expect(page.locator("#route")).to_contain_text("Approved memory")
                provider.offline = False
                # General prompts still honor the selected model.
                page.locator("#model").select_option("jarvis-fast:latest")
                page.locator("#prompt").fill("Explain how a text editor works.")
                page.locator("#send").click()
                expect(page.locator("#messages .assistant .message-body").last).to_have_text(
                    "General model response."
                )
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#route")).to_contain_text("jarvis-fast:latest")
                assert len(provider.calls) == 1
                assert provider.calls[0]["model"] == "jarvis-fast:latest"

                # The welcome action gives an explicit approved-memory overview.
                new_chat(page)
                page.get_by_role("button", name="Check my memory", exact=False).click()
                overview = page.locator("#messages .assistant .message-body").last
                expect(overview).to_contain_text("Rowan corrected")
                expect(overview).to_contain_text("Vim")
                expect(overview).to_contain_text("VS Code")
                expect(page.locator("#send")).to_be_enabled()
                assert len(provider.calls) == 1
                overview_conversation = page.evaluate("()=>state.conversation")
                overview_turn = db.transcript(overview_conversation)["turns"][-1]
                assert overview_turn["route"]["response_mode"] == "approved_memory"
                assert len(overview_turn["sources"]) == 3

                # A deleted fact must not be supplied from earlier conversation snapshots.
                assert db.delete_memory("name")
                page.locator("#prompt").fill("What is my name?")
                page.locator("#send").click()
                missing_answer = page.locator("#messages .assistant .message-body").last
                expect(missing_answer).to_contain_text(re.compile("approved", re.IGNORECASE))
                expect(missing_answer).not_to_contain_text("Rowan corrected")
                expect(page.locator("#send")).to_be_enabled()
                assert len(provider.calls) == 1
                deleted = db.transcript(overview_conversation)["turns"][-1]
                assert deleted["sources"] == []
                assert deleted["route"]["response_mode"] == "approved_memory"
                expect(page.locator("#turn-sources .card")).to_have_count(0)
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "exact_memory_readback_without_inference": True,
                "explicit_route_live_and_after_reload": True,
                "memory_citation_and_evidence": True,
                "historical_snapshot_after_correction": True,
                "conversation_export_preserves_response_mode": True,
                "html_value_rendered_as_text": True,
                "multiline_and_quoted_value_preserved": True,
                "missing_approved_fact_without_guessing": True,
                "competing_approved_aliases_cited_without_selection": True,
                "new_reads_use_current_value": True,
                "readback_while_ollama_offline_with_heavy_selected": True,
                "general_prompt_honors_manual_model": True,
                "welcome_action_approved_memory_overview": True,
                "deleted_memory_not_reused_from_conversation": True,
                "desktop_mobile": True,
                "javascript_errors": errors,
            }
            (output / "memory-recall-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
