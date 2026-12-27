"""Exercise PC setup and the Agents roster on a disposable local browser fixture."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_compute_ui import snapshot as compute_snapshot
from verify_operations_ui import Provider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import LocalServer, WebApp

ISSUE = "A PC registration is missing its key. Finish setup with the worker kit."
CHANGED = "PC registration changed or is unavailable. Refresh the list and try again."
SECRET = "synthetic-private-key-canary"


def exercise(page, app, server):
    actions, errors = [], []
    role_actions = []
    retired = False
    remote_paused = False
    unexpected_agent = False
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
                revision=pc["revision"],
                busy=False,
                expires_at=pc["expires_at"],
                capabilities=["review", "coding"] if enabled else [],
            )
            if pc.get("power"):
                worker.update(
                    power=pc["power"],
                    revision=pc["revision"],
                    stop_pending=pc.get("stop_pending", False),
                )
            if pc.get("dedicated"):
                worker.update(
                    dedicated=True,
                    saved_enabled=pc["saved_enabled"],
                    compute_id=pc.get("compute_id"),
                    switch_expires=3988353600,
                    revision=pc["revision"],
                    reason="Mining only. Disable dedicated Compute mode first.",
                )
            elif pc.get("offline"):
                worker.update(
                    online=False,
                    reason="Waiting for the registered worker.",
                    compute_id="worker",
                    switch_expires=3988353600,
                )
            elif pc.get("paired"):
                worker.update(compute_id="worker", switch_expires=3988353600)
            route.fulfill(json=dict(agents=[local, worker], job=None))
            return
        assert path == "/api/agents/inventory"
        if request.method == "GET":
            if retired:
                route.fulfill(json=dict(limit=8, pcs=[], issues=[]))
                return
            # The real API omits keys. An unexpected property must never reach the view.
            rows = [dict(pc, key=SECRET), expired]
            route.fulfill(json=dict(limit=8, pcs=rows, issues=[ISSUE], remote_paused=remote_paused))
            return
        assert request.method == "POST"
        body = request.post_data_json
        action = body["action"]
        assert action == ("check", "enable", "disable", "enable", "disable")[len(actions)]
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
            pc.update(saved_enabled=False, revision="c" * 64)
            pc.pop("stop_pending", None)
            if not pc.get("dedicated"):
                pc.update(state="paused")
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

    def compute(route):
        request = route.request
        assert request.headers["authorization"] == "Bearer " + app.token
        assert request.url.endswith("/api/compute/role")
        if request.method == "POST":
            assert request.post_data_json == dict(
                device="worker", role="compute", revision="c" * 64, confirmed=True
            )
            role_actions.append("compute")
            pc.update(
                state="dedicated",
                dedicated=True,
                saved_enabled=True,
                compute_id="worker",
                switch_expires=3988353600,
            )
        data = compute_snapshot()
        data["devices"][1].update(dedicated=True, state="disabled")
        if pc.get("offline") or pc.get("dedicated") or pc.get("paired"):
            data["devices"][1].update(
                dedicated=bool(pc.get("dedicated")),
                switch_role=dict(
                    mode="compute" if pc.get("dedicated") else "ai",
                    agent="different" if unexpected_agent else "worker1",
                    ready=not pc.get("dedicated"),
                    busy=False,
                    model=pc["model"],
                    revision="c" * 64,
                    expires=3988353600,
                ),
            )
        if request.method == "GET":
            data = dict(devices=data["devices"], remote_paused=False)
        route.fulfill(json=data)

    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/agents**", agents)
    page.route("**/api/compute**", compute)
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
    card = page.locator('#agent-roster [data-kind="ssh"]')
    retry = card.get_by_role("button", name="PC roles")
    roles = page.locator("#pc-roles")
    done = roles.get_by_role("button", name="Done")
    expect(retry).to_have_count(0)
    pc.update(offline=True)
    page.locator("#refresh-agents").click()
    expect(card).to_contain_text("Role switching expires")
    expect(card).to_contain_text("Confirm AI")
    expect(retry).to_be_enabled()
    expect(pick).to_have_count(0)
    assert card.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    retry.click()
    expect(roles.get_by_role("button", name="Retry AI", exact=True)).to_be_enabled()
    expect(roles.get_by_role("button", name="Confirm AI")).to_have_count(0)
    expect(page.locator("#compute-view")).to_be_hidden()
    done.click()
    expect(retry).to_be_focused()
    assert actions == ["check", "enable"]
    pc.update(offline=False)
    page.locator("#refresh-agents").click()
    expect(pick).to_be_visible()
    expect(retry).to_have_count(0)
    expect(page.locator("#agent-prompt")).to_have_value("")
    # A role change must remove a selected worker, even if its AI revision is unchanged.
    pick.click()
    page.locator("#agent-prompt").fill("Fictional test task")
    run = page.locator('#agent-panel button[type="submit"]')
    expect(run).to_be_enabled()
    pc.update(paired=True)
    page.locator("#refresh-agents").click()
    expect(retry).to_be_enabled()
    expect(run).to_be_enabled()
    unload = card.get_by_role("button", name="Unload AI")
    unload.click()
    expect(roles).to_contain_text("No mining starts")
    expect(roles.get_by_role("button", name="Cancel")).to_be_focused()
    roles.get_by_role("button", name="Cancel").click()
    expect(unload).to_be_focused()
    assert not role_actions
    unload.click()
    roles.get_by_role("button", name="Confirm Compute").click()
    expect(roles).to_contain_text("Reserved for Compute")
    done.click()
    expect(page.locator("#agent-prompt")).to_have_value("Fictional test task")
    assert role_actions == ["compute"]
    pc.update(paired=False)
    card = page.locator('#agent-roster [data-kind="ssh"]')
    expect(card).to_contain_text("Reserved for Compute")
    expect(card.locator("input")).to_have_count(0)
    expect(card.get_by_role("button", name="Enable", exact=False)).to_have_count(0)
    expect(pick).to_have_count(0)
    expect(run).to_be_disabled()
    expect(page.locator('#agent-panel [data-device="local"]')).to_be_enabled()
    page.locator("#agent-window-toggle").click()
    expect(page.locator("#agent-window")).to_be_visible()
    expect(card.get_by_role("button", name="Pause AI")).to_be_enabled()
    card.get_by_role("button", name="Load AI").click()
    expect(roles.get_by_role("button", name="Confirm AI")).to_be_visible()
    roles.get_by_role("button", name="Cancel").click()
    # Keep the live agent window and its draft. Never target a different
    # registration just because its Compute ID is the same.
    unexpected_agent = True
    retry.click()
    expect(roles).to_contain_text("Check the role setup")
    expect(roles.get_by_role("button", name="Load AI")).to_have_count(0)
    unexpected_agent = False
    roles.get_by_role("button", name="Refresh").click()
    roles.get_by_role("button", name="Load AI").click()
    expect(roles).to_contain_text("Only Studio PC")
    page.keyboard.press("Escape")
    expect(retry).to_be_focused()
    expect(page.locator("#agent-window")).to_be_visible()
    expect(page.locator("#agent-prompt")).to_have_value("Fictional test task")
    page.locator("#agent-window-toggle").click()
    assert role_actions == ["compute"]
    assert actions == ["check", "enable"]
    computers()
    expect(panel).to_contain_text("Reserved for Compute")
    expect(panel).to_contain_text("Pausing Compute keeps this PC reserved")
    expect(check).to_have_count(0)
    expect(enable).to_have_count(0)
    expect(pause).to_have_text("Pause AI")
    power = panel.locator("#power-computer-worker1")
    expect(power).to_have_text("Load AI")
    power.click()
    expect(roles.get_by_role("button", name="Confirm AI")).to_be_enabled()
    expect(roles.locator("#pc-role-add")).to_be_hidden()
    roles.get_by_role("button", name="Cancel").click()
    expect(power).to_be_focused()
    remote_paused = True
    panel.locator("#refresh-computers").click()
    expect(power).to_have_count(0)
    remote_paused = False
    panel.locator("#refresh-computers").click()
    expect(power).to_be_enabled()
    if page.viewport_size["width"] == 1360:
        panel.locator("#computers-agents").click()
        card.get_by_role("button", name="Pause AI").click()
        expect(card).to_contain_text("AI access is paused")
        computers()
    else:
        pause.click()
        expect(panel).to_contain_text("PC paused.")
    expect(panel).to_contain_text("AI access is paused")
    expect(pause).to_have_count(0)
    expect(check).to_have_count(0)
    expect(enable).to_have_count(0)
    panel.locator("#manage-compute-worker1").click()
    expect(roles.get_by_role("button", name="Load AI")).to_be_enabled()
    expect(roles.locator("img,script")).to_have_count(0)
    assert roles.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    done.click()
    expect(panel.locator("#manage-compute-worker1")).to_be_focused()
    expect(panel).to_be_visible()
    pc.update(state="paused", dedicated=False)
    pc.pop("switch_expires")
    pc.pop("compute_id")
    computers()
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
    # A lost managed-service stop remains visible without replaying any
    # request. During a Security pause only the local pause is permitted.
    pc.update(power="managed", stop_pending=True)
    remote_paused = True
    panel.locator("#refresh-computers").click()
    expect(panel).to_contain_text("Security → This PC → Resume remote AI")
    expect(panel).to_contain_text("last stop was not confirmed")
    expect(enable).to_have_count(0)
    expect(check).to_have_count(0)
    expect(panel.locator("#retry-stop-computer-worker1")).to_be_disabled()
    panel.locator("#manage-compute-worker1").click()
    expect(roles.get_by_role("button", name="Retry stop")).to_be_disabled()
    expect(roles.get_by_role("button", name="Start AI")).to_have_count(0)
    done.click()
    pc.update(state="enabled", stop_pending=False)
    panel.locator("#refresh-computers").click()
    expect(pause).to_have_text("Pause AI")
    expect(check).to_have_count(0)
    remote_paused = False
    panel.locator("#refresh-computers").click()
    expect(pause).to_have_text("Stop AI")
    pc.update(state="paused", stop_pending=True)
    panel.locator("#refresh-computers").click()
    expect(enable).to_have_text("Start AI")
    expect(panel.locator("#retry-stop-computer-worker1")).to_be_enabled()
    assert actions == ["check", "enable", "disable", "enable"]
    panel.locator("#manage-compute-worker1").click()
    expect(roles.get_by_role("button", name="Start AI")).to_be_enabled()
    roles.get_by_role("button", name="Retry stop").click()
    expect(roles).to_contain_text("PC paused.")
    expect(roles.get_by_role("button", name="Retry stop")).to_have_count(0)
    done.click()
    expect(panel.locator("#retry-stop-computer-worker1")).to_have_count(0)
    expect(enable).to_have_text("Start AI")
    retired = True
    panel.locator("#refresh-computers").click()
    expect(panel).to_contain_text("No PCs registered")
    expect(panel.locator("#computer-add")).to_be_enabled()
    expect(panel.locator("#computer-setup ol")).to_be_visible()
    expect(check).to_have_count(0)
    panel.locator("#computers-phone").click()
    expect(page.locator("#settings-section-phone")).to_be_visible()
    assert actions == ["check", "enable", "disable", "enable", "disable"]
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
    print(
        "Verified PC setup, reservations, expiry, roster updates and privacy at 1360, 390 and 320px."
    )


if __name__ == "__main__":
    main()
