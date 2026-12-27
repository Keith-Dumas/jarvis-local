"""Reproduce stale and delayed power controls with a synthetic owner session."""

import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import qwen4


def exercise(page, fixture):
    origin = fixture.server.origin
    standard, alternate = qwen4.MODEL, qwen4.ABLITERATED_MODEL
    errors, kits, pending, writes = [], [], [], []
    power = dict(default_model=standard, installed=True, idle=None, loading=None, active=False)
    fail_status = False
    pause_after_write = hold_read = hold_load = False

    def resident(name):
        return dict(name=name, context_tokens=8192, idle_seconds_left=1200)

    def handle(route):
        nonlocal fail_status, hold_read
        request = route.request
        path = request.url.removeprefix(origin)
        if not request.url.startswith(origin + "/"):
            errors.append("Unexpected external request")
            return route.abort()
        if path == "/api/status":
            info = route.fetch().json()
            info.update(
                model_state=power,
                native_default=standard,
                model_policy="qwen4",
                models=[standard, alternate],
            )
            return route.fulfill(json=info)
        if path == "/api/model-state":
            if hold_read:
                hold_read = False
                pending.append(route)
                return
            if fail_status:
                return route.fulfill(status=503, json=dict(error="Simulated outage"))
            return route.fulfill(json=power)
        if path == "/api/pc-setup" and request.method == "GET":
            kits.append(route)
            return
        if path in ("/api/model-load", "/api/model-unload"):
            assert request.method == "POST"
            assert request.headers["authorization"] == "Bearer " + fixture.app.token
            body = request.post_data_json
            expected = {"model": body["model"]}
            if path == "/api/model-unload":
                expected["intent"] = "cancel" if power["loading"] else "unload"
            assert body == expected
            writes.append((path, body["model"]))
            hold_read = pause_after_write
            if len(writes) == 1 or hold_load:
                pending.append(route)
                return
            if path == "/api/model-unload":
                power.update(idle=None, loading=None)
                fail_status = len(writes) == 2
            elif len(writes) == 5:
                power.update(idle=None, loading=body["model"])
            else:
                power["idle"] = resident(body["model"])
            return route.fulfill(json=dict(ok=True))
        if request.method != "GET":
            errors.append("Unexpected write " + path)
            return route.abort()
        return route.continue_()

    page.route("**/*", handle)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(6000)
    page.goto(origin + "/#token=" + fixture.app.token)
    header = page.locator("#quick-power")
    expect(header).to_have_accessible_name("Load laptop model")
    home_title = header.get_attribute("title")
    assert home_title
    add = page.locator("#home-add-pc")
    wizard = page.locator("#add-pc-dialog")
    close = wizard.get_by_role("button", name="Close", exact=True)

    # A stalled read must not trap someone in the wizard. Its late failure
    # must not replace messages in the next instance of the same dialog.
    for keyboard in (True, False):
        with page.expect_request("**/api/pc-setup"):
            add.click()
        expect(close).to_be_enabled()
        if keyboard:
            page.keyboard.press("Escape")
        else:
            kits.pop(0).fulfill(status=503, json=dict(error="Superseded request"))
            expect(wizard).not_to_contain_text("Superseded request")
            close.click()
        expect(wizard).to_have_count(0)
        expect(add).to_be_focused()
    kits.pop().fulfill(status=503, json=dict(error="Dismissed setup"))
    assert not writes

    # The same latch must protect the My PCs and header buttons even if the
    # first dialog is dismissed and reopened before the POST returns.
    home = page.locator("#home-pcs")
    panel = page.locator("#pc-roles")
    done = panel.get_by_role("button", name="Done", exact=True)
    laptop = panel.locator(".computer-device").first
    toggle = laptop.locator("button")
    home.click()
    expect(toggle).to_have_text("Load")
    with page.expect_request("**/api/model-load"):
        toggle.press("Enter")
    done.click()
    expect(header).to_be_disabled()
    expect(header).to_have_accessible_name("Changing laptop model")
    home.click()
    expect(laptop).to_contain_text("Changing model")
    expect(toggle).to_be_disabled()
    power["idle"] = resident(standard)
    pending.pop().fulfill(status=202, json=dict(ok=True))
    expect(toggle).to_have_text("Unload")
    expect(toggle).to_be_enabled()
    done.click()
    expect(header).to_have_accessible_name("Unload laptop model")
    assert writes == [("/api/model-load", standard)]

    # An accepted unload followed by a failed status read must offer a
    # read-only retry. A second write would replay an already accepted action.
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    message = "Keep my draft.\nNo model should receive it."
    draft.fill(message)
    chat = page.locator("#model-power")
    expect(chat).to_have_text("Unload")
    header.click()
    expect(header).to_have_accessible_name("Retry model status")
    expect(header).to_be_visible()
    expect(header).to_be_enabled()
    expect(draft).to_have_value(message)
    fail_status = False
    header.press("Space")
    expect(header).to_have_accessible_name("Load laptop model")
    expect(chat).to_have_text("Load")
    expect(chat).to_be_enabled()
    assert writes == [("/api/model-load", standard), ("/api/model-unload", standard)]

    # Activate immediately, before the selection preheater would run. A
    # keyboard activation must load the user's selection, not the old default.
    picker = page.locator("#model")
    picker.press("End")
    expect(picker).to_have_value(alternate)
    header.press("Enter")
    expect(header).to_have_accessible_name("Unload laptop model")
    expect(chat).to_have_text("Unload")
    expect(chat).to_have_attribute("data-model", alternate)
    expect(draft).to_have_value(message)
    assert writes == [
        ("/api/model-load", standard),
        ("/api/model-unload", standard),
        ("/api/model-load", alternate),
    ]
    # The title should match what this view will actually load. Home uses
    # the laptop default without changing the Chat pick or its draft.
    expect(chat).to_be_hidden()
    header.press("Enter")
    expect(header).to_have_accessible_name("Load laptop model")
    expect(header).not_to_have_attribute("title", home_title)
    assert writes[-1] == ("/api/model-unload", alternate)
    open_workspace(page, "home")
    expect(header).to_have_attribute("title", home_title)
    header.click()
    expect(header).to_have_accessible_name("Cancel laptop model")
    assert writes[-1] == ("/api/model-load", standard)
    open_workspace(page, "chat")
    expect(picker).to_have_value(alternate)
    expect(chat).to_have_text("Cancel load")
    expect(chat).to_have_attribute("data-model", standard)

    # A completed load cannot turn a stale keyboard Cancel into an Unload.
    # Finishing the preflight should redraw both controls without any POST.
    before = writes.copy()
    power.update(idle=resident(standard), loading=None)
    expect(chat).to_be_hidden()
    header.press("Space")
    expect(header).to_have_accessible_name("Unload laptop model")
    expect(chat).to_have_text("Switch")
    expect(chat).to_be_visible()
    expect(draft).to_have_value(message)
    assert writes == before and len(writes) == 5, writes
    assert power["idle"] == resident(standard)
    # Navigate after a write is accepted but before its status is known.
    # The header must not replay the old action or depend on a 15s poll.
    for button, model, result, failed in (
        ("unload", standard, "Load", False),
        ("load", alternate, "Unload", False),
        ("unload", alternate, "Load", True),
    ):
        pause_after_write = True
        prior_count = len(writes)
        with page.expect_request(
            lambda r: r.url.endswith("/api/model-state") and len(writes) == prior_count + 1
        ):
            header.click()
        expect(header).to_have_accessible_name("Changing laptop model")
        open_workspace(page, "library")
        expect(header).to_be_disabled()
        assert writes[prior_count:] == [("/api/model-" + button, model)]
        pause_after_write = False
        held = pending.pop()
        if failed:
            held.fulfill(status=503, json={"error": "Test status unavailable"})
            expect(header).to_have_accessible_name("Retry model status")
            header.click()
        else:
            held.fulfill(json=power)
        expect(header).to_have_accessible_name(result + " laptop model")
        expect(header).to_be_enabled()
        expect(page.locator("#library-view")).to_be_visible()
        open_workspace(page, "chat")
        expect(chat).to_have_text(result)
        expect(header).to_have_accessible_name(result + " laptop model")
        expect(picker).to_have_value(alternate)
        expect(draft).to_have_value(message)
        assert len(writes) == prior_count + 1 and not pending

    # The caller can dismiss the picker during startup. A failed load must
    # reach the current panel and remain visible when returning to the header.
    open_workspace(page, "home")
    hold_load = True
    prior_count = len(writes)
    home.click()
    expect(toggle).to_have_text("Load")
    with page.expect_request("**/api/model-load"):
        toggle.click()
    done.click()
    home.click()
    expect(laptop).to_contain_text("Changing model")
    pending.pop().fulfill(status=503, json=dict(error="This load failed."))
    expect(laptop.get_by_role("alert")).to_have_text("This load failed.")
    expect(toggle).to_be_enabled()
    expect(toggle).to_have_text("Load")
    done.click()
    expect(page.locator("#model-toolbar [role=alert]")).to_have_text("This load failed.")
    expect(header).to_have_accessible_name("Load laptop model")
    assert writes[prior_count:] == [("/api/model-load", standard)] and not pending
    assert not errors and not fixture.provider.received and not fixture.app.approvals.pending, (
        errors
    )


