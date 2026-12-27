"""Exercise personal chat deletion using only a disposable owner server and fake data."""

import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from test_chat_paging import populate_history
from test_release import WebTests

from jarvis.projects import ProjectService

TARGET = "Cedar <img src=x> transcript"
REMAINING = "Keep this conversation"
DRAFT = "Unsent text stays in the editor"
DELETION = "/api/delete-conversation"


def start(context, fixture):
    page = context.new_page()
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    expect(page.locator("#shell")).to_be_visible()
    expect(page.locator("#home-dialog .home-row").filter(has_text=TARGET)).to_have_count(1)
    return page


def fits(page, selector):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.locator(selector).evaluate(
        """el => {
            const rect = el.getBoundingClientRect();
            return rect.left >= 0 && rect.right <= innerWidth + 1 &&
              rect.top >= 0 && rect.bottom <= innerHeight + 1;
        }"""
    ), selector


def open_dialog(page, name=TARGET):
    button = page.locator("#delete-chat")
    expect(button).to_be_enabled()
    fits(page, "#delete-chat")
    button.click()
    expect(page.locator("#delete-chat-name")).to_have_text(name)
    expect(page.locator("#delete-chat-dialog img")).to_have_count(0)
    expect(page.locator("#delete-chat-copy")).to_contain_text("entire transcript and reply ratings")
    expect(page.locator("#delete-chat-note")).to_contain_text("memories, files and backups")
    expect(page.locator("#delete-chat-cancel")).to_be_focused()
    fits(page, "#delete-chat-confirm")


def confirm(page, fixture, chat):
    snapshot = fixture.db.transcript(chat)
    with page.expect_response("**" + DELETION) as sent:
        page.locator("#delete-chat-confirm").click()
    response = sent.value
    assert response.request.post_data_json == {
        "id": chat,
        "updated_at": snapshot["updated_at"],
        "last_message_id": snapshot["messages"][-1]["id"] if snapshot["messages"] else 0,
        "confirm": True,
    }
    assert response.ok and response.json() == {"ok": True}, response.text()
    expect(page.locator("#delete-chat-dialog")).to_be_hidden()
    expect(page.locator("#delete-chat")).to_be_hidden()
    expect(page.locator("#messages .welcome")).to_be_visible()
    expect(page.locator("#notice")).to_have_text("Chat deleted.")
    assert page.evaluate("!state.transcript && !state.conversation && !pendingTurnSources")
    with fixture.assertRaisesRegex(ValueError, "not found"):
        fixture.db.transcript(chat)


