"""Power stays actionable without leaving the current page. No real inference."""

import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import qwen4


def exercise(page, fixture, width):
    model = qwen4.ABLITERATED_MODEL
    power = dict(default_model=model, installed=True, idle=None, loading=None, active=False)
    commands = []
    errors = []
    resident = dict(name=model, context_tokens=131072, idle_seconds_left=1200)
    pending = False
    fail_once = False

    def route(req):
        nonlocal fail_once
        url = req.request.url
        if not url.startswith(fixture.server.origin + "/"):
            errors.append("unexpected network request")
            req.abort()
        elif url.endswith("/api/status"):
            info = req.fetch().json()
            info.update(model_state=power, native_default=model, models=[model])
            req.fulfill(json=info)
        elif url.endswith("/api/model-state"):
            req.fulfill(json=power)
        elif url.endswith(("/api/model-load", "/api/model-unload")):
            expected = dict(model=model)
            if url.endswith("model-unload"):
                expected["intent"] = "cancel" if power["loading"] else "unload"
            assert req.request.post_data_json == expected
            commands.append(url.split("-")[-1])
            if fail_once:
                fail_once = False
                req.fulfill(status=409, json=dict(error="Busy. Try again."))
                return
            load = commands[-1] == "load"
            power.update(
                loading=model if load and pending else None,
                idle=resident if load and not pending else None,
            )
            req.fulfill(json=dict(ok=True))
        else:
            req.continue_()

    page.route("**/*", route)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    page.get_by_text("Shortcuts", exact=True).first.wait_for()
    control = page.locator("#quick-power")

    def action(name):
        expect(control).to_have_accessible_name(name + " laptop model")
        expect(control).to_be_enabled()
        expect(control).to_be_visible()
        expect(control).to_be_in_viewport(ratio=0.95)
        control.click(trial=True)

    def cycle(target):
        print(width, target, flush=True)
        owner = page.locator(target)
        expect(owner).to_be_visible()
        before = len(commands)
        for label, result in [("Load", "Unload"), ("Unload", "Load")]:
            action(label)
            control.click()
            action(result)
            expect(owner).to_be_visible()
        assert commands[before:] == ["load", "unload"]

    cycle("#home-view")
    for launcher, panel in [
        ("#home-add-pc", "#add-pc-dialog"),
        ("#home-builds", "#build-shelf"),
        ("#home-create", "#prompt-studio-dialog"),
        ("#home-mods", "#desktop-hub"),
        ("#home-server", "#desktop-hub"),
        ("#home-model-chat", "#model-chat"),
    ]:
        page.locator(launcher).click()
        cycle(panel)
        if panel == "#model-chat":
            page.locator("#open-remote-chat").click()
            panel = "#remote-chat"
            cycle(panel)
        page.keyboard.press("Escape")
        expect(page.locator(panel)).to_be_hidden()
        action("Load")
    for view in (
        "chat",
        "agents",
        "library",
        "projects",
        "memory",
        "learning",
        "compute",
        "security",
        "activity",
        "settings",
    ):
        open_workspace(page, view)
        selector = "#" + view + "-view"
        if view in ("chat", "agents"):
            draft = page.locator("#prompt" if view == "chat" else "#agent-prompt")
            draft.fill("Do not send this draft")
        cycle(selector)
        if view == "agents":
            page.get_by_role("button", name="Open agent window", exact=True).click()
            cycle("#agent-window")
            page.get_by_role("button", name="Dock window", exact=True).click()
            expect(page.locator("#agent-window")).to_be_hidden()
        if view in ("chat", "agents"):
            expect(draft).to_have_value("Do not send this draft")
    # Updates made from another tab cannot turn a Load click into an Unload.
    before = len(commands)
    power["idle"] = resident
    control.click()
    action("Unload")
    assert len(commands) == before
    control.click()
    action("Load")
    pending = True
    control.click()
    action("Cancel")
    control.click()
    action("Load")
    assert commands[before:] == ["unload", "load", "unload"]
    fail_once = True
    control.click()
    expect(page.locator("#model-toolbar [role=alert]")).to_be_visible()
    action("Load")
    power["active"] = True
    control.click()
    expect(control).to_be_disabled()
    expect(control).to_have_accessible_name("Laptop model in use")
    assert len(commands) == before + 4 and not errors, errors


def main():
    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack, sync_playwright() as pw:
        stack.enter_context(
            patch.dict(os.environ, {"HOME": temp, "JARVIS_HOME": str(Path(temp) / "app")})
        )
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch("jarvis.web." + service + ".start"))
        browser = pw.chromium.launch()
        for width, height in ((1360, 840), (390, 844), (320, 640), (568, 320)):
            f = WebTests()
            f.setUp()
            page = browser.new_page(
                viewport=dict(width=width, height=height), reduced_motion="reduce"
            )
            try:
                exercise(page, f, width)
            finally:
                page.close()
                f.tearDown()
                f.doCleanups()
        browser.close()
    print("Verified owner model power, cancel, draft retention and stale state on four layouts.")


if __name__ == "__main__":
    main()