def check_saved_pc(page, fixture):
    """Reading saved registrations must never retry a failed connection."""
    origin = fixture.server.origin
    writes, errors, pending = [], [], []
    saved = dict(id="study", label="Study PC", state="enabled", model="Test 4B", revision="a" * 64)

    def intercept(route):
        req = route.request
        if not req.url.startswith(origin + "/"):
            errors.append("Unexpected external request")
            return route.abort()
        if req.url == origin + "/api/agents/inventory":
            if req.method == "GET":
                return route.fulfill(json=dict(pcs=[saved], issues=[]))
            assert req.method == "POST"
            assert req.headers["authorization"] == "Bearer " + fixture.app.token
            assert req.post_data_json == dict(
                agent=saved["id"], revision=saved["revision"], action="check"
            )
            writes.append(req.post_data_json)
            pending.append(route)
            return
        if req.method != "GET":
            errors.append("Unexpected write")
            return route.abort()
        return route.continue_()

    page.set_default_timeout(5000)
    page.route("**/*", intercept)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(origin + "/#token=" + fixture.app.token)
    home = page.locator("#home-pcs")
    panel = page.locator("#pc-roles")
    done = panel.get_by_role("button", name="Done")
    card = panel.locator('article[data-agent="study"]')
    home.click()
    expect(card).to_contain_text("Study PC")
    assert not writes
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/agents/inventory")):
        card.get_by_role("button", name="Check", exact=True).click()
    expect(panel).to_contain_text("You can close")
    done.click()
    home.click()
    expect(card).to_contain_text("Checking Study PC")
    pending.pop().fulfill(status=400, json={"error": "PC verification failed."})
    expect(card).to_contain_text("Last check failed")
    expect(card).to_contain_text("AI worker")
    assert panel.evaluate("p => p.scrollWidth <= p.clientWidth + 1")
    done.click()
    home.click()
    retry = card.get_by_role("button", name="Retry check", exact=True)
    expect(retry).to_be_enabled()
    assert len(writes) == 1
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/agents/inventory")):
        retry.click()
    pending.pop().fulfill(json=dict(online=True, message="PC verified and enabled."))
    expect(card).to_contain_text("Last check passed")
    expect(retry).to_have_count(0)
    saved.update(revision="b" * 64, label="Replacement PC")
    panel.get_by_role("button", name="Refresh", exact=True).click()
    expect(card).to_contain_text("Replacement PC")
    expect(card).not_to_contain_text("Last check")
    expect(card.get_by_role("button", name="Check", exact=True)).to_be_enabled()
    assert len(writes) == 2 and not pending and not errors
    done.click()


