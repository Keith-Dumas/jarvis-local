"""Notebook smoke test with disposable storage and simulated laptop answers."""

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis import task_notebook


def check(page, f, narrow):
    errors, posts, reads = [], [], []
    prompt = "Write a list of tests for a fictional app. <img src=x onerror=alert(1)>"
    result = "Try zero and a negative number. <img src=x onerror=alert(2)>"
    local = dict(
        id="laptop",
        kind="local",
        label="Laptop",
        enabled=True,
        online=True,
        busy=False,
        model="Synthetic",
    )
    remote = dict(
        id="helper",
        kind="ssh",
        label="Studio PC",
        enabled=True,
        online=True,
        busy=False,
        model="Test peer",
        capabilities=["coding", "review"],
    )
    job = dict(
        id="fake1",
        mode="solo",
        answer=result,
        requests=[],
        results=[],
        status="done",
        stage="",
        elapsed_s=2,
    )

    def route(r):
        req = r.request
        if req.method == "POST":
            assert req.url.endswith("/run"), req.url
            posts.append(req.post_data_json)
            r.fulfill(json={"id": job["id"]})
        elif req.url.endswith("/agents"):
            r.fulfill(json={"agents": [local, remote], "job": job if posts else None})
        else:
            r.fulfill(json=job)

    def monitor(req):
        if "/api/task-notebook" in req.url:
            reads.append((req.method, req.url))
        elif req.method == "POST" and "/api/agents" not in req.url:
            errors.append(req.url)

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", monitor)
    page.set_default_timeout(5000)
    page.route("**/api/agents**", route)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "agents")
    if narrow:
        page.locator("#agent-window-toggle").click()
    panel = page.locator("#agent-panel")
    text = panel.locator("#agent-prompt")
    mode = panel.locator("#agent-mode")
    save = panel.locator("#agent-save-task")
    browse = panel.locator("#agent-saved-tasks")
    dialog = page.locator("#task-notebook")
    disk = f.root / task_notebook.FILE
    expect(save).to_be_disabled()
    assert not disk.exists() and not reads
    text.fill(prompt)
    panel.get_by_role("button", name="Run task", exact=True).click()
    expect(panel.locator(".agent-final")).to_have_text(result)
    panel.locator("#agent-view-answer").click()
    expect(panel.locator(".agent-final")).to_be_focused()
    expect(panel.locator(".agent-final")).to_be_in_viewport()
    assert not disk.exists() and not reads
    save.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("checkbox")).not_to_be_checked()
    dialog.get_by_role("checkbox").check()
    title = dialog.locator("#agent-task-title")
    title.fill("password=123")
    submit = dialog.get_by_role("button", name="Save on laptop")
    submit.click()
    expect(dialog).to_contain_text("Remove possible credentials")
    assert not disk.exists()
    title.fill("Regression <img> ☃")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    submit.click()
    expect(dialog).to_contain_text("Saved on this laptop")
    dialog.get_by_role("button", name="Done").click()
    expect(dialog).to_have_count(0)
    rows = json.loads(disk.read_text())["items"]
    assert len(rows) == 1 and rows[0]["answer"] == result
    assert not any(x[0] == "GET" for x in reads)
    assert prompt not in page.evaluate("JSON.stringify(localStorage)")
    assert result not in page.evaluate("JSON.stringify(sessionStorage)")
    text.fill("Keep this newer draft")
    mode.select_option("review")
    panel.get_by_role("checkbox", name="Include Studio PC").check()
    tools = panel.get_by_role("checkbox", name="Allow agents")
    tools.check()
    browse.click()
    expect(dialog.locator("article")).to_have_count(1)
    search = dialog.get_by_role("searchbox")
    search.fill("no match")
    expect(dialog).to_contain_text("No matching tasks")
    search.fill("negAtive number")
    expect(dialog.locator("article")).to_have_count(1)
    expect(dialog.locator("img")).to_have_count(0)
    dialog.get_by_text("Saved answer", exact=True).click()
    expect(dialog).to_contain_text(result)
    select = dialog.get_by_role("button", name="Select request text")
    expect(select).to_be_hidden()
    dialog.get_by_text("Full task", exact=True).click()
    expect(dialog).to_contain_text("only your own instructions into an empty Agents editor")
    page.evaluate("""() => {
        window.clipboardWrites = 0;
        const written = () => { window.clipboardWrites++; };
        Object.defineProperty(navigator, 'clipboard', {value:{write:written, writeText:written}});
        document.addEventListener('copy', written);
    }""")
    select.click()
    expect(dialog).to_contain_text("Request selected")
    assert page.evaluate("window.getSelection().toString()") == prompt
    assert page.evaluate("window.clipboardWrites") == 0
    expect(text).to_have_value("Keep this newer draft")
    expect(mode).to_have_value("review")
    expect(tools).to_be_checked()
    assert len(posts) == 1
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
    page.once("dialog", lambda d: d.dismiss())
    dialog.get_by_role("button", name="Restore draft").click()
    expect(text).to_have_value("Keep this newer draft")
    expect(tools).to_be_checked()
    page.once("dialog", lambda d: d.accept())
    dialog.get_by_role("button", name="Restore draft").click()
    expect(dialog).to_have_count(0)
    expect(text).to_have_value(prompt)
    expect(text).to_be_focused()
    expect(mode).to_have_value("solo")
    expect(panel.locator('input[aria-describedby="agent-tool-hint"]')).not_to_be_checked()
    expect(panel.locator("#agent-roster input:checked")).to_have_count(0)
    expect(panel.locator("#agent-build-chat")).to_be_disabled()
    expect(panel.locator("#agent-build-here")).to_be_disabled()
    expect(panel.locator("#agent-build-review")).to_be_hidden()
    expect(panel).to_contain_text("Saved task restored")
    text.press("End")
    text.press("Space")
    expect(panel.locator("#agent-build-chat")).to_be_disabled()
    expect(panel.locator("#agent-build-here")).to_be_disabled()
    text.press("Backspace")
    assert len(posts) == 1
    browse.click()
    page.once("dialog", lambda d: d.dismiss())
    dialog.get_by_role("button", name="Delete").click()
    expect(dialog.locator("article")).to_have_count(1)
    page.once("dialog", lambda d: d.accept())
    dialog.get_by_role("button", name="Delete").click()
    expect(dialog).to_contain_text("Task deleted")
    expect(dialog.locator("article")).to_have_count(0)
    assert json.loads(disk.read_text())["items"] == []
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(browse).to_be_focused()
    expect(text).to_have_value(prompt)
    text.clear()
    text.fill("Write a small unit converter.")
    expect(panel.locator("#agent-build-chat")).to_be_enabled()
    expect(panel.locator("#agent-build-here")).to_be_enabled()
    assert len(posts) == 1 and not errors, (posts, errors)
    assert not f.app.approvals.pending and not f.provider.received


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
    print("Saved tasks tested on desktop and mobile in temporary workspaces.")


if __name__ == "__main__":
    main()
