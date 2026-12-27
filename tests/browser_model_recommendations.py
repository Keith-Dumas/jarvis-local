"""Visit the model advisor on an isolated, synthetic 8 GiB Linux desktop."""

import os
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_section, open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

MODEL = "qwen3.5:4b"
SETTINGS = "**/api/model-settings"


def exercise(page, fixture, memory):
    origin = fixture.server.origin
    installed = [MODEL]
    fixture.provider.models = lambda: installed.copy()
    errors, writes, held = [], [], []
    fail = pause = False

    def guard(route):
        request = route.request
        if not request.url.startswith(origin + "/"):
            errors.append("Unexpected external request")
            return route.abort()
        if request.method != "GET":
            writes.append(request.url.split("/api/")[-1])
            return route.abort()
        if request.url.endswith("/api/model-settings"):
            if pause:
                held.append(route)
                return
            if fail:
                return route.fulfill(status=503, json={"error": "Synthetic inventory failure"})
        route.continue_()

    page.route("**/*", guard)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(6500)
    page.goto(origin + "/#token=" + fixture.app.token)
    expect(page.locator("#home-open-chat")).to_be_visible()
    advisor = page.locator("#model-advisor")
    goal = advisor.locator("#advisor-goal")
    use = advisor.locator("#advisor-use")
    refresh = advisor.locator("#advisor-refresh")
    name = advisor.locator("#advisor-model")
    reason = advisor.locator("#advisor-reason")
    prompt = page.locator("#prompt")

    def command():
        page.keyboard.press("Control+k")
        field = page.locator("#quick-dialog input")
        field.fill("Recommend a model")
        field.press("Enter")
        expect(page.locator("#quick-dialog")).to_be_hidden()
        expect(advisor).to_be_visible()

    def read(response):
        assert response.status == 200
        data = response.json()
        assert data["hardware"]["total_memory_gib"] == memory["total_gib"]
        assert not data["hardware"]["gpus"]
        assert data["models"] == installed
        return data["advisor"]["picks"]

    def matches(pick):
        expect(name).to_contain_text(pick["name"])
        expect(advisor.locator("#advisor-quant")).to_contain_text(pick["quant"])
        assert pick["reason"].strip()
        expect(reason).to_contain_text(pick["reason"])
        if pick["installed"] and pick["can_use"]:
            expect(use).to_be_enabled()
        else:
            expect(use).to_be_disabled()

    # Start on Home, then repeat the keyboard path with a real draft in Chat.
    with page.expect_response(SETTINGS) as first:
        shortcut = page.locator("#home-advisor")
        expect(shortcut).to_have_accessible_name("Choose model")
        shortcut.click()
    picks = read(first.value)
    expect(advisor.get_by_role("heading", name="Recommended model", exact=True)).to_be_visible()
    expect(name).to_be_in_viewport()
    # Verify the action before any Playwright click can scroll it into view.
    expect(goal).to_be_focused()
    expect(use).to_be_in_viewport(ratio=0.95)
    expect(refresh).to_be_in_viewport(ratio=0.95)
    assert advisor.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    expect(use).to_have_accessible_name("Use in chat")
    expect(refresh).to_have_accessible_name("Check again")
    expect(goal).to_have_value("balanced")
    assert picks["balanced"]["model"] == MODEL and picks["balanced"]["can_use"]
    for key in ("balanced", "fast", "coding", "balanced"):
        goal.select_option(key)
        matches(picks[key])
    assert not writes
    use.click()
    expect(page.locator("#chat-view")).to_be_visible()
    expect(page.locator("#model")).to_have_value(MODEL)
    draft = "Keep my unsent notes in this tab."
    prompt.fill(draft)
    page.set_viewport_size({"width": 1366, "height": 768})
    command()
    expect(use).to_be_enabled()

    # An unavailable profile and low free memory must both disable selection.
    def recheck():
        with page.expect_response(SETTINGS) as refreshed:
            refresh.click()
        response = refreshed.value
        assert response.request.headers.get("cache-control") == "no-cache"
        pick = read(response)[goal.input_value()]
        matches(pick)
        return pick

    installed.clear()
    assert not recheck()["installed"]
    installed.append(MODEL)
    memory["available_gib"] = 0.25
    assert not recheck()["can_use"]
    memory["available_gib"] = 6
    assert recheck()["can_use"]

    # Delay a successful recheck. A newer, failed refresh must invalidate
    # the old choice even after the stale success arrives.
    pause = True
    with page.expect_request(SETTINGS):
        refresh.click()
    expect(use).to_be_disabled()
    open_workspace(page, "home")
    pause = False
    fail = True
    with page.expect_response(SETTINGS) as failed:
        command()
    assert failed.value.status == 503
    notice = page.locator("#model-controls-notice")
    expect(notice).to_contain_text("Synthetic inventory failure")
    expect(use).to_be_disabled()
    assert len(held) == 1
    with page.expect_event(
        "requestfinished", predicate=lambda r: r.url.endswith("/model-settings")
    ):
        held.pop().continue_()
    expect(notice).to_contain_text("Synthetic inventory failure")
    expect(use).to_be_disabled()
    fail = False
    assert recheck()["can_use"]
    use.click()
    expect(prompt).to_have_value(draft)
    expect(page.locator("#model")).to_have_value(MODEL)
    open_workspace(page, "settings")
    open_section(page, "settings", "models")
    expect(advisor).to_be_visible()
    expect(use).to_be_enabled()
    # On the small machine all goals can legitimately share one result.
    # A larger synthetic CPU host lets us detect a disconnected goal picker.
    memory.update(total_gib=32, available_gib=28)
    with page.expect_response(SETTINGS) as larger:
        refresh.click()
    alternatives = read(larger.value)
    assert len({pick["model"] for pick in alternatives.values()}) > 1
    for key in ("balanced", "fast", "coding"):
        goal.select_option(key)
        matches(alternatives[key])
    expect(prompt).to_have_value(draft)
    assert not writes and not fixture.provider.received and not errors, (writes, errors)
    print("Verified model advice, goals, availability, late responses and draft retention.")


def main():
    memory = {"state": "observed", "total_gib": 8, "available_gib": 6}
    gpu = {"state": "unavailable", "devices": []}
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as stack:
        browser = stack.enter_context(pw.chromium.launch())
        stack.enter_context(
            patch.dict(os.environ, HOME=tmp, JARVIS_QWEN4_HOME=str(Path(tmp) / "qwen"))
        )
        for service in (
            "BackgroundJobs",
            "protection.Protection",
            "learning_web.LearningJobs",
            "InboxWatcher",
        ):
            stack.enter_context(patch(f"jarvis.web.{service}.start"))
        stack.enter_context(patch("jarvis.model_controls.memory_snapshot", return_value=memory))
        stack.enter_context(patch("jarvis.model_controls.gpu_snapshot", return_value=gpu))
        fixture = WebTests()
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        stack.callback(fixture.tearDown)
        page = stack.enter_context(browser.new_page(viewport={"width": 1024, "height": 576}))
        exercise(page, fixture, memory)


if __name__ == "__main__":
    main()
