"""Start fresh after selecting a saved chat. Use disposable data and local fake replies."""

import argparse
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from browser_smoke import new_chat, open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis.projects import ProjectService


def exercise(page, f, width):
    previous = f.db.create_conversation("Earlier chat " + "a" * 85)
    f.db.add_message(previous, "user", "Do not append to this conversation.")
    service = ProjectService(f.db)
    project = service.create("Elm")
    scoped = service.new_conversation(project, "Elm plan")
    f.db.add_message(scoped, "user", "Project details")
    old_text = "Draft only. Keep this with the earlier chat."
    posted, errors = [], []
    answer = "Here is your new conversation."

    def fixed_reply(*args, **kwargs):
        yield {"message": {"content": answer}, "done": True}

    f.provider.chat_stream = fixed_reply
    originals = {i: f.db.transcript(i) for i in (previous, scoped)}

    def press(button):
        if width < 760:
            button.tap()
        else:
            button.click()

    page.on("pageerror", lambda error: errors.append(str(error)))

    def guard(route):
        request = route.request
        if not request.url.startswith(f.server.origin + "/"):
            errors.append("unexpected outbound request")
            return route.abort()
        if request.url.endswith("/api/chat") and request.method == "POST":
            posted.append(request.post_data_json)
        route.continue_()

    page.route("**/*", guard)
    page.set_default_timeout(8000)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    fresh = page.get_by_role("button", name="New chat", exact=True)
    editor = page.locator("#prompt")
    restore = page.get_by_role("button", name="Restore draft", exact=True)

    def select(ident):
        if not page.locator("#sidebar").is_visible():
            press(page.locator("#menu"))
        press(page.locator(f'#conversation-items [data-conversation="{ident}"]'))
        expect(page.locator("#title")).to_have_text(f.db.transcript(ident)["title"])
        expect(page.locator("#delete-chat")).to_be_enabled()
        expect(fresh).to_be_in_viewport(ratio=0.95)
        assert page.locator(".topbar").evaluate("e=>e.scrollWidth<=e.clientWidth+1")

    def blank():
        expect(page.locator("#title")).to_have_text("New conversation")
        expect(page.locator("#messages .message")).to_have_count(0)
        expect(page.locator("#messages .welcome")).to_be_visible()
        expect(page.locator("#conversation-items .selected")).to_have_count(0)
        expect(editor).to_have_value("")
        expect(editor).to_be_focused()
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#chat-web-preview")).to_be_hidden()
        expect(page.locator("#messages [data-prompt]").first).to_be_enabled()
        expect(page.locator(".topbar .subtitle")).to_be_empty()

    page.locator("#home-open-chat").click()
    select(previous)
    editor.fill(old_text)
    select(scoped)
    expect(editor).to_have_value("")
    editor.fill("Only for Elm")
    select(previous)
    expect(editor).to_have_value(old_text)
    select(scoped)
    expect(editor).to_have_value("Only for Elm")
    editor.clear()
    select(previous)
    expect(editor).to_have_value(old_text)
    press(fresh)
    blank()
    expect(restore).to_be_in_viewport(ratio=0.95)
    assert old_text not in page.evaluate("JSON.stringify([sessionStorage,localStorage])")
    press(restore)
    expect(editor).to_have_value(old_text)
    expect(page.locator("#messages")).to_contain_text("Do not append")
    new_chat(page)
    blank()
    editor.fill("Unsent personal message")
    select(scoped)
    expect(editor).to_have_value("")
    press(fresh)
    blank()
    press(restore)
    expect(editor).to_have_value("Unsent personal message")
    expect(page.locator("#title")).to_have_text("New conversation")
    editor.clear()
    select(scoped)
    expect(page.locator(".topbar .subtitle")).to_contain_text("Elm")
    editor.fill("Do this in the project only")
    open_workspace(page, "home")
    page.locator("#home-open-chat").click()
    blank()
    press(restore)
    expect(editor).to_have_value("Do this in the project only")
    expect(page.locator(".topbar .subtitle")).to_contain_text("Elm")
    press(fresh)
    blank()
    assert not posted
    editor.fill("hello")
    if width < 760:
        press(page.locator("#send"))
    else:
        editor.press("Enter")
    expect(page.locator("#messages .message.assistant")).to_contain_text(answer)
    expect(page.locator("#send")).to_be_enabled(timeout=15000)
    assert len(posted) == 1 and posted[0]["conversation_id"] is None
    assert not posted[0].get("project_id") and posted[0]["prompt"] == "hello"
    selected = page.locator("#conversation-items button.selected")
    expect(selected).to_have_count(1)
    created = int(selected.get_attribute("data-conversation"))
    assert created not in originals
    saved = f.db.transcript(created, include_project=True)
    assert saved["project"] is None
    assert [(msg["role"], msg["content"]) for msg in saved["messages"]] == [
        ("user", "hello"),
        ("assistant", answer),
    ]
    assert [turn["status"] for turn in saved["turns"]] == ["complete"]
    press(fresh)
    blank()
    expect(restore).to_have_count(0)
    page.reload()
    expect(page.locator("#home-dialog")).to_be_visible()
    press(page.locator("#home-dialog").get_by_role("button", name=saved["title"], exact=True))
    expect(page.locator("#messages .message.user")).to_contain_text("hello")
    expect(page.locator("#messages .message.assistant")).to_contain_text(answer)
    expect(selected).to_have_attribute("data-conversation", str(created))
    select(previous)
    expect(editor).to_have_value("")
    expect(page.locator("#messages")).not_to_contain_text(answer)
    assert len(posted) == 1
    assert originals == {i: f.db.transcript(i) for i in originals}
    assert not errors, errors
    print("New Personal Chat and saved history passed", width, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory() as root,
        sync_playwright() as pw,
        getattr(pw, args.browser).launch() as browser,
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
        for width, height in [(1366, 768), (390, 844), (320, 640), (568, 320), (840, 700)]:
            f = WebTests()
            f.setUp()
            try:
                with browser.new_page(
                    viewport=dict(width=width, height=height),
                    has_touch=width < 760,
                    reduced_motion="reduce" if width == 320 else "no-preference",
                ) as page:
                    exercise(page, f, width)
            finally:
                f.tearDown()
                f.doCleanups()


if __name__ == "__main__":
    main()
