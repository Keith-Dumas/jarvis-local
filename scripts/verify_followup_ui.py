"""Verify conversational retrieval continuity in Chromium on synthetic data only."""

import contextlib
import io
import json
import re
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from jarvis.agent import JarvisAgent
from jarvis.cli import stream_notice
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.followup import CLARIFICATION
from jarvis.import_service import ImportService
from jarvis.model_tiers import TIERS
from jarvis.retrieval import Retriever
from jarvis.streaming import StreamError
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class Provider:
    """Only echo current supplied evidence; never resolve follow-up prompts here."""

    def __init__(self):
        self.calls = []
        self.fail_next = False
        self.offline = False

    def models(self):
        if self.offline:
            raise AssertionError("Provider offline in clarification check")
        return ["qwen3.5:4b", TIERS["heavy"]["model"]]

    def embed(self, model, texts):
        if self.offline:
            raise AssertionError("Embedding unavailable in clarification check")
        return [[1.0, 0.0] for _ in texts]

    def chat_stream(self, model, messages, tools=None, cancel=None):
        if self.offline:
            raise AssertionError("Chat unavailable in clarification check")
        self.calls.append({"model": model, "messages": json.loads(json.dumps(messages))})
        if self.fail_next:
            self.fail_next = False
            yield {"message": {"content": "Synthetic interrupted answer."}, "done": False}
            raise StreamError("Synthetic failed topic")
        system = messages[0]["content"]
        labels = re.findall(r"\[(K[0-9a-f]{16})\]", system)
        if "Cedar uses SQLite" in system:
            content = "Current evidence: Cedar uses SQLite."
        elif "Piano lesson uses a keyboard" in system:
            content = "Current evidence: Piano lesson uses a keyboard."
        else:
            content = "No matching current imported evidence. Name the topic to continue."
        if labels:
            content += " " + " ".join("[" + label + "]" for label in labels)
        yield {"message": {"content": content}, "done": True}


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
        imports = ImportService(settings, db)
        records = {}
        for name, content in (
            ("Cedar", "Cedar uses SQLite. Next step: verify backup recovery."),
            ("Piano lesson", "Piano lesson uses a keyboard. Practice scales next."),
        ):
            path = root / (name + ".txt")
            path.write_text(content)
            batch = imports.import_path(path)
            records[name] = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        db.upsert_memory("preferred_editor", "Vim", "synthetic_test")
        app = WebApp(agent, "synthetic-follow-up-token-" * 3)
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
                # These short questions deliberately exercise local imported evidence.
                # Keep this fixture offline even if the same wording suggests a web search.
                web = page.locator("#chat-auto-web")
                expect(web).to_have_attribute("aria-pressed", "true")
                web.click()
                expect(web).to_have_attribute("aria-pressed", "false")

                def send(prompt):
                    expect(web).to_have_attribute("aria-pressed", "false")
                    page.locator("#prompt").fill(prompt)
                    expect(page.locator("#chat-web-preview")).to_be_hidden()
                    page.locator("#send").click()
                    page.wait_for_function("()=>!state.busy && state.conversation!==null")
                    conversation = page.evaluate("()=>state.conversation")
                    transcript = db.transcript(conversation)
                    turn = transcript["turns"][-1]
                    page.wait_for_function(
                        "id=>state.transcript?.turns.at(-1)?.id===id", arg=turn["id"]
                    )
                    user = next(
                        message
                        for message in reversed(transcript["messages"])
                        if message["role"] == "user"
                    )
                    assert user["content"] == prompt
                    expect(page.locator("#messages .user .message-body").last).to_have_text(prompt)
                    return conversation, turn

                def source_records(turn):
                    return {
                        source["record_id"] for source in turn["sources"] if source.get("record_id")
                    }

                # An explicit topic is retrieved normally, without a continuation label.
                topic = "What does Cedar use?"
                conversation, origin = send(topic)
                assert origin["status"] == "complete"
                assert origin["route"]["retrieval"]["mode"] == "prompt"
                assert source_records(origin) == {records["Cedar"]}
                expect(page.locator("#route")).not_to_contain_text("Continuing:")
                expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                    "Cedar uses SQLite"
                )

                # The backend—not this provider—resolves short and repeated follow-ups.
                for _ in range(2):
                    _, continued = send("continue")
                    retrieval = continued["route"]["retrieval"]
                    assert retrieval["mode"] == "follow_up"
                    assert retrieval["query"] == topic
                    assert retrieval["origin_turn_id"] == origin["id"]
                    assert retrieval["origin_prompt"] == topic
                    assert source_records(continued) == {records["Cedar"]}
                    expect(page.locator("#route")).to_contain_text("Continuing: " + topic)
                    expect(page.locator("#messages .assistant .message-body").last).to_contain_text(
                        "Cedar uses SQLite"
                    )
                    assert provider.calls[-1]["messages"][-1]["content"] == "continue"

                # A failed new topic blocks accidental reuse of an older subject.
                provider.fail_next = True
                _, failed = send("What instrument does Piano lesson use?")
                assert failed["status"] == "error"
                calls_before = len(provider.calls)
                _, continued = send("continue")
                assert continued["route"]["retrieval"]["mode"] == "follow_up_unresolved"
                assert continued["route"]["retrieval"]["origin_turn_id"] is None
                assert not source_records(continued)
                assert continued["route"]["response_mode"] == "continuation_clarification"
                assert len(provider.calls) == calls_before
                expect(page.locator("#route")).to_contain_text("Topic needed · no model used")
                expect(page.locator("#messages .assistant .message-body").last).to_have_text(
                    CLARIFICATION
                )

                # A completed new question takes over the subject and evidence.
                new_topic = "What is Piano lesson?"
                _, piano = send(new_topic)
                assert piano["route"]["retrieval"]["mode"] == "prompt"
                assert source_records(piano) == {records["Piano lesson"]}
                _, piano_follow_up = send("continue")
                assert piano_follow_up["route"]["retrieval"]["query"] == new_topic
                assert piano_follow_up["route"]["retrieval"]["origin_turn_id"] == piano["id"]
                assert source_records(piano_follow_up) == {records["Piano lesson"]}
                page.locator(".answer-evidence-button").last.click()
                dialog = page.locator("#answer-evidence-dialog")
                expect(dialog).to_contain_text("Continued topic")
                expect(dialog).to_contain_text(new_topic)
                expect(dialog).to_contain_text("Origin turn: " + piano["id"])
                expect(dialog).to_contain_text("Searched current evidence again")
                expect(dialog).to_contain_text("history can be historical")
                dialog.get_by_role("button", name="Close", exact=True).click()

                # Route and immutable origin metadata survive reload and export.
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("id=>openConversation(id)", conversation)
                expect(page.locator("#route")).to_contain_text("Continuing: " + new_topic)
                page.locator(".answer-evidence-button").last.click()
                expect(dialog).to_contain_text("Origin turn: " + piano["id"])
                dialog.get_by_role("button", name="Close", exact=True).click()
                with page.expect_download() as download_info:
                    page.locator("#export").click()
                exported = root / "export.json"
                download_info.value.save_as(exported)
                saved = json.loads(exported.read_text())
                exported_retrieval = saved["turns"][-1]["route"]["retrieval"]
                assert exported_retrieval == piano_follow_up["route"]["retrieval"]
                assert saved["messages"][-2]["content"] == "continue"

                # A delayed transcript keeps the composer locked until evidence is attached.
                transcript_path = re.compile(r"/api/conversations/\d+(?:\?.*)?$")
                held = []

                def hold_transcript(route):
                    held.append(route)
                    page.evaluate("window.followUpTranscriptHeld=true")

                page.route(transcript_path, hold_transcript)
                previous_buttons = page.locator(".answer-evidence-button").count()
                page.locator("#prompt").fill("continue")
                page.locator("#send").click()
                page.wait_for_function(
                    "()=>window.followUpTranscriptHeld && state.job===null && state.busy"
                )
                assert len(held) == 1
                expect(page.locator("#send")).to_be_disabled()
                expect(page.locator("#new-chat")).to_be_disabled()
                expect(page.locator(".answer-evidence-button")).to_have_count(previous_buttons)
                held.pop().continue_()
                page.wait_for_function("()=>!state.busy")
                expect(page.locator(".answer-evidence-button")).to_have_count(previous_buttons + 1)
                page.locator(".answer-evidence-button").last.click()
                expect(dialog).to_contain_text("Origin turn: " + piano["id"])
                dialog.get_by_role("button", name="Close", exact=True).click()

                # Authentication/refresh errors also release controls and never attach old evidence.
                page.evaluate("window.followUpTranscriptHeld=false")
                previous_buttons = page.locator(".answer-evidence-button").count()
                page.locator("#prompt").fill("continue")
                page.locator("#send").click()
                page.wait_for_function(
                    "()=>window.followUpTranscriptHeld && state.job===null && state.busy"
                )
                assert len(held) == 1
                expect(page.locator("#send")).to_be_disabled()
                held.pop().fulfill(
                    status=403,
                    content_type="application/json",
                    body=json.dumps({"error": "Synthetic transcript refresh unavailable"}),
                )
                page.wait_for_function("()=>!state.busy")
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#prompt")).to_be_enabled()
                expect(page.locator("#new-chat")).to_be_enabled()
                expect(page.locator("#notice")).to_have_text(
                    "Synthetic transcript refresh unavailable"
                )
                expect(page.locator(".answer-evidence-button")).to_have_count(previous_buttons)
                page.unroute(transcript_path, hold_transcript)

                # Origin/query values are displayed literally and stay bounded on mobile.
                html_topic = (
                    'What does Cedar use? <img src=x onerror=alert(1)> "quoted"\n'
                    + "long-topic " * 24
                ).strip()
                _, literal_origin = send(html_topic)
                _, literal_follow_up = send("continue")
                assert literal_follow_up["route"]["retrieval"]["query"] == html_topic
                literal_origin_id = literal_follow_up["route"]["retrieval"]["origin_turn_id"]
                assert literal_origin_id == literal_origin["id"]
                label = page.evaluate("()=>followUpLabel(state.transcript.turns.at(-1).route)")
                assert label.startswith("Continuing: What does Cedar use?")
                assert len(label) == 160 and label.endswith("…")
                assert not page.locator("#messages img").count()
                page.locator(".answer-evidence-button").last.click()
                expect(dialog).to_contain_text(html_topic)
                assert not dialog.locator("img").count()
                page.screenshot(path=str(output / "jarvis-follow-up.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                page.screenshot(path=str(output / "jarvis-follow-up-mobile.png"))
                dialog.get_by_role("button", name="Close", exact=True).click()
                page.set_viewport_size({"width": 1440, "height": 1100})

                # Completed approved-memory readback remains a separate route.
                _, memory = send("What editor do I prefer?")
                assert memory["route"]["response_mode"] == "approved_memory"
                expect(page.locator("#route")).to_contain_text("Approved memory")
                expect(page.locator("#route")).not_to_contain_text("Continuing:")

                # Fresh and failure-only conversations have no completed subject.
                for failure_first in (False, True):
                    new_chat(page)
                    if failure_first:
                        provider.fail_next = True
                        _, failed_only = send("What does Cedar use?")
                        assert failed_only["status"] == "error"
                    calls_before = len(provider.calls)
                    _, unresolved = send("continue")
                    retrieval = unresolved["route"]["retrieval"]
                    assert unresolved["status"] == "complete"
                    assert retrieval["mode"] == "follow_up_unresolved"
                    assert retrieval["query"] == ""
                    assert retrieval["origin_turn_id"] is None
                    assert retrieval["origin_prompt"] is None
                    assert not source_records(unresolved)
                    assert not any(
                        source["source_id"].startswith(("K", "R"))
                        for source in unresolved["sources"]
                    )
                    assert len(provider.calls) == calls_before
                    assert unresolved["route"]["response_mode"] == "continuation_clarification"
                    assert unresolved["route"]["model"] is None
                    expect(page.locator("#route")).to_contain_text("Topic needed · no model used")
                    expect(page.locator("#messages .assistant .message-body").last).to_have_text(
                        CLARIFICATION
                    )
                    page.locator(".answer-evidence-button").last.click()
                    expect(dialog).to_contain_text(
                        "No model, source search or tool was used for this clarification."
                    )
                    expect(dialog).not_to_contain_text("Continued topic")
                    dialog.get_by_role("button", name="Close", exact=True).click()

                # Heavy selection, provider outage, retrieval and RAM checks cannot block clarification.
                new_chat(page)
                page.locator("#model").select_option(TIERS["heavy"]["model"])
                calls_before = len(provider.calls)
                provider.offline = True
                try:
                    with (
                        patch(
                            "jarvis.routing.available_memory_gib", side_effect=AssertionError("RAM")
                        ),
                        patch.object(agent, "_context", side_effect=AssertionError("context")),
                        patch.object(retriever, "search", side_effect=AssertionError("search")),
                        patch.object(agent.tools, "execute", side_effect=AssertionError("tool")),
                    ):
                        offline_conversation, unresolved = send("please continue")
                    assert unresolved["status"] == "complete"
                    assert unresolved["sources"] == []
                    assert unresolved["route"]["response_mode"] == "continuation_clarification"
                    assert unresolved["route"]["model"] is None
                    assert unresolved["route"]["requested"] == TIERS["heavy"]["model"]
                    assert len(provider.calls) == calls_before
                    expect(page.locator("#messages .assistant .message-body").last).to_have_text(
                        CLARIFICATION
                    )
                    expect(page.locator("#send")).to_be_enabled()
                    page.reload()
                    page.locator("#shell").wait_for(state="visible")
                    page.evaluate("id=>openConversation(id)", offline_conversation)
                    expect(page.locator("#route")).to_contain_text("Topic needed · no model used")
                    expect(page.locator("#messages .assistant .message-body").last).to_have_text(
                        CLARIFICATION
                    )
                    with page.expect_download() as download_info:
                        page.locator("#export").click()
                    exported = root / "offline-clarification-export.json"
                    download_info.value.save_as(exported)
                    saved = json.loads(exported.read_text())
                    assert saved["turns"][-1]["route"] == unresolved["route"]
                    assert saved["messages"][-1]["content"] == CLARIFICATION
                    assert saved["turns"][-1]["sources"] == []
                finally:
                    provider.offline = False

                # CLI labels obey the same bounds and leave ordinary routes unchanged.
                stream = io.StringIO()
                with contextlib.redirect_stdout(stream):
                    stream_notice({"type": "route", **literal_follow_up["route"]})
                    stream_notice({"type": "route", **unresolved["route"]})
                    stream_notice({"type": "route", **origin["route"]})
                    stream_notice({"type": "route", **memory["route"]})
                lines = stream.getvalue().splitlines()
                continuation_line = next(line for line in lines if "Continuing:" in line)
                assert len(continuation_line.removeprefix("[context] ")) == 160
                assert any("[clarification] Topic needed" in line for line in lines)
                assert any("[memory] Approved memory" in line for line in lines)
                assert sum(line.startswith("[context]") for line in lines) == 1
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "real_backend_resolves_topic": True,
                "current_cedar_evidence_excludes_unrelated_piano": True,
                "repeated_followups_preserve_origin": True,
                "failed_topic_blocks_reuse_of_an_older_origin": True,
                "new_completed_topic_replaces_origin": True,
                "original_continue_message_preserved": True,
                "literal_query_and_origin_in_evidence_view": True,
                "reload_and_export_preserve_retrieval_metadata": True,
                "composer_waits_for_matching_evidence_attachment": True,
                "failed_transcript_refresh_restores_controls_without_old_evidence": True,
                "empty_and_failure_only_conversations_unresolved": True,
                "unresolved_short_continuation_is_application_clarification": True,
                "clarification_bypasses_offline_provider_heavy_ram_retrieval_and_tools": True,
                "clarification_route_and_exact_answer_survive_reload_and_full_export": True,
                "approved_memory_route_unchanged": True,
                "route_label_maximum_160_characters": True,
                "cli_route_labels": True,
                "desktop_mobile": True,
                "javascript_errors": errors,
            }
            (output / "follow-up-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
