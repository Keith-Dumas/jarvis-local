"""Synthetic peer chat checks. No SSH, live model, personal storage or real server."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis.prompt_studio import transcript


def check(page, f):
    errors, calls, chats, cancels = [], [], [], []
    reply = "Reply from test PC <img src=x onerror=alert(1)>"
    ready = {
        "id": "peer",
        "label": "Test PC",
        "model": "Synthetic 9B",
        "enabled": True,
        "online": True,
        "revision": "rev-1",
        "busy": False,
        "reason": "",
    }
    reserved = dict(
        ready, enabled=False, reason="Mining only. Disable dedicated Compute mode first."
    )
    roster = {"devices": [reserved], "paused": False}
    result = {"status": "done", "answer": reply, "tokens_per_second": 17.82}

    def intercept(route):
        req = route.request
        action = req.url.rsplit("/", 1)[-1]
        assert req.method == "POST" and req.headers["authorization"] == "Bearer " + f.app.token
        body = req.post_data_json
        calls.append(action)
        if action == "devices":
            assert body == {}
            route.fulfill(json=roster)
        elif action == "chat":
            assert set(body) == {"device", "revision", "messages"}
            assert body["device"] == "peer" and body["revision"] == "rev-1"
            transcript(body["messages"])
            chats.append(body["messages"])
            route.fulfill(json={"id": str(len(chats))})
        elif action == "status":
            assert set(body) == {"id"}
            route.fulfill(json=result)
        elif action == "cancel":
            cancels.append(body["id"])
            route.fulfill(json={"status": "cancelled"})
        else:
            errors.append(action)
            route.abort()

    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/prompt-studio/**", intercept)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "chat")
    expect(page.locator('script[src="/remote_chat.js"]')).to_have_count(1)
    expect(page.locator('link[href="/remote_chat.css"]')).to_have_count(1)
    assert not calls
    page.locator("#prompt").fill("Keep this laptop draft private.")
    launch = page.locator("#open-remote-chat")
    page.locator("#open-model-chat").click()
    launch.click()
    panel = page.locator("#remote-chat")
    send = panel.locator("#remote-send")
    pc = panel.locator("#remote-device")
    text = panel.locator("#remote-input")
    refresh = panel.locator("#remote-refresh")
    expect(panel).to_contain_text("Switch to AI → Confirm AI")
    expect(send).to_be_disabled()
    panel.locator("#remote-compute").click()
    expect(panel).to_have_count(0)
    from_compute = page.locator("#compute-remote-chat")
    expect(from_compute).to_be_visible()
    roster.update(devices=[], paused=True)
    from_compute.click()
    expect(panel).to_contain_text("Remote access is paused")
    roster.update(
        devices=[dict(ready, online=False, reason="PC offline"), dict(ready, id="local")],
        paused=False,
    )
    refresh.click()
    expect(panel).to_contain_text("PC offline")
    expect(pc.locator("option")).to_have_count(1)
    roster["devices"] = [dict(ready, busy=True)]
    refresh.click()
    expect(panel).to_contain_text("PC is busy")
    text.fill("Stay here")
    expect(send).to_be_disabled()
    roster["devices"] = [ready, dict(ready, id="another", label="Second PC")]
    refresh.click()
    expect(panel).to_contain_text("Ready")
    expect(text).to_have_value("Stay here")
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    text.fill("Only the remote draft.")
    text.press("Enter")
    expect(panel.locator(".rc-assistant")).to_contain_text(reply)
    expect(panel).to_contain_text("17.8 tok/s")
    expect(pc).to_be_disabled()
    assert not panel.locator("img").count()
    assert chats == [[{"role": "user", "content": "Only the remote draft."}]]
    assert not page.evaluate(
        "JSON.stringify([localStorage,sessionStorage]).includes('Only the remote draft.')"
    )
    for n in range(1, 7):
        text.fill("Next " + str(n))
        send.click()
        expect(panel.locator(".rc-assistant")).to_have_count(n + 1)
    assert len(chats[-1]) == 11 and chats[-1][0]["content"] == "Next 1"
    text.fill("x" * 8000)
    expect(panel.locator("#remote-context")).to_contain_text("omitted")
    send.click()
    expect(panel.locator(".rc-assistant")).to_have_count(8)
    assert chats[-1] == [{"role": "user", "content": "x" * 8000}]
    assert panel.locator("#remote-log").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    roster["devices"] = [dict(ready, revision="rev-2")]
    refresh.click()
    expect(panel).to_contain_text("selected PC changed")
    text.fill("Must not send")
    expect(send).to_be_disabled()
    panel.locator("#remote-clear").click()
    expect(text).to_have_value("")
    expect(panel.locator(".rc-turn")).to_have_count(0)
    roster["devices"] = [ready]
    refresh.click()
    expect(panel).to_contain_text("Ready")
    result.update(status="error", message="Unavailable <script>test</script>")
    text.fill("Test failure")
    send.click()
    expect(panel).to_contain_text("Unavailable <script>test</script>")
    expect(text).to_have_value("Test failure")
    assert not panel.locator("script").count()
    result.update(status="running")
    send.click()
    expect(panel.locator("#remote-stop")).to_be_visible()
    panel.locator("#remote-stop").click()
    expect(text).to_have_value("Test failure")
    text.fill("Pending close")
    send.click()
    expect(panel.locator("#remote-stop")).to_be_visible()
    page.keyboard.press("Escape")
    expect(panel).to_have_count(0)
    expect(from_compute).to_be_focused()
    open_workspace(page, "chat")
    expect(page.locator("#prompt")).to_have_value("Keep this laptop draft private.")
    page.locator("#open-model-chat").click()
    launch.click()
    expect(text).to_have_value("")
    expect(panel.locator(".rc-turn")).to_have_count(0)
    expect(panel).to_contain_text("Ready")
    text.fill("Cancel this on lock")
    send.click()
    expect(panel.locator("#remote-stop")).to_be_visible()
    page.wait_for_timeout(250)
    assert cancels == ["10", "11"], cancels
    page.evaluate("document.getElementById('lock').click()")
    expect(page.locator("#login")).to_be_visible()
    expect(panel).to_have_count(0)
    page.wait_for_timeout(300)
    assert cancels == ["10", "11", "12"], cancels
    assert not errors and not f.provider.received and not f.app.approvals.pending, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("No worker I/O")),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width, height in [(1366, 850), (320, 640)]:
            f = test_release.WebTests()
            f.setUp()
            page = browser.new_page(viewport={"width": width, "height": height})
            try:
                check(page, f)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Remote chat passed for desktop and mobile with simulated PCs and isolated storage.")


if __name__ == "__main__":
    main()
