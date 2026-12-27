"""Typed voice chat and Siri shortcut controls on a temporary owner server, with no actual phone or model."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import voice, write_review

PHONE = "http://100.64.0.2:8787" + voice.ASK
QUESTION = "Update a file <img src=x>"
CONTENT = "<script>alert(1)</script>\u202e" + "x" * 900


def check_power(page, direct, token):
    # Mock only the setting. No model, battery or live preferences are touched.
    snapshot = {"state": "idle", "enabled": False, "keep_ready": False}
    toggles = []

    def save(route):
        req = route.request
        assert req.method == "POST" and req.headers["authorization"] == "Bearer " + token
        body = req.post_data_json
        assert set(body) == {"enabled"} and type(body["enabled"]) is bool
        toggles.append(body["enabled"])
        if len(toggles) == 2:
            route.fulfill(status=400, json={"error": "Temporary failure"})
            return
        snapshot["keep_ready"] = body["enabled"]
        route.fulfill(json={"ok": True})

    page.route("**/api/voice", lambda r: r.fulfill(json=snapshot))
    page.route("**/api/voice/ready", save)
    try:
        page.goto(direct)
        box = page.get_by_role("checkbox", name="Keep Qwen ready on AC")
        expect(box).to_be_visible()
        expect(box).not_to_be_checked()
        page.locator("#voice-ready-info").click()
        expect(page.locator("#voice-ready-help")).to_contain_text("131,072")
        page.locator("#voice-ready-info").click()
        entry = page.locator("#voice-input")
        entry.fill("Unsent message")
        box.focus()
        for expected in (True, True, False):
            with page.expect_response("**/api/voice/ready"):
                box.press("Space")
            expect(box).to_be_enabled()
            expect(box).to_be_checked(checked=expected)
            expect(box).to_be_focused()
            expect(entry).to_have_value("Unsent message")
        assert toggles == [True, False, False]
        del snapshot["keep_ready"]
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#voice-ready-setting")).to_be_hidden()
        expect(entry).to_have_value("Unsent message")
    finally:
        page.unroute("**/api/voice")
        page.unroute("**/api/voice/ready")


def quick_launch(page, origin, token, polls):
    direct = origin + "/#voice"
    dialog = page.locator("#voice-dialog")
    page.goto(direct)
    expect(page.locator("#access-key")).to_be_visible()
    expect(dialog).to_be_hidden()
    assert not polls
    page.locator("#access-key").fill(token)
    page.locator("#access-key").press("Enter")
    expect(dialog).to_be_visible()
    expect(page.locator("#voice-status")).to_have_text("Ready to chat")
    expect(page).to_have_url(direct)
    expect(dialog).to_contain_text("24 hours after the last reply")

    # Delay the deferred voice script until after the authenticated boot event.
    pending = []
    page.route("**/voice.js*", lambda route: pending.append(route), times=1)
    page.reload(wait_until="commit")
    expect(page.locator("#shell")).to_be_visible()
    expect(dialog).to_be_hidden()
    assert len(pending) == 1
    pending.pop().continue_()
    expect(dialog).to_be_visible()
    expect(page).to_have_url(direct)
    page.keyboard.press("Escape")
    expect(page).to_have_url(origin + "/")
    expect(dialog).to_be_hidden()

    # An ordinary visit stays on Home. A new fragment works without a reload.
    page.reload()
    expect(page.locator("#shell")).to_have_attribute("data-view", "home")
    expect(dialog).to_be_hidden()
    check_power(page, direct, token)
    expect(dialog).to_be_visible()
    expect(page).to_have_url(direct)
    page.locator("#voice-close").click()
    expect(page).to_have_url(origin + "/")
    expect(dialog).to_be_hidden()
    polls.clear()


def check(browser, width):
    fixture = WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": width, "height": 700})
    origin = fixture.server.origin
    errors, writes, polls = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(7000)
    page.route(
        "**/*",
        lambda r: r.fallback() if r.request.url.startswith(origin + "/") else r.abort(),
    )
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [], "job": None}))
    page.route("**/api/model-load", lambda r: r.abort())

    # No browser voice engine or network service is used in this test.
    page.add_init_script("""(() => {
      window.heard = [];
      const synth = new EventTarget();
      synth.getVoices = () => [{lang:'en-US',localService:false}];
      synth.speak = item => heard.push([item.text, item.voice.localService]);
      synth.cancel = () => heard.push('stop');
      Object.defineProperty(window, 'speechSynthesis', {value:synth});
      window.SpeechSynthesisUtterance = class {constructor(text) {this.text = text;}};
    })()""")

    def watch(req):
        if req.url.startswith(origin + "/api/voice") or req.url == origin + "/api/approve":
            assert req.headers["authorization"] == "Bearer " + fixture.app.token
            if req.method == "POST":
                writes.append(req.post_data_json)
            else:
                polls.append(req.url)

    def dictate(text, key):
        req = Request(
            origin + voice.ASK,
            data=json.dumps({"text": text}).encode(),
            headers={"X-Jarvis-Voice": key, "Content-Type": "application/json"},
        )
        with urlopen(req, timeout=4) as response:
            assert response.headers.get_content_type() == "text/plain"
            return response.read().decode()

    original_ask = fixture.agent.ask

    def answer(prompt, conversation, approve, *, cancel, **kwargs):
        if kwargs.get("consult"):
            return original_ask(prompt, conversation, approve, cancel=cancel, **kwargs)
        if prompt == "Wait":
            cancel.wait(12)
            return "Stopped."
        if prompt in ("Type first", "Spoken", "Typed follow-up"):
            return "Answer " + prompt
        assert prompt == QUESTION
        allowed = approve(
            "write_file",
            {"path": "example.txt", "content": CONTENT},
            write_review=write_review.describe(3, b"old", CONTENT),
        )
        return "Allowed <img src=x>" if allowed else "Denied"

    page.on("request", watch)
    button = page.locator("#chat-voice")
    dialog = page.locator("#voice-dialog")
    key = page.locator("#voice-key")
    status = page.locator("#voice-status")
    siri = page.locator("#voice-key-status")
    setup = page.locator("#voice-setup > summary")
    entry = page.locator("#voice-input")
    submit = page.locator("#voice-send")
    hear = page.locator("#voice-hear")
    try:
        with (
            patch.object(voice, "phone_url", return_value=PHONE) as phone_url,
            patch.object(fixture.agent, "ask", side_effect=answer),
            patch.object(voice, "WAIT", 1),
            patch(
                "jarvis.codex_lead.ask", side_effect=AssertionError("Codex must stay offline")
            ) as send_codex,
        ):
            quick_launch(page, origin, fixture.app.token, polls)
            open_workspace(page, "chat")
            expect(button).to_be_in_viewport(ratio=1)
            expect(button).to_have_accessible_name("Voice")
            assert not polls
            phone_url.return_value = ""
            button.click()
            expect(dialog).to_have_accessible_name("Voice + text")
            expect(page.locator("#voice-controls")).to_be_hidden()
            expect(entry).to_be_in_viewport(ratio=1)
            expect(entry).to_have_accessible_name("Message JARVIS")
            expect(submit).to_be_disabled()
            entry.fill("Type first")
            entry.press("Enter")
            expect(page.locator("#voice-answer")).to_have_text("Answer Type first")
            expect(entry).to_have_value("")
            assert not voice.read_key(fixture.root)
            expect(hear).to_be_hidden()
            page.evaluate("""() => {
              speechSynthesis.getVoices = () => [
                {lang:'en-US',localService:false}, {lang:'en-US',localService:true}
              ];
              speechSynthesis.dispatchEvent(new Event("voiceschanged"));
            }""")
            assert page.evaluate("heard") == []
            hear.click()
            expect(hear).to_have_text("Stop reading")
            hear.click()
            assert page.evaluate("heard") == [["Answer Type first", True], "stop"]
            page.locator("#voice-new").click()
            expect(page.locator("#voice-reply")).to_contain_text("new chat")
            expect(page.locator("#voice-log")).to_be_hidden()
            entry.fill("Explain the example")
            page.locator("#voice-codex").click()
            expect(entry).to_have_value("Ask Codex Explain the example")
            expect(page.locator("#voice-codex-note")).to_be_visible()
            assert writes[-1] == {"text": "new chat"}
            submit.click()
            expect(status).to_have_text("Approval needed")
            codex_chat = fixture.app.voice.snapshot()["conversation_id"]
            send_codex.assert_not_called()
            assert writes[-1] == {"text": "Ask Codex Explain the example"}
            expect(page.locator("#voice-warning")).to_contain_text("Codex through ChatGPT")
            expect(page.locator("#voice-preview")).to_contain_text("Explain the example")
            expect(submit).to_be_disabled()
            dialog.get_by_role("button", name="Deny").click()
            expect(page.locator("#voice-answer")).to_contain_text("Nothing was sent")
            send_codex.assert_not_called()
            saved = fixture.db.transcript(codex_chat)["messages"]
            assert len(saved) == 2
            page.locator("#voice-new").click()
            expect(page.locator("#voice-log")).to_be_hidden()
            setup.click()
            expect(page.locator("#voice-offline")).to_be_visible()
            expect(page.locator("#voice-enable")).to_be_hidden()
            page.keyboard.press("Escape")
            expect(button).to_be_focused()
            phone_url.return_value = PHONE
            button.click()
            setup.click()
            expect(page.locator("#voice-url")).to_have_text(PHONE)
            expect(page.locator("#voice-guide")).to_contain_text("X-Jarvis-Voice")
            page.locator("#voice-enable").click()
            expect(siri).to_have_text("Voice enabled")
            expect(key).to_be_visible()
            # A Tailscale HTTP page has no Clipboard API. Never touch the system clipboard.
            page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
            page.locator("#voice-copy-key").click()
            expect(page.locator("#voice-copy-key-status")).to_contain_text("Selected")
            first = key.inner_text()
            assert page.evaluate("getSelection().toString()") == first
            assert first == voice.read_key(fixture.root)
            assert first not in page.evaluate("JSON.stringify([sessionStorage, localStorage])")
            assert first not in page.url
            page.evaluate("window.dispatchEvent(new Event('blur'))")
            expect(key).to_be_empty()
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(key).to_have_text(first)
            # Simulate returning after iOS has suspended the page for over 3 minutes.
            page.evaluate("""() => {
              const now = Date.now;
              Object.defineProperty(document, 'hidden', {configurable:true, value:true});
              document.dispatchEvent(new Event('visibilitychange'));
              Date.now = () => now() + 181000;
              delete document.hidden;
              document.dispatchEvent(new Event('visibilitychange'));
              Date.now = now;
              window.dispatchEvent(new Event('focus'));
            }""")
            expect(key).to_be_empty()
            assert voice.read_key(fixture.root) == first
            assert page.locator("#voice-body").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            page.keyboard.press("Escape")
            expect(key).to_be_empty()
            button.click()
            expect(siri).to_have_text("Voice enabled")
            expect(key).to_be_empty()
            setup.click()
            page.locator("#voice-rotate").click()
            page.locator("#voice-keep").click()
            assert writes[-1] == {"action": "enable"}
            page.locator("#voice-rotate").click()
            page.locator("#voice-replace").click()
            expect(key).to_be_visible()
            second = key.inner_text()
            assert second != first and second == voice.read_key(fixture.root)
            page.locator("#voice-hide").click()
            expect(key).to_be_empty()
            setup.click()
            assert dictate("Spoken", second) == "Answer Spoken"
            entry.fill("Typed follow-up")
            submit.click()
            expect(page.locator("#voice-history")).to_contain_text("Answer Spoken")
            expect(page.locator("#voice-answer")).to_have_text("Answer Typed follow-up")
            assert dictate("Spoken", second) == "Answer Spoken"
            expect(page.locator("#voice-history")).to_contain_text("Answer Typed follow-up")
            expect(page.locator("#voice-answer")).to_have_text("Answer Spoken")
            assert page.evaluate("heard") == [["Answer Type first", True], "stop"]
            for allow in (False, True):
                assert dictate("new chat", second).startswith("Ready")
                assert dictate(QUESTION, second) == voice.REVIEW
                expect(status).to_have_text("Approval needed")
                preview = page.locator("#voice-preview")
                expect(preview).to_contain_text(r"<script>alert(1)</script>\u202e")
                request = json.loads(preview.text_content())
                assert request["arguments"]["content"] == CONTENT
                assert request["write_review"]["truncated"]
                assert request["write_review"]["rows"][0]["text"] == "old"
                assert dialog.locator("img, script").count() == 0
                assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                approval = fixture.app.voice.snapshot()["approval"]
                assert not any(w.get("id") == approval["id"] for w in writes)
                dialog.get_by_role("button", name="Allow this action" if allow else "Deny").click()
                expect(status).to_have_text("Answer ready")
                expect(preview).to_be_empty()
                expect(page.locator("#voice-answer")).to_have_text(
                    "Allowed <img src=x>" if allow else "Denied"
                )
                assert dialog.locator("img, script").count() == 0
                assert writes[-1] == dict(id=approval["id"], digest=approval["digest"], allow=allow)
            assert dictate("Wait", second) == voice.BUSY
            expect(status).to_have_text("Working…")
            job = fixture.app.voice.snapshot()["id"]
            page.locator("#voice-cancel").click()
            expect(status).to_have_text("Request cancelled")
            assert writes[-1] == {"id": job}
            conversation = fixture.app.voice.snapshot()["conversation_id"]
            # Simulate the existing cross-tab deletion event with a GET in flight.
            page.evaluate("""() => {
              const original = window.fetch;
              window.fetch = async (...args) => {
                const response = await original(...args);
                if (args[0] !== '/api/voice') return response;
                window.fetch = original;
                const data = await response.text();
                return new Promise(resolve => {
                  window.releaseVoice = () => resolve(new Response(data));
                  document.body.dataset.held = 'snapshot';
                });
              };
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            expect(page.locator("body")).to_have_attribute("data-held", "snapshot")
            fixture.app.voice.deleted(conversation)
            page.evaluate(
                """id => {
              const sender = new BroadcastChannel('jarvis-chat-deleted');
              sender.postMessage(id);
              sender.close();
            }""",
                conversation,
            )
            expect(dialog).to_be_hidden()
            expect(page.locator("#voice-question")).to_be_empty()
            button.click()
            expect(siri).to_have_text("Voice enabled")
            page.evaluate("window.releaseVoice()")
            expect(page.locator("#voice-question")).to_be_empty()
            setup.click()
            page.locator("#voice-disable").click()
            expect(siri).to_have_text("Voice is off")
            assert not voice.read_key(fixture.root)
            expect(page.locator("#voice-question")).to_be_empty()
            page.locator("#voice-close").click()
            expect(dialog).to_be_hidden()

            # Simulate closing a slow POST before the UI receives the new secret.
            # Hold only the JS response, so the backend has really created the key.
            button.click()
            expect(siri).to_have_text("Voice is off")
            setup.click()
            page.evaluate("""() => {
              const original = window.fetch;
              window.fetch = async (...args) => {
                const response = await original(...args);
                if (args[0] !== '/api/voice/key') return response;
                window.fetch = original;
                return new Promise(resolve => {
                  window.finishWrite = () => resolve(response);
                  document.body.dataset.held = 'yes';
                });
              };
            }""")
            page.locator("#voice-enable").click()
            expect(page.locator("body")).to_have_attribute("data-held", "yes")
            page.locator("#voice-close").click()
            button.click()
            expect(siri).to_have_text("Voice enabled")
            setup.click()
            page.evaluate("window.finishWrite()")
            page.locator("#voice-rotate").click()
            expect(key).to_be_empty()
            page.locator("#voice-replace").click()
            expect(key).to_be_visible()
            # Suppress the reload to verify the lock itself clears the dialog.
            page.evaluate("document.getElementById('lock').onclick = null")
            page.locator("#lock").evaluate("el => el.click()")
            expect(dialog).to_be_hidden()
            expect(key).to_be_empty()
            expect(page.locator("#voice-url")).to_be_empty()
            assert fixture.db.transcript(codex_chat)["messages"] == saved
            send_codex.assert_not_called()
            assert not errors, errors
    finally:
        page.close()
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": cache}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width in (1366, 320):
            check(browser, width)
        browser.close()
    print(
        "Voice + text, setup, approvals, local playback controls and cancellation passed at both widths."
    )
