"""Synthetic peer chat checks. No SSH, live model, personal storage or real server."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_prompt_studio import power_roster

from jarvis import qwen4
from jarvis.prompt_studio import transcript


def check_controls(page, fixture):
    """Use real owner routes with a fake inventory and no SSH or inference."""
    peers, controls = power_roster()
    errors, writes = [], []

    def change(body):
        writes.append(body)
        if body["action"] == "check":
            raise ValueError("Health check failed <img>. Try again.")
        if body["action"] == "enable":
            peers[0].update(online=True, enabled=True, reason="", revision="5" * 64)
            controls[0].update(peers[0], state="enabled")
            return {"message": "Agent ready."}
        raise ValueError("Stop failed <svg>. Refresh and retry.")

    def safe(route):
        req = route.request
        if (
            not req.url.startswith(fixture.server.origin + "/")
            or req.method != "GET"
            and not req.url.endswith(
                ("/api/agents/inventory", "/api/prompt-studio/devices", "/api/team-chat/devices")
            )
        ):
            errors.append("Unexpected operation")
            return route.abort()
        return route.continue_()

    page.route("**/*", safe)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(5000)
    with (
        patch.object(fixture.app.team.registry, "describe", return_value=peers),
        patch.object(
            fixture.app.team.inventory, "snapshot", return_value={"pcs": controls, "issues": []}
        ),
        patch.object(fixture.app.team.inventory, "update", side_effect=change),
    ):
        page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
        open_workspace(page, "chat")
        draft = page.locator("#prompt")
        draft.fill("Owner draft")
        page.locator("#open-model-chat").click()
        panel = page.locator("#model-chat")
        panel.locator('[data-mode="three"]').click()
        load = panel.locator("#mc-power-paused")
        expect(load).to_have_text("Load AI")
        expect(panel.locator("#quick-pcs")).to_be_hidden()
        expect(panel.locator("#mc-power-expired")).to_have_count(0)
        expect(panel.locator("#mc-power-busy")).to_be_disabled()
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        text = panel.locator("#mc-input")
        text.fill("Do not send while starting")
        load.click()
        expect(load).to_have_text("Unload AI")
        expect(text).to_have_value("Do not send while starting")
        expect(panel.locator("#mc-devices input:checked")).to_have_count(0)
        expect(panel.locator("#mc-send")).to_be_disabled()
        load.click()
        expect(panel.locator("#mc-alert")).to_contain_text("Stop failed <svg>")
        expect(load).to_be_enabled()
        panel.locator("#mc-manage").click()
        roles = page.locator("#pc-roles")
        expect(roles.locator('[data-agent="expired"] button')).to_have_count(0)
        expect(roles.locator('[data-agent="busy"] button')).to_have_count(0)
        roles.locator('[data-agent="offline"]').get_by_role("button", name="Check").click()
        expect(roles).to_contain_text("Health check failed <img>")
        expect(roles.locator("img")).to_have_count(0)
        roles.get_by_role("button", name="Done").click()
        expect(text).to_have_value("Do not send while starting")
        expect(draft).to_have_value("Owner draft")
        assert writes == [
            dict(agent="paused", revision="1" * 64, action="enable"),
            dict(agent="paused", revision="5" * 64, action="disable"),
            dict(agent="offline", revision="4" * 64, action="check"),
        ], writes
        assert not errors and not fixture.provider.received, errors


def check_laptop(page, fixture):
    """Operate the native runner from Home without opening Chat or touching real workers."""
    power = dict(
        default_model=qwen4.MODEL,
        installed=True,
        idle=None,
        loading=None,
        active=False,
        agent_running=False,
    )
    writes, errors, reads = [], [], []
    workers = [
        dict(
            id=f"ai-{i}",
            label=f"Studio laptop with a long name {i}",
            state="paused",
            model="Synthetic CPU model",
            revision="a" * 64,
            power="managed",
        )
        for i in range(8)
    ]
    helpers = [
        dict(
            id=f"test-{i}",
            label=f"Compression helper {i}",
            kind="pc",
            state="disabled",
            busy=False,
            expires=3988353600,
        )
        for i in range(8)
    ]

    def handle(route):
        req = route.request
        if not req.url.startswith(fixture.server.origin + "/"):
            errors.append("unexpected origin")
            return route.abort()
        path = req.url.removeprefix(fixture.server.origin)
        if path == "/api/model-state":
            return route.fulfill(json=power)
        if path == "/api/agents/inventory" and req.method == "GET":
            return route.fulfill(json={"pcs": workers, "issues": []})
        if path == "/api/compute/role" and req.method == "GET":
            reads.append(path)
            return route.fulfill(json=dict(devices=helpers, remote_paused=False))
        if req.method == "GET":
            return route.continue_()
        if path not in ("/api/model-load", "/api/model-unload"):
            errors.append(path)
            return route.abort()
        assert req.method == "POST"
        assert req.headers.get("authorization") == "Bearer " + fixture.app.token
        expected = {"model": qwen4.MODEL}
        if path.endswith("model-unload"):
            expected["intent"] = "cancel" if power["loading"] else "unload"
        assert req.post_data_json == expected
        writes.append(path)
        if path.endswith("model-load"):
            power.update(loading=qwen4.MODEL)
            return route.fulfill(status=202, json={"ok": True})
        power.update(idle=None, loading=None)
        return route.fulfill(json={"ok": True})

    page.route("**/*", handle)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(5000)
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    home = page.locator("#home-pcs")
    expect(home).to_be_visible()
    assert not reads and not writes
    home.click()
    panel = page.locator("#pc-roles")
    done = panel.get_by_role("button", name="Done", exact=True)
    card = panel.locator(".computer-device")
    toggle = card.get_by_role("button")
    expect(toggle).to_have_text("Load")
    expect(panel.locator("#pc-role-list article")).to_have_count(16)
    assert panel.evaluate("el=>el.scrollWidth <= el.clientWidth+1")
    # Playwright trial clicks require visible, unobscured and enabled targets
    # after scrolling. They do not activate the controls.
    for selector in ('[data-agent="ai-0"]', '[data-agent="ai-7"]', '[data-compute="test-7"]'):
        panel.locator(selector).get_by_role("button").last.click(trial=True)
        expect(done).to_be_in_viewport()
    assert not writes
    toggle.click()
    expect(toggle).to_have_text("Cancel load")
    expect(card).to_contain_text("Loading")
    toggle.click()
    expect(toggle).to_have_text("Load")
    assert writes == ["/api/model-load", "/api/model-unload"]
    # Closing during a second load must not stop it or start another runner.
    toggle.click()
    expect(toggle).to_have_text("Cancel load")
    done.click()
    expect(home).to_be_focused()
    power.update(
        loading=None,
        default_model=qwen4.ABLITERATED_MODEL,
        idle=dict(name=qwen4.MODEL, context_tokens=8192, idle_seconds_left=600),
        active=True,
    )
    home.click()
    expect(card).to_contain_text("In use")
    expect(toggle).to_be_disabled()
    done.click()
    power.update(active=False, agent_uses_laptop=True)
    home.click()
    expect(toggle).to_be_disabled()
    done.click()
    power.update(agent_uses_laptop=False)
    home.click()
    expect(toggle).to_have_text("Unload")
    expect(card).to_contain_text("Ready")
    toggle.click()
    expect(toggle).to_have_text("Load")
    assert writes == ["/api/model-load", "/api/model-unload"] * 2
    page.evaluate("document.getElementById('lock').click()")
    expect(panel).to_have_count(0)
    assert not errors, errors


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
        "compute_id": "studio",
        "switch_expires": 3988353600,
    }
    reserved = dict(
        ready, enabled=False, reason="Mining only. Disable dedicated Compute mode first."
    )
    roster = {"devices": [reserved], "paused": False}
    role_calls, role_reads = [], []
    role = dict(
        agent="peer",
        mode="compute",
        busy=False,
        ready=False,
        revision="c" * 64,
        model=ready["model"],
        expires=3988353600,
    )

    def role_request(route):
        req = route.request
        assert req.headers["authorization"] == "Bearer " + f.app.token
        if req.url.endswith("/agents/inventory"):
            assert req.method == "GET"
            occupied = role["mode"] == "compute"
            rows = (
                [
                    dict(
                        ready,
                        state="dedicated" if occupied else "enabled",
                        dedicated=occupied,
                        compute_id="studio",
                    )
                ]
                if roster["devices"]
                else []
            )
            return route.fulfill(json={"pcs": rows, "issues": []})
        assert req.url.endswith("/compute/role")
        if req.method == "POST":
            assert req.post_data_json == dict(
                device="studio",
                role="ai",
                revision="c" * 64,
                confirmed=True,
            )
            role_calls.append(req.post_data_json)
            role.update(mode="ai", ready=True, revision="d" * 64)
            roster.update(devices=[ready])
        else:
            role_reads.append(req.url)
        device = dict(id="studio", label="Studio", state="online", switch_role=role)
        route.fulfill(
            json={"devices": [device], "stopped": False, "remote_paused": roster["paused"]}
        )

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
    page.route("**/api/compute/role", role_request)
    page.route("**/api/agents/inventory", role_request)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "chat")
    expect(page.locator('script[src^="/remote_chat.js?v="]')).to_have_count(1)
    expect(page.locator('link[href^="/remote_chat.css?v="]')).to_have_count(1)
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
    expect(panel).to_contain_text("Load AI → Confirm AI")
    expect(send).to_be_disabled()
    assert not role_reads
    text.fill("Hold my draft while switching.")
    roles = page.locator("#pc-roles")
    manage = panel.locator("#remote-compute")
    direct = panel.locator("#remote-power-peer")
    expect(direct).to_have_text("Load AI")
    direct.click()
    expect(roles.locator("h2")).to_have_text("Load AI")
    expect(roles.locator("#pc-role-add")).to_be_hidden()
    expect(roles.get_by_role("button", name="Confirm AI")).to_be_enabled()
    roles.get_by_role("button", name="Cancel").click()
    expect(direct).to_be_focused()
    expect(text).to_have_value("Hold my draft while switching.")
    manage.click()
    expect(roles).to_be_visible()
    expect(roles.locator("#pc-role-add")).to_be_visible()
    switch = roles.get_by_role("button", name="Load AI")
    switch.click()
    roles.get_by_role("button", name="Cancel").click()
    expect(switch).to_be_focused()
    assert not role_calls
    switch.click()
    roles.get_by_role("button", name="Confirm AI").click()
    expect(roles).to_contain_text("AI enabled")
    assert roles.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    roles.get_by_role("button", name="Done").click()
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("Ready")
    expect(direct).to_have_text("Unload AI")
    direct.click()
    expect(roles.locator("h2")).to_have_text("Unload AI")
    expect(roles.get_by_role("button", name="Confirm Compute")).to_be_enabled()
    roles.get_by_role("button", name="Cancel").click()
    expect(direct).to_be_focused()
    expect(text).to_have_value("Hold my draft while switching.")
    expect(send).to_be_enabled()
    assert len(role_calls) == 1 and not chats
    roster.update(devices=[])
    refresh.click()
    expect(panel).to_contain_text("No enrolled PCs")
    manage.click()
    expect(roles).to_contain_text("No AI PCs registered")
    expect(roles.locator("#pc-role-add")).to_be_enabled()
    roles.locator("#pc-role-add").click()
    wizard = page.locator("#add-pc-dialog")
    expect(wizard).to_be_visible()
    expect(wizard).to_contain_text("What should the other PC do?")
    wizard.get_by_role("button", name="Close", exact=True).click()
    expect(roles.locator("#pc-role-add")).to_be_focused()
    expect(text).to_have_value("Hold my draft while switching.")
    page.keyboard.press("Escape")
    expect(manage).to_be_focused()
    expect(text).to_have_value("Hold my draft while switching.")
    panel.locator("#remote-close").click()
    open_workspace(page, "compute")
    from_compute = page.locator("#compute-remote-chat")
    expect(from_compute).to_be_visible()
    roster.update(devices=[], paused=True)
    from_compute.click()
    expect(panel).to_contain_text("Remote access is paused")
    expect(panel).to_contain_text("Security → This PC → Resume remote AI")
    roster.update(devices=[reserved])
    role.update(mode="compute")
    manage.click()
    expect(roles).to_contain_text("Remote AI is paused")
    expect(roles.get_by_role("button", name="Load AI")).to_have_count(0)
    expect(roles.get_by_role("button", name="Check")).to_have_count(0)
    page.keyboard.press("Escape")
    role.update(mode="ai")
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
    text.fill("An unsent follow-up")
    manage.click()
    expect(roles).to_contain_text("AI enabled")
    page.keyboard.press("Escape")
    expect(panel.locator(".rc-assistant")).to_contain_text(reply)
    expect(text).to_have_value("An unsent follow-up")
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
                check_laptop(page, f)
                page.close()
                page = browser.new_page(viewport={"width": width, "height": height})
                check_controls(page, f)
                page.close()
                page = browser.new_page(viewport={"width": width, "height": height})
                check(page, f)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Remote chat passed for desktop and mobile with simulated PCs and isolated storage.")


if __name__ == "__main__":
    main()