def main():
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with tempfile.TemporaryDirectory() as root, ExitStack() as stack, sync_playwright() as pw:
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "HOME": root,
                    "JARVIS_HOME": str(Path(root) / "app"),
                    "PLAYWRIGHT_BROWSERS_PATH": cache,
                },
            )
        )
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch("jarvis.web." + service + ".start"))
        for worker in ("agent_nodes", "compute_nodes"):
            stack.enter_context(
                patch("jarvis." + worker + ".exchange", side_effect=AssertionError("Worker I/O"))
            )
        browser = pw.chromium.launch()
        for width, height in ((1366, 850), (320, 640)):
            fixture = WebTests()
            fixture.setUp()
            page = browser.new_page(
                viewport=dict(width=width, height=height), reduced_motion="reduce"
            )
            try:
                exercise(page, fixture)
                page.close()
                page = browser.new_page(
                    viewport=dict(width=width, height=height), reduced_motion="reduce"
                )
                check_saved_pc(page, fixture)
            finally:
                page.close()
                fixture.tearDown()
                fixture.doCleanups()
        browser.close()
    print(
        "Verified slow setup dismissal, shared power lock, status retry, selected model, "
        "workspace target, stale Cancel and switching views during a model change."
    )


if __name__ == "__main__":
    main()
