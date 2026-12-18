"""Check the Home shortcuts with disposable records and a mocked desktop launcher."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_agents_ui import LOCAL, REMOTE, RUNTIME
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def exercise(page, server, launch):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(5000)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    roster = dict(agents=[LOCAL, REMOTE], installed=False, job=None, download=None)
    page.route("**/api/agents", lambda r: r.fulfill(json=roster))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    output = os.getenv("JARVIS_PREVIEW_DIR")
    for width in (320, 390, 1280):
        page.set_viewport_size({"width": width, "height": 856})
        assert page.locator(".home-launch").evaluate("el => el.scrollWidth <= el.clientWidth+1")
        if output:
            page.screenshot(path=str(Path(output) / f"home-{width}.png"))
    page.locator("#home-go-agents").click()
    panel = page.locator("#agent-panel")
    panel.locator(".agent-picks button").last.click()
    expect(page.locator("#agent-mode")).to_have_value("delegate")
    expect(page.locator("#agent-recipients")).to_contain_text("Only Worker1")
    panel.get_by_text("Try an example", exact=True).click()
    expect(page.locator("#agent-prompt")).to_have_value(
        "Suggest three tests for a function that returns the first item in a list. Include the empty list."
    )
    expect(page.locator("#agent-stage")).to_be_empty()
    expect(page.locator("#agent-panel input[type=checkbox]").first).not_to_be_checked()
    if output:
        page.screenshot(path=str(Path(output) / "agents.png"))
    panel.get_by_text("iPhone setup", exact=True).click()
    page.locator("#phone-transport").select_option("usb")
    expect(page.locator("#phone-link")).to_contain_text("Cable connected")
    page.locator("#phone-recheck").click()
    expect(page.locator("#phone-link")).to_contain_text("480 Mbps")
    page.go_back()
    expect(panel).to_be_visible()
    expect(page.locator("#agent-recipients")).to_contain_text("Only Worker1")
    page.go_forward()
    expect(page.locator("#phone-panel")).to_be_visible()
    for name, dest in (
        ("phone", "phone-panel"),
        ("inbox", "imports"),
        ("learning", "learning-view"),
        ("activity", "settings-section-tokens"),
    ):
        page.locator("#open-home").click()
        page.locator("#home-go-" + name).click()
        expect(page.locator("#" + dest)).to_be_visible()
    page.keyboard.press("Control+k")
    page.locator("#quick-dialog input").fill("worker1")
    page.keyboard.press("Enter")
    expect(page.locator("#agent-prompt")).to_be_focused()
    page.locator("#open-home").click()
    launch.assert_not_called()
    endpoint = server.origin + "/api/mira/open"

    def post(token, body, origin):
        return page.request.post(
            endpoint, data=body, headers={"Authorization": "Bearer " + token, "Origin": origin}
        ).status

    for key in (server.app.agent_token, server.app.companion_token or "", "invalid"):
        assert post(key, {}, server.origin) == 403
    assert post(server.app.token, {}, "https://example.org") == 403
    assert post(server.app.token, {"command": "ignored"}, server.origin) == 400
    launch.assert_not_called()
    page.locator("#home-go-voice").click()
    expect(page.locator(".launch-note")).to_contain_text("Look for Mira")
    launch.assert_called_once_with(server.app.agent.settings.home)
    assert post(server.app.token, {}, server.origin) == 400
    assert launch.call_count == 1
    assert not errors, errors


def main():
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(
            os.environ, {"JARVIS_QWEN4_HOME": tmp + "/qwen", "JARVIS_MODEL_LAB_HOME": tmp + "/lab"}
        ),
    ):
        app = fixture(Path(tmp))
        with (
            LocalServer(("127.0.0.1", 0), app) as server,
            patch("jarvis.web.open_mira") as launch,
            patch(
                "jarvis.phone_agent.iphone_usb_snapshot",
                return_value={"state": "observed", "links_mbps": [480]},
            ),
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        exercise(browser.new_page(reduced_motion="reduce"), server, launch)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(2)
    print("Verified Home, device selection, USB status, history, and Mira launch permissions.")


if __name__ == "__main__":
    main()
