"""Exercise the Compute role switch on synthetic workers. Never contact a PC."""

import os
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_compute_ui import snapshot
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def exercise(page, server):
    data = snapshot()
    worker = data["devices"][1]
    worker.update(dedicated=True, state="disabled")
    role = dict(
        agent="artist",
        model="Small local model <img>",
        mode="compute",
        ready=False,
        expires=3988353600,
        revision="a" * 64,
        busy=False,
        detail="Pausing Compute keeps the reservation.",
    )
    held, actions, errors = [], [], []
    role_reads = []
    free = dict(
        id="artist",
        kind="pc",
        label="Studio PC",
        state="online",
        expires=3988353600,
        busy=False,
    )
    retired = dict(free, id="retired", state="expired")
    busy = dict(free, id="active", busy=True)
    roles = dict(devices=[*data["devices"], free, retired, busy], remote_paused=False)
    delayed = False
    reply_error = False

    def respond(route):
        request = route.request
        assert request.headers.get("authorization") == "Bearer " + server.app.token
        path = request.url.removeprefix(server.origin)
        if request.method == "GET":
            if path == "/api/compute/role":
                role_reads.append(path)
                return route.fulfill(json=roles)
            if path == "/api/agents/inventory":
                pc = dict(
                    id="artist",
                    label="Studio PC",
                    model="Synthetic AI",
                    state="dedicated",
                    compute_id="worker",
                )
                return route.fulfill(json=dict(pcs=[pc], issues=[]))
            assert path == "/api/compute"
            return route.fulfill(json=data)
        body = request.post_data_json
        if path == "/api/compute":
            if body["action"] in ("pause", "resume"):
                assert body == dict(action=body["action"], device="artist")
                actions.append(body["action"])
                free.update(state="disabled" if body["action"] == "pause" else "unavailable")
                return route.fulfill(json=roles)
            assert body == {"action": "stop"}
            data["stopped"] = True
            actions.append("stop")
            return route.fulfill(json=data)
        assert path == "/api/compute/role" and request.method == "POST"
        assert body == dict(
            device="worker", role=body["role"], revision=role["revision"], confirmed=True
        )
        actions.append(body["role"])
        if delayed:
            held.append(route)
            return
        if reply_error:
            return route.fulfill(status=400, json={"error": "Model check failed <svg>"})
        ai = body["role"] == "ai"
        role.update(mode=body["role"], ready=ai, detail="Service checked and verified.")
        worker.update(dedicated=not ai, state="disabled" if ai else "online")
        return route.fulfill(json=data)

    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/compute**", respond)
    page.route("**/api/agents/inventory", respond)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "compute")
    view = page.locator("#compute-view")
    card = view.locator('[data-key="pc:worker"]')
    switch = card.locator(".compute-role")
    refresh = view.locator("#compute-refresh")

    def action(text):
        return switch.get_by_role("button", name=text, exact=True)

    def check_layout():
        for el in (view, card, switch):
            assert el.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), page.viewport_size
        expect(switch.locator("img,svg")).to_have_count(0)

    expect(switch).to_contain_text("COMPUTE.md")
    expect(switch.locator("button")).to_have_count(0)
    worker.update(dedicated=False, role_error="Role locked. Check this registration.")
    refresh.click()
    expect(switch.get_by_role("alert")).to_contain_text("Check this registration.")
    expect(card.locator("button")).to_have_count(0)
    expect(view.locator("#trial-queue")).to_be_disabled()
    del worker["role_error"]
    worker.update(dedicated=True)
    worker.update(switch_role=role)
    role["busy"] = True
    refresh.click()
    expect(switch).to_contain_text("busy")
    expect(switch).to_contain_text("Role switching expires")
    expect(switch.locator("button")).to_have_count(0)
    role["busy"] = False
    refresh.click()
    action("Load AI").click()
    expect(switch).to_contain_text("Only Studio PC")
    expect(switch).to_contain_text("No mining starts")
    check_layout()
    action("Cancel").click()
    expect(action("Load AI")).to_be_focused()

    # A routine poll retains a confirmation, while a new registration cancels it.
    action("Load AI").click()
    role["detail"] = "Fresh readings."
    refresh.click()
    expect(switch).to_contain_text("Fresh readings.")
    expect(action("Confirm AI")).to_be_visible()
    role["revision"] = "b" * 64
    refresh.click()
    expect(action("Load AI")).to_be_visible()
    expect(action("Confirm AI")).to_have_count(0)
    assert not actions

    # Emergency pause also invalidates an in-flight review before confirmation.
    action("Load AI").click()
    data.update(remote_paused=True)
    refresh.click()
    expect(switch).to_contain_text("Security → This PC → Resume remote AI")
    expect(action("Confirm AI")).to_have_count(0)
    expect(action("Load AI")).to_have_count(0)
    data.pop("remote_paused")
    refresh.click()
    expect(action("Load AI")).to_be_enabled()
    assert not actions

    # Keep Stop usable during a slow service change. A late response cannot
    # clear the global stop or restore the former worker mode.
    delayed = True
    earlier = deepcopy(data)
    action("Load AI").click()
    with page.expect_request("**/api/compute/role"):
        action("Confirm AI").click()
    expect(switch).to_contain_text("Starting and verifying")
    expect(switch.locator("button")).to_have_count(0)
    expect(view.locator("#trial-queue")).to_be_disabled()
    view.locator("#compute-stop").click()
    expect(view.locator("#compute-reset")).to_be_enabled()
    assert actions == ["ai", "stop"]
    delayed = False
    role.update(mode="pending", detail="The AI worker needs another check.", revision="c" * 64)
    held.pop().fulfill(json=earlier)
    expect(card).to_contain_text("Switch pending")
    expect(card.get_by_role("button", name="Resume Studio PC")).to_have_count(0)
    expect(view.locator("#compute-reset")).to_be_visible()
    expect(action("Return to Compute")).to_be_enabled()

    # A rejected model start is reported verbatim as text. Refreshing only reads.
    reply_error = True
    action("Retry AI").click()
    action("Confirm AI").click()
    expect(switch.get_by_role("alert")).to_contain_text("Model check failed <svg>")
    check_layout()
    refresh.click()
    expect(refresh).to_be_enabled()
    assert actions == ["ai", "stop", "ai"]
    reply_error = False
    action("Retry AI").click()
    action("Confirm AI").click()
    expect(card).to_contain_text("AI mode")
    expect(action("Open Agents")).to_be_enabled()
    expect(action("Retry AI")).to_be_enabled()
    expect(switch.get_by_role("alert")).to_have_count(0)
    expect(card.get_by_role("button", name="Resume Studio PC")).to_have_count(0)
    expect(view.locator("#compute-reset")).to_be_visible()
    check_layout()
    data.update(remote_paused=True)
    refresh.click()
    expect(action("Retry AI")).to_have_count(0)
    expect(action("Unload AI")).to_be_enabled()
    action("Unload AI").click()
    expect(switch).to_contain_text("Stop the AI service")
    action("Confirm Compute").click()
    expect(switch).to_contain_text("Remote AI is paused")
    expect(action("Load AI")).to_have_count(0)
    data.pop("remote_paused")
    refresh.click()
    expect(action("Load AI")).to_be_enabled()
    expect(card.get_by_role("button", name="Pause Studio PC")).to_be_enabled()
    expect(view.locator("#compute-reset")).to_be_visible()
    assert actions == ["ai", "stop", "ai", "ai", "compute"]
    assert not role_reads
    # Identical labels (and an overlapping ID) cannot turn independent
    # Compute enrollments into an AI registration. The host is separate.
    view.locator("#compute-roles").click()
    picker = page.locator("#pc-roles")
    independent = picker.locator('[data-compute="artist"]')
    expect(picker.locator('[data-agent="artist"]')).to_contain_text("Load AI")
    expect(picker.locator("[data-compute]")).to_have_count(3)
    expect(picker.locator('[data-compute="active"] button')).to_have_count(0)
    expect(picker.locator('[data-compute="retired"]')).to_contain_text("Expired")
    expect(picker.locator('[data-compute="retired"] button')).to_have_count(0)
    assert picker.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    free["busy"] = True
    independent.get_by_role("button", name="Pause Compute").click()
    expect(picker).to_contain_text("PC changed or busy")
    expect(independent.locator("button")).to_have_count(0)
    assert actions[-1] == "compute"
    free["busy"] = False
    picker.get_by_role("button", name="Refresh", exact=True).click()
    independent.get_by_role("button", name="Pause Compute").click()
    independent.get_by_role("button", name="Resume Compute").click()
    expect(independent.get_by_role("button", name="Pause Compute")).to_be_enabled()
    assert actions[-2:] == ["pause", "resume"]
    picker.get_by_role("button", name="Done").click()
    expect(view.locator("#compute-roles")).to_be_focused()
    expect(view.locator("#compute-reset")).to_be_visible()
    assert not held and not errors, errors


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with (
            sync_playwright() as playwright,
            playwright.chromium.launch() as browser,
            patch.dict(os.environ, {"HOME": directory, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width in (1360, 390, 320):
                    page = browser.new_page(viewport={"width": width, "height": 840})
                    exercise(page, server)
                    page.close()
            finally:
                server.shutdown()
                thread.join(2)
    print("Verified Compute switching, stale confirmations, retries and concurrent Stop.")


if __name__ == "__main__":
    main()
