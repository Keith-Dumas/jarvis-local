"""Follow a build from local fallback to a reviewed edit with synthetic replies."""

import os
import re
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis.task_tools import coding_task


def check(page, f, narrow):
    errors, requests = [], []
    source = f.workspace / "example.py"
    original = """raise RuntimeError('never run <img src=x onerror=alert(1)>')"""
    local = dict(
        id="laptop",
        kind="local",
        label="Laptop",
        enabled=True,
        online=True,
        busy=False,
        model="Synthetic",
    )

    def monitor(r):
        if r.method == "POST":
            requests.append(r.url.split("/api/")[-1])

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", monitor)
    page.set_default_timeout(6500)
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [local], "job": None}))
    page.goto(f.server.origin + "/#token=" + f.app.token)
    page.locator("#home-build").click()
    editor = page.locator("#agent-prompt")
    expect(editor).to_be_focused()
    editor.fill("Build a Forge mod")
    expect(page.locator("#agent-build-here")).to_have_class(re.compile("suggest-build"))
    expect(page.locator("#agent-build-here")).to_be_in_viewport(ratio=1)
    editor.press("Control+Shift+Enter")
    expect(page.locator("#agent-builder")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#agent-builder")).to_have_count(0)
    page.locator("#agent-window-toggle").click()
    page.locator("#agent-my-builds").click()
    shelf = page.locator("#build-shelf")
    shelf.get_by_role("button", name="Build software").click()
    expect(page.locator("#agent-window")).to_be_hidden()
    expect(editor).to_be_focused()
    expect(editor).to_have_value("Build a Forge mod")
    source.write_text(original)
    open_workspace(page, "home")
    page.locator("#home-build").click()
    expect(page.locator("#agent-prompt")).to_have_value("Build a Forge mod")
    assert not requests
    if narrow:
        page.locator("#agent-window-toggle").click()
    editor.fill("Preserve this independent task")
    mode = page.locator("#agent-mode")
    mode.select_option("lead")
    page.locator("#agent-work-local").click()
    expect(mode).to_have_value("solo")
    expect(editor).to_have_value("Preserve this independent task")
    assert not requests
    if narrow:
        page.locator("#agent-my-builds").click()
    else:
        page.keyboard.press("Control+k")
        field = page.locator("#quick-dialog input")
        field.fill("My builds")
        field.press("Enter")
    card = shelf.locator("article").filter(has_text="example.py")
    preview = card.get_by_role("button", name="Preview source")
    preview.click()
    expect(shelf.locator(".shelf-lines")).to_have_text(original)
    expect(shelf.locator("img")).to_have_count(0)
    assert requests == ["builds/preview"]
    start = shelf.locator("#build-check-preview")
    start.click()
    shelf.get_by_role("button", name="Cancel").click()
    assert requests[-1] == "builds/check-plan" and "builds/check" not in requests
    if f.tools.sandbox.doctor()[0]:
        start.click()
        shelf.get_by_role("button", name="Approve check").click()
        expect(shelf.locator(".build-check-status")).to_contain_text("check passed", timeout=32000)
        assert requests.count("builds/check") == 1
        assert source.read_text() == original
    assert shelf.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    page.keyboard.press("Escape")
    if "builds/check" in requests:
        expect(card).to_contain_text("Syntax passed")
        shelf.get_by_role("button", name="Refresh", exact=True).click()
        expect(card).to_contain_text("Syntax passed")
    preview.click()
    next_step = shelf.get_by_role("button", name="Continue in chat")
    expect(next_step).to_be_visible()
    source.write_text("print(42)")
    next_step.click()
    shelf.get_by_role("button", name="Refresh My builds").click()
    preview.click()
    expect(shelf.locator(".shelf-meta")).not_to_contain_text("Syntax passed")
    prompt = page.locator("#prompt")
    prompt.evaluate("e=>e.value='already typing'")
    next_step.click()
    expect(shelf).to_contain_text("Chat already has a draft")
    expect(prompt).to_have_value("already typing")
    prompt.evaluate("e=>e.value=''")
    next_step.click()
    expect(shelf).to_have_count(0)
    expect(prompt).to_be_focused()
    draft = prompt.input_value()
    assert draft.startswith("/build ") and '"example.py"' in draft
    assert "print(42)" not in draft and "RuntimeError" not in draft
    change = "Change the output to 84. Don't change any other files."
    parsed = coding_task(draft + change, {"read_file", "write_file", "run_command"}, {"python3"})
    assert parsed.target == "example.py"
    assert parsed.names == {"read_file", "write_file"}
    page.locator("#send").click()
    expect(page.locator("#notice")).to_contain_text("Describe the change")
    expect(prompt).to_have_value(draft)
    expect(prompt).to_be_focused()
    expect(editor).to_have_value("Preserve this independent task")
    assert requests.count("builds/confirm") == 3 and requests.count("builds/preview") == 3
    assert not set(requests) - {
        "builds/preview",
        "builds/confirm",
        "builds/check-plan",
        "builds/check",
    }, requests
    assert not errors, errors
    assert not f.app.approvals.pending and not f.provider.received
    revised = "print(84)"
    calls = [
        {"name": "read_file", "arguments": {"path": "example.py"}},
        {
            "name": "write_file",
            "arguments": {"path": "example.py", "content": revised, "overwrite": True},
        },
    ]
    tools_shown = []

    def answer(model, messages, tools=None, cancel=None):
        tools_shown.append({tool["function"]["name"] for tool in tools or []})
        message = (
            {"tool_calls": [{"function": calls.pop(0)}]}
            if calls
            else {"content": "Edited the print statement."}
        )
        yield {"message": message, "done": True}

    with patch.object(f.provider, "chat_stream", side_effect=answer):
        page.keyboard.insert_text(change)
        page.locator("#send").click()
        box = page.locator("#write-review")
        expect(box.locator(".wr-line.wr-delete")).to_contain_text("print(42)")
        expect(box.locator(".wr-line.wr-add")).to_contain_text(revised)
        assert source.read_text() == "print(42)"
        if narrow:
            source.write_text("print('local edit')")
        page.locator("#allow").click()
        expect(box).to_have_count(0)
        expect(page.locator("#send")).to_be_enabled()
        assert not calls and tools_shown[0] == parsed.names
        assert source.read_text() == ("print('local edit')" if narrow else revised)
        assert requests.count("chat") == 1 and "agents/run" not in requests
        if not narrow:
            expect(page.locator("#messages")).to_contain_text("Saved in")
        expect(editor).to_have_value("Preserve this independent task")
        assert not errors, errors

    # A remaining parent dialog used to swallow these handoffs.
    open_workspace(page, "agents")
    for folder, name, action, title in [
        ("Dusk-Grove-1234abcd", "Grove.obj", "Export 3D model", "Export 3D model"),
        ("Mod-demo-1234abcd", "PrivateMod.java", "Edit mod", "Minecraft mods"),
    ]:
        project = f.workspace / folder
        project.mkdir()
        (project / name).touch()
        page.locator("#agent-window-toggle").click()
        page.locator("#agent-my-builds").click()
        button = shelf.get_by_role("button", name=action)
        if name == "PrivateMod.java":
            with page.expect_request("**/api/desktop/mod-read") as read:
                button.click()
            assert read.value.post_data_json == {"folder": folder}
        else:
            button.click()
        expect(page.locator("#agent-window")).to_be_hidden()
        expect(page.locator("#hub-title")).to_have_text(title)
        expect(page.locator("#desktop-hub")).to_be_visible()
        if name == "Grove.obj":
            expect(page.locator("#desktop-hub")).to_contain_text(folder)
        page.locator("#hub-close").click()
        expect(editor).to_have_value("Preserve this independent task")
    assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        browser = p.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            f = test_release.WebTests()
            f.setUp()
            page = browser.new_page(viewport=dict(width=width, height=height))
            try:
                check(page, f, narrow=width < 600)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print(
        "Check, fallback and reviewed edits tested on desktop and mobile in temporary workspaces."
    )


if __name__ == "__main__":
    main()