def exercise(context, f, desktop):
    ps = ProjectService(f.db)
    project = ps.create("Autumn project")
    target = ps.new_conversation(project, TARGET)
    populate_history(f.db, target, count=84)
    f.db.rate_response(f.db.transcript(target)["messages"][3]["id"], "good")
    other = f.db.create_conversation(REMAINING)
    f.db.add_message(other, "user", "Keep me")
    empty = f.db.create_conversation("Blank")
    issues, deletes = [], []

    def guard(route):
        req = route.request
        if not req.url.startswith(f.server.origin + "/"):
            issues.append("Unexpected external request")
            return route.abort()
        if urlsplit(req.url).path == DELETION:
            assert req.method == "POST"
            assert req.headers.get("authorization") == "Bearer " + f.app.token
            deletes.append(req.post_data_json)
        route.continue_()

    context.set_default_timeout(7000)
    context.route("**/*", guard)
    context.on("page", lambda page: page.on("pageerror", lambda error: issues.append(str(error))))
    page = start(context, f)
    if not desktop:
        page.evaluate("""() => {
          for(const id of ['audit', 'evidence']) $(id).checkVisibility=undefined;
        }""")
    page.locator("#home-dialog .home-row").filter(has_text=TARGET).click()
    expect(page.locator("#messages .message")).to_have_count(80)
    page.locator("#prompt").fill(DRAFT)
    open_dialog(page)
    page.keyboard.press("Escape")
    expect(page.locator("#delete-chat-dialog")).to_be_hidden()
    open_dialog(page)
    page.locator("#delete-chat-cancel").click()
    expect(page.locator("#title")).to_have_text(TARGET)
    expect(page.locator("#prompt")).to_have_value(DRAFT)
    assert not deletes
    if desktop:
        page.locator("#transcript-older").click()
        expect(page.locator("#messages .message")).to_have_count(84)
        page.evaluate("setBusy(true)")
        expect(page.locator("#delete-chat")).to_be_disabled()
        page.evaluate("setBusy(false)")
        open_dialog(page)
        page.evaluate("newConversation()")
        expect(page.locator("#delete-chat-dialog")).to_be_hidden()
        expect(page.locator("#delete-chat")).to_be_hidden()
        assert not deletes
        expect(page.locator("#prompt")).to_have_value(DRAFT)
        page.locator("#conversation-query").fill("Cedar")
        page.locator("#conversation-query").press("Enter")
        expect(page.locator("#conversation-items button")).to_have_count(1)
        page.locator("#conversation-items button").click()
        # The draft belongs to the blank composer. Start a separate reply
        # here, then check that deletion still preserves this unsent text.
        expect(page.locator("#title")).to_have_text(TARGET)
        expect(page.locator("#prompt")).to_have_value("")
        page.locator("#prompt").fill(DRAFT)
        # A second tab appends a message after the confirmation opens.
        open_dialog(page)
        f.db.add_message(target, "user", "New message from the other tab")
        page.locator("#delete-chat-confirm").click()
        expect(page.locator("#delete-chat-error")).to_contain_text("changed")
        expect(page.locator("#delete-chat-confirm")).to_be_hidden()
        page.locator("#delete-chat-reload").click()
        expect(page.locator("#messages")).to_contain_text("New message from the other tab")
        assert len(deletes) == 1
        peer = start(context, f)
        peer.evaluate("selectWorkspace('projects')")
        peer.locator("#project-list button").first.click()
        peer.locator("#project-tab-chats").click()
        peer.locator(".project-chat-choice").click()
        expect(peer.locator("#title")).to_have_text(TARGET)
        peer.locator(".answer-evidence-button").first.click()
        expect(peer.locator("#answer-evidence-dialog")).to_be_visible()
        peer.evaluate("""() => {
          trainingExamples.append(document.createElement('details'));
          learningPreview={digest:'temporary'};
        }""")
        # Delay both the old sidebar and an open request that already read
        # the target. A late response cannot replace a different selection.
        late = start(context, f)
        late.locator("#home-dialog .home-row").filter(has_text=REMAINING).click()
        expect(late.locator("#title")).to_have_text(REMAINING)
        expect(late.locator("#conversation-items")).to_have_attribute("aria-busy", "false")
        late.evaluate(
            """id => {
          const prior=api, release=[];
          window.resumeFetches=()=>release.forEach(resolve=>resolve());
          api=async (...args)=>{
            const data=await prior(...args);
            if (args[0].startsWith('conversations') && release.length<2)
              await new Promise(resolve=>{
                release.push(resolve);
                if(release.length===2)document.body.dataset.paused='true';
              });
            return data;
          };
          window.delayed=Promise.all([openConversation(id),conversations()]);
        }""",
            target,
        )
        expect(late.locator("body")).to_have_attribute("data-paused", "true")
        expect(late.locator("#delete-chat")).to_be_disabled()
    open_dialog(page)
    confirm(page, f, target)
    expect(page.locator("#prompt")).to_have_value(DRAFT)
    expect(page.locator("#home-dialog")).not_to_contain_text(TARGET)
    expect(page.locator("#conversation-items")).not_to_contain_text(TARGET)
    expect(page.locator("#turn-sources")).to_be_empty()
    expect(page.locator("#delete-chat-name")).to_be_empty()
    assert f.db.transcript(other)["messages"][0]["content"] == "Keep me"
    if desktop:
        expect(page.locator("#conversation-items")).to_contain_text("No chats match")
        expect(peer.locator("#answer-evidence-dialog")).to_be_empty()
        expect(peer.locator("#title")).to_have_text("New conversation")
        expect(peer.locator(".project-chat-choice")).to_have_count(0)
        assert peer.evaluate("!learningPreview && !trainingExamples.childElementCount")
        expect(late.locator("#home-dialog")).not_to_contain_text(TARGET)
        late.evaluate("() => { resumeFetches(); return delayed; }")
        expect(late.locator("#title")).to_have_text(REMAINING)
        expect(late.locator("#conversation-items")).not_to_contain_text(TARGET)
        expect(late.locator("#messages")).to_contain_text("Keep me")
        page.locator("#conversation-query").fill("")
        page.locator("#conversation-query").press("Enter")
        page.locator(f'[data-conversation="{empty}"]').click()
        page.locator("#rename").click()
        page.fill("#rename-title", "Renamed blank")
        page.click('#rename-form button[type="submit"]')
        expect(page.locator("#title")).to_have_text("Renamed blank")
        open_dialog(page, "Renamed blank")
        confirm(page, f, empty)
    stored = page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    assert all(text not in stored for text in (TARGET, DRAFT, REMAINING))
    assert len(deletes) == (3 if desktop else 1), deletes
    assert not issues, issues
    assert not f.provider.received
    print("Personal chat deletion passed", page.viewport_size, flush=True)


def main():
    with (
        tempfile.TemporaryDirectory() as root,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        patch.dict(os.environ, HOME=root, JARVIS_QWEN4_HOME=str(Path(root) / "qwen")),
        ExitStack() as stack,
    ):
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch(f"jarvis.web.{service}.start"))
        for width, height in ((1366, 820), (390, 844), (320, 640)):
            f = WebTests()
            f.setUp()
            try:
                with browser.new_context(
                    viewport=dict(width=width, height=height), service_workers="block"
                ) as context:
                    exercise(context, f, desktop=width > 760)
            finally:
                f.tearDown()
                f.doCleanups()


if __name__ == "__main__":
    main()
