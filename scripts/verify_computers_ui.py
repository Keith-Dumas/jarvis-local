"""Exercise PC setup and the Agents roster on a disposable local browser fixture."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_operations_ui import Provider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import LocalServer, WebApp

ISSUE = "A PC registration is missing its key. Finish setup with the worker kit."
CHANGED = "PC registration changed or is unavailable. Refresh the list and try again."
SECRET = "synthetic-private-key-canary"


def exercise(page, app, server):
    actions, errors = [], []
    retired = False
    pc = dict(
        id="worker1",
        label="Test PC <img src=x>",
        model="Qwen3.5 9B Q4",
        state="paused",
        expires_at="2099-01-01T00:00:00Z",
        revision="a" * 64,
    )
    expired = dict(
        pc,
        id="oldpc",
        label="Retired PC",
        state="expired",
        expires_at="2020-01-01T00:00:00Z",
        revision="f" * 64,
    )

    def agents(route):
        request = route.request
        assert request.headers["authorization"] == "Bearer " + app.token
        path = request.url.removeprefix(server.origin)
        enabled = pc["state"] == "enabled"
        if path == "/api/agents":
            assert request.method == "GET"
            local = dict(id="local", label="Laptop", kind="local", enabled=True, online=True)
            worker = dict(
                id=pc["id"],
                label=pc["label"],
                kind="ssh",
                model=pc["model"],
                enabled=enabled,
                online=enabled,
                busy=False,
                expires_at=pc["expires_at"],
                capabilities=["review", "coding"] if enabled else [],
            )
            route.fulfill(json=dict(agents=[local, worker], job=None))
            return
        assert path == "/api/agents/inventory"
        if request.method == "GET":
            if retired:
                route.fulfill(json=dict(limit=8, pcs=[], issues=[]))
                return
            # The real API omits keys. An unexpected property must never reach the view.
            rows = [dict(pc, key=SECRET), expired]
            route.fulfill(json=dict(limit=8, pcs=rows, issues=[ISSUE]))
            return
        assert request.method == "POST"
        body = request.post_data_json
        action = body["action"]
        assert action == ("check", "enable", "disable", "enable")[len(actions)]
        assert body == dict(agent=pc["id"], action=action, revision=pc["revision"])
        actions.append(action)
        if len(actions) == 4:
            # Simulate a key rotation between display and click. Do not retry.
            pc.update(label="Replacement PC", revision="d" * 64)
            route.fulfill(status=400, json={"error": CHANGED})
            return
        if action == "enable":
            pc.update(state="enabled", revision="b" * 64)
            message = "PC verified and enabled."
        elif action == "disable":
            pc.update(state="paused", revision="c" * 64)
            message = "PC paused."
        else:
            message = "PC verified. Still paused."
        online = action != "disable"
        route.fulfill(
            json=dict(
                ok=True,
                agent=pc["id"],
                enabled=pc["state"] == "enabled",
                online=online,
                capabilities=["review", "coding"] if online else [],
                message=message,
            )
        )

    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/agents**", agents)
    page.goto(server.origin + "/#token=" + app.token)
    expect(page.locator("#shell")).to_be_visible()
    panel = page.locator("#settings-section-computers")
    check = panel.locator("#check-computer-worker1")
    enable = panel.locator("#enable-computer-worker1")
    pause = panel.locator("#pause-computer-worker1")
    pick = page.locator('#agent-panel .agent-picks [data-device="worker1"]')

    def computers():
        page.evaluate("selectWorkspaceSection('settings','computers')")
        expect(panel).to_be_visible()
        expect(page.locator("#settings-tab-computers")).to_have_attribute("aria-selected", "true")
        expect(panel).to_contain_text(pc["label"])
        expect(panel).to_contain_text(pc["model"])
        expect(panel).to_contain_text(ISSUE)
        old = panel.locator('[data-state="expired"]')
        expect(old).to_contain_text("Retired PC")
        expect(old).to_contain_text("Renew")
        expect(old.locator("button")).to_have_count(0)
        expect(panel.locator("img")).to_have_count(0)
        for box in (panel, page.locator("#workspace-view")):
            assert box.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), page.viewport_size

    computers()
    expect(check).to_be_enabled()
    assert not actions
    check.click()
    expect(panel).to_contain_text("Still paused")
    expect(enable).to_be_enabled()
    assert actions == ["check"]
    enable.click()
    expect(pause).to_be_enabled()
    assert actions == ["check", "enable"]

    panel.locator("#computers-agents").click()
    expect(pick).to_be_visible()
    expect(page.locator("#agent-prompt")).to_have_value("")
    computers()
    pause.click()
    expect(panel).to_contain_text("PC paused.")
    expect(check).to_be_enabled()
    page.evaluate("selectWorkspace('agents')")
    expect(page.locator("#agent-panel")).to_contain_text(pc["label"])
    expect(pick).to_have_count(0)
    assert actions == ["check", "enable", "disable"]
    assert SECRET not in page.content()
    computers()
    enable.click()
    expect(panel.locator("#computer-status")).to_contain_text(CHANGED)
    expect(panel.locator('[data-state="paused"]')).to_contain_text("Replacement PC")
    expect(pause).to_have_count(0)
    retired = True
    panel.locator("#refresh-computers").click()
    expect(panel).to_contain_text("No PCs registered")
    expect(panel.locator("#computer-setup ol")).to_be_visible()
    expect(check).to_have_count(0)
    panel.locator("#computers-phone").click()
    expect(page.locator("#settings-section-phone")).to_be_visible()
    assert actions == ["check", "enable", "disable", "enable"]
    assert SECRET not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    assert not errors, errors


def main():
    with (
        tempfile.TemporaryDirectory() as temp,
        patch.dict(
            os.environ,
            {"JARVIS_QWEN4_HOME": temp + "/qwen", "JARVIS_MODEL_LAB_HOME": temp + "/lab"},
        ),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("Unexpected worker I/O")),
    ):
        root = Path(temp)
        settings = Settings(
            root,
            root / "work",
            root / "db.sqlite3",
            "http://127.0.0.1:1",
            "test",
            "test",
            4,
            20,
            import_watch=False,
        )
        provider = Provider()
        with patch("jarvis.agent.OllamaClient", return_value=provider):
            app = WebApp(JarvisAgent.create(settings), "synthetic-browser-token-" * 3)
        with (
            patch.object(app.background, "start"),
            patch.object(app.learning, "start"),
            LocalServer(("127.0.0.1", 0), app) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        for width in (1360, 390, 320):
                            page = browser.new_page(viewport={"width": width, "height": 830})
                            exercise(page, app, server)
                            page.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(2)
        assert not provider.calls
    print("Verified PC setup, expiry guidance, roster updates and privacy at 1360, 390 and 320px.")


if __name__ == "__main__":
    main()
