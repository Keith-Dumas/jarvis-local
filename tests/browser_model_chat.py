"""Exercise model chat in Chromium with synthetic replies and a disposable JARVIS home."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import qwen4


def check(page, fixture, captures):
    errors, calls = [], []
    pc = dict(
        id="oak",
        label="Oak",
        model="Test 9B",
        context_tokens=16384,
        online=True,
        enabled=True,
        busy=False,
        revision="a" * 64,
    )
    other = dict(pc, id="elm", label="Elm", model="Test 12B", revision="b" * 64, power="managed")
    laptop = dict(id="local", model="Qwen 4 35B", label="Laptop", online=True)
    peers = [pc, dict(other, enabled=False, online=False, reason="Elm is offline.")]
    literal = 'Literal <img src="x" onerror="alert(1)">'
    result = {}
    shared = dict(available=True, state="idle", stage="", answer="", id="")
    launched = []
    role_reads, role_changes, pending = [], [], []
    managed = dict(other, state="paused", power="managed")

    def roles_api(route):
        request = route.request
        assert request.headers["authorization"] == "Bearer " + fixture.app.token
        if request.method == "GET":
            role_reads.append(request.url)
            if request.url.endswith("/api/compute/role"):
                return route.fulfill(json=dict(devices=[], remote_paused=False))
            return route.fulfill(json=dict(pcs=[managed], issues=[]))
        assert request.url.endswith("/api/agents/inventory")
        body = request.post_data_json
        kind = ("check", "enable", "disable")[len(role_changes)]
        assert body == dict(agent=other["id"], action=kind, revision=managed["revision"])
        role_changes.append(kind)
        if kind == "check":
            return route.fulfill(json=dict(message="Verified. Still paused."))
        if kind == "enable":
            pending.append(route)
            return
        # Simulate a failed stop. The client must refresh, never retry the POST.
        route.fulfill(status=400, json=dict(error="Busy <svg>. Finish the current job."))

    def intercept(route):
        req = route.request
        group, action = req.url.split("/api/")[-1].split("/")
        assert (
            req.method == "POST" and req.headers["authorization"] == "Bearer " + fixture.app.token
        )
        body = req.post_data_json
        calls.append((group, action, body))
        if group == "shared-chat":
            if action == "ask":
                shared.update(id=str(len(calls)), state="ready", answer="Together")
            elif action == "close":
                shared.update(id="", state="idle", answer="")
            route.fulfill(json=shared)
            return
        if action == "devices":
            assert body == {}
            route.fulfill(json=dict(devices=peers, laptop=laptop, paused=False))
        elif action == "start":
            if body["message"] == "Keep my follow-up":
                return route.fulfill(
                    status=400,
                    json=dict(error="PC unavailable. Refresh the list or choose the laptop."),
                )
            launched.append(body)
            ident = "job-" + str(len(launched))
            rows = [dict(id="local", status="done", answer=literal, tokens_per_second=20.1)]
            if body["devices"]:
                rows.extend(
                    [
                        dict(id="oak", status="done", answer="Oak reply", omitted=1),
                        dict(id="elm", status="error", message="Elm timed out"),
                    ]
                )
            result.update(status="partial" if body["devices"] else "done", results=rows)
            if body.get("parallel"):
                rows[2] = dict(id="elm", status="done", answer="Elm reply")
                rows.append(dict(id="synthesis", label="Laptop summary", status="waiting"))
                result.update(status="running")
            if body["message"] == "stop me":
                result.update(
                    status="running",
                    results=[
                        dict(id="local", status="waiting", message="Waiting for laptop model…")
                    ],
                )
            route.fulfill(json=dict(id=ident))
        elif action == "status":
            route.fulfill(json=result)
        elif action == "cancel":
            result.update(
                status="cancelled",
                results=[dict(id=row["id"], status="cancelled") for row in result["results"]],
            )
            route.fulfill(json=result)
        elif action == "forget":
            route.fulfill(json=dict(status="forgotten"))
        else:
            errors.append(action)
            route.abort()

    def capture(name):
        panel = page.locator("#model-chat")
        assert panel.evaluate("p=>p.scrollWidth<=p.clientWidth+1")
        assert panel.locator("#mc-log").evaluate("p=>p.scrollWidth<=p.clientWidth+1")
        assert panel.locator("#mc-send").evaluate(
            "p=>p.scrollWidth<=p.clientWidth+1 && p.clientHeight<52"
        )
        if captures:
            panel.screenshot(path=str(captures / f"{name}-{page.viewport_size['width']}.png"))

    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(
        "**/*",
        lambda r: (
            r.fallback() if r.request.url.startswith(fixture.server.origin + "/") else r.abort()
        ),
    )
    page.route("**/api/team-chat/**", intercept)
    page.route("**/api/shared-chat/**", intercept)
    page.route("**/api/agents/inventory", roles_api)
    page.route("**/api/compute/role", roles_api)
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill("Do not send this private draft")
    page.locator("#open-model-chat").click()
    panel = page.locator("#model-chat")
    text = panel.locator("#mc-input")
    send = panel.locator("#mc-send")
    independent = panel.locator("#mc-independent")
    parallel = panel.locator("#mc-parallel")
    expect(parallel).to_be_hidden()
    expect(text).to_have_value("")
    expect(send).to_be_disabled()
    capture("one")
    assert not calls
    three = panel.locator('[data-mode="three"]')
    text.fill("Unsent laptop-only draft")
    three.click()
    expect(panel.locator("#mc-confirm")).to_be_visible()
    expect(panel.locator("#mc-confirm-text")).to_contain_text("Together")
    panel.locator("#mc-keep").click()
    expect(text).to_have_value("Unsent laptop-only draft")
    expect(panel.locator('[data-mode="one"]')).to_have_attribute("aria-pressed", "true")
    assert not calls
    text.fill("Question 1")
    text.press("Enter")
    expect(panel.locator("article p")).to_have_text(literal)
    expect(panel.locator("img")).to_have_count(0)
    expect(panel).to_contain_text("20.1 tok/s")
    assert launched == [dict(devices=[], message="Question 1")]
    text.fill("Question 2")
    send.click()
    expect(panel.locator("article")).to_have_count(2)
    expect(send).to_be_visible()
    assert launched[-1]["previous"] == "job-1"
    three.click()
    page.keyboard.press("Escape")
    expect(panel.locator("article")).to_have_count(2)
    three.click()
    panel.locator("#mc-proceed").click()
    expect(panel).to_contain_text("Offline or busy")
    expect(panel.locator("#mc-power-elm")).to_have_text("Load AI")
    expect(independent).to_be_checked()
    assert "context tokens" in panel.locator(".mc-device").nth(1).get_attribute("title")
    expect(panel.locator("#mc-detail")).to_contain_text("at once")
    text.fill("Independent")
    expect(send).to_be_enabled()
    expect(panel.locator("#mc-style-hint")).to_contain_text("2 separate replies")
    # A device appearing after an empty roster cannot adopt an existing draft.
    original = peers.copy()
    peers.clear()
    panel.locator("#mc-refresh").click()
    expect(panel.locator("#mc-alert")).to_contain_text("add another computer")
    expect(send).to_be_disabled()
    peers.extend(original)
    panel.locator("#mc-refresh").click()
    expect(panel.locator("#mc-devices input")).to_have_count(2)
    expect(panel.locator("#mc-devices input").first).not_to_be_checked()
    expect(send).to_be_disabled()
    panel.locator("#mc-devices input").first.check()
    expect(send).to_be_enabled()
    assert not role_reads
    roles = page.locator("#pc-roles")
    manage = panel.locator("#mc-manage")
    done = roles.get_by_role("button", name="Done")
    manage.click()
    expect(roles).to_contain_text("separate server utilities")
    expect(roles).to_contain_text("AI paused")
    roles.get_by_role("button", name="Check").click()
    expect(roles).to_contain_text("Still paused")
    with page.expect_request(
        lambda req: req.method == "POST" and req.url.endswith("/agents/inventory")
    ):
        roles.get_by_role("button", name="Start AI").click()
    expect(roles).to_contain_text("You can close this window")
    expect(roles.get_by_role("button", name="Start AI")).to_have_count(0)
    done.click()
    expect(text).to_have_value("Independent")
    expect(page.locator("#chat-view")).to_be_visible()
    manage.click()
    expect(roles).to_contain_text("Starting and checking AI")
    expect(roles.get_by_role("button", name="Start AI")).to_have_count(0)
    expect(roles.get_by_role("button", name="Retry stop")).to_have_count(0)
    managed.update(state="enabled")
    peers[1] = other
    with page.expect_request("**/api/team-chat/devices"):
        pending.pop().fulfill(json=dict(message="Started."))
    expect(roles.get_by_role("button", name="Stop AI")).to_be_enabled()
    done.click()
    assert role_changes == ["check", "enable"] and len(launched) == 2
    expect(panel.locator("#mc-power-elm")).to_have_text("Unload AI")
    expect(send).to_be_enabled()
    # Returning machines must not silently receive this draft.
    expect(panel.locator("#mc-devices input").last).not_to_be_checked()
    panel.locator("#mc-devices input").last.check()
    # Additional PCs must not clear the selection. Removing a third PC
    # must not opt a deliberately deselected PC back into this draft.
    peers.append(dict(pc, id="ash", label="Ash", revision="d" * 64))
    panel.locator("#mc-refresh").click()
    boxes = panel.locator("#mc-devices input")
    expect(boxes).to_have_count(3)
    expect(boxes.first).to_be_checked()
    expect(boxes.nth(1)).to_be_checked()
    expect(boxes.last).not_to_be_checked()
    boxes.nth(1).uncheck()
    peers.pop()
    panel.locator("#mc-refresh").click()
    expect(boxes).to_have_count(2)
    expect(boxes.last).not_to_be_checked()
    expect(send).to_be_enabled()
    boxes.last.check()
    expect(send).to_be_enabled()
    # A registration with the same label and ID may now be a different PC.
    # Even two refreshes must not silently retarget the current draft.
    peers[1] = dict(other, revision="c" * 64)
    for _ in range(2):
        panel.locator("#mc-refresh").click()
        expect(panel.locator("#mc-alert")).to_contain_text("registration changed")
        expect(send).to_be_disabled()
        expect(text).to_have_value("Independent")
    expect(boxes).to_have_count(2)
    expect(boxes.first).to_be_checked()
    expect(boxes.last).not_to_be_checked()
    boxes.last.check()
    expect(send).to_be_enabled()
    capture("three")
    send.click()
    expect(panel.locator("article")).to_have_count(3)
    expect(panel).to_contain_text("Elm timed out")
    expect(panel).to_contain_text("Oak reply")
    expect(panel).to_contain_text("1 earlier turn omitted")
    assert launched[-1] == dict(
        devices=[dict(id=p["id"], revision=p["revision"]) for p in peers], message="Independent"
    )
    text.fill("Keep the conversation here.")
    manage.click()
    roles.get_by_role("button", name="Stop AI").click()
    expect(roles).to_contain_text("Busy <svg>")
    expect(roles.get_by_role("button", name="Stop AI")).to_be_enabled()
    expect(roles.locator("svg")).to_have_count(0)
    done.click()
    expect(panel).to_contain_text("Oak reply")
    expect(text).to_have_value("Keep the conversation here.")
    expect(send).to_be_enabled()
    assert role_changes == ["check", "enable", "disable"] and len(launched) == 3
    # Follow-up fails after the original PCs answer. Refresh must work without
    # discarding the conversation or letting another PC take its place.
    draft = "  Keep my follow-up\n"
    text.fill(draft)
    send.click()
    expect(panel.locator("#mc-alert")).to_contain_text("PC unavailable")
    expect(text).to_have_value(draft)
    refresh = panel.get_by_role("button", name="Refresh", exact=True)
    missing = peers.pop()
    refresh.click()
    expect(panel.locator("#mc-alert")).to_contain_text("missing")
    expect(send).to_be_disabled()
    peers.append(dict(missing, revision="e" * 64))
    refresh.click()
    expect(boxes).to_have_count(2)
    expect(boxes.last).not_to_be_checked()
    expect(boxes.last).to_be_disabled()
    expect(send).to_be_disabled()
    peers[-1] = missing
    refresh.click()
    expect(send).to_be_enabled()
    expect(boxes.last).to_be_checked()
    expect(text).to_have_value(draft)
    expect(panel.locator("article")).to_have_count(3)
    panel.locator('[data-mode="one"]').click()
    expect(panel.locator("#mc-confirm-text")).to_contain_text("Only the draft moves")
    panel.locator("#mc-keep").click()
    expect(text).to_have_value(draft)
    assert len(launched) == 3
    text.fill("")
    capture("replies")
    with page.expect_download() as download:
        panel.locator("#mc-save").click()
    saved = download.value.path().read_text()
    assert "Oak reply" in saved and "Independent" in saved and "Question 1" not in saved
    expect(parallel).to_be_disabled()
    expect(panel.locator("#mc-style-hint")).to_contain_text("New chat")
    panel.locator("#mc-new").click()
    with page.expect_response("**/api/team-chat/devices"):
        panel.locator("#mc-proceed").click()
    expect(panel.locator("article")).to_have_count(0)
    expect(panel.locator("#mc-devices input:checked")).to_have_count(2)
    text.fill("Parallel question")
    parallel.check()
    expect(text).to_have_value("Parallel question")
    expect(panel.locator("#mc-detail")).to_contain_text("Only the laptop")
    expect(send).to_be_enabled()
    assert len(launched) == 3
    capture("parallel-ready")
    send.click()
    summary = panel.locator(".mc-synthesis p")
    expect(summary).to_contain_text("Waiting for the three replies")
    expect(independent).to_be_disabled()
    expect(panel.locator("#mc-alert")).to_have_text("3 of 3 answers ready")
    assert launched[-1] == dict(
        devices=launched[-2]["devices"], message="Parallel question", parallel=True
    )
    result["results"][-1].update(status="running", message="Reading replies")
    expect(summary).to_have_text("Reading replies")
    expect(panel.locator("#mc-alert")).to_contain_text("combining")
    result["results"][-1].update(status="done", answer="Combined answer")
    result.update(status="done")
    expect(panel.locator("article p")).to_have_text(
        [literal, "Oak reply", "Elm reply", "Combined answer"]
    )
    expect(panel.locator("img")).to_have_count(0)
    expect(independent).to_be_disabled()
    expect(send).to_be_visible()
    assert panel.locator(".mc-synthesis").evaluate(
        "card=>Math.abs(card.offsetWidth-card.parentElement.clientWidth)<=1"
    )
    capture("parallel")
    with page.expect_download() as download:
        panel.locator("#mc-save").click()
    assert download.value.suggested_filename.startswith("JARVIS-parallel-")
    saved = download.value.path().read_text()
    assert all(
        s in saved for s in [literal, "Oak reply", "Elm reply", "Laptop summary\nCombined answer"]
    )
    assert "Independent" not in saved and "private draft" not in saved
    text.fill("Keep going")
    send.click()
    expect(panel.locator("article")).to_have_count(8)
    expect(panel.locator("#mc-alert")).to_have_text("3 of 3 answers ready")
    assert launched[-1] == dict(
        devices=launched[-2]["devices"], message="Keep going", parallel=True, previous="job-4"
    )
    result["results"][-1].update(status="error", message="Review unavailable")
    result.update(status="partial")
    expect(panel.locator("#mc-alert")).to_contain_text("No laptop summary")
    expect(panel.locator(".mc-turn").last.locator("article p")).to_have_text(
        [literal, "Oak reply", "Elm reply", "Review unavailable"]
    )
    text.fill("A partial review")
    send.click()
    expect(panel.locator("#mc-alert")).to_have_text("3 of 3 answers ready")
    result["results"][2] = dict(id="elm", status="error", message="Elm fell offline")
    result["results"][-1].update(status="done", answer="Two answers combined")
    result.update(status="partial")
    expect(panel.locator("#mc-alert")).to_contain_text("available replies")
    expect(panel.locator(".mc-turn").last.locator("article p")).to_have_text(
        [literal, "Oak reply", "Elm fell offline", "Two answers combined"]
    )
    text.fill("Stop the review")
    send.click()
    expect(panel.locator("#mc-alert")).to_have_text("3 of 3 answers ready")
    result["results"][-1].update(status="running", message="Reading replies")
    expect(panel.locator("#mc-alert")).to_contain_text("combining")
    panel.locator("#mc-stop").click()
    expect(panel.locator("#mc-alert")).to_have_text("Stopped.")
    expect(text).to_have_value("Stop the review")
    expect(panel.locator(".mc-turn").last.locator("article p")).to_have_text(["Stopped"] * 4)
    expect(panel.locator(".mc-synthesis p").first).to_have_text("Combined answer")
    expect(independent).to_be_disabled()
    panel.locator("#mc-new").click()
    panel.locator("#mc-proceed").click()
    independent.check()
    expect(independent).to_be_checked()
    expect(panel.locator("article")).to_have_count(0)
    expect(text).to_have_value("")
    text.fill("Use the PCs")
    panel.locator('[data-mode="shared"]').click()
    expect(panel.locator("#mc-confirm-text")).to_contain_text("Shared model")
    panel.locator("#mc-proceed").click()
    expect(parallel).to_be_hidden()
    expect(text).to_have_value("Use the PCs")
    assert not any(a == "ask" for _, a, _ in calls)
    expect(send).to_be_disabled()
    panel.locator("#mc-consent").check()
    capture("shared")
    send.click()
    expect(panel.locator("article p")).to_have_text("Together")
    text.fill("Carry on")
    send.click()
    expect(panel.locator("article p")).to_have_text(["Together", "Together"])
    reqs = [body for _, a, body in calls if a == "ask"]
    assert reqs[0] == dict(confirmed=True, messages=[dict(role="user", content="Use the PCs")])
    assert set(reqs[1]) == {"messages", "id"} and reqs[1]["messages"][1]["content"] == "Together"
    # A shared draft can exceed the laptop limit. Preserve it, explain why
    # Send is unavailable and only submit the user's edited version.
    long_draft = "x" * 8002
    text.fill(long_draft)
    panel.locator('[data-mode="one"]').click()
    expect(panel.locator("#mc-confirm-text")).to_contain_text("Only the draft moves")
    panel.locator("#mc-proceed").click()
    expect(text).to_have_value(long_draft)
    expect(panel.locator("#mc-count")).to_be_visible()
    expect(panel.locator("#mc-count")).to_contain_text("Shorten by 2 characters")
    expect(send).to_be_disabled()
    expect(panel.locator("article")).to_have_count(0)
    assert long_draft not in str(calls)
    expect(panel.locator('[data-mode="one"]')).to_have_attribute("aria-pressed", "true")
    assert any(a == "close" for _, a, _ in calls)
    text.fill("stop me")
    send.click()
    expect(panel.locator("#mc-alert")).to_contain_text("Your message is queued")
    assert launched[-1] == dict(devices=[], message="stop me")
    panel.locator("#mc-stop").click()
    expect(panel.locator("#mc-alert")).to_have_text("Stopped.")
    expect(text).to_have_value("stop me")
    # Moving a laptop draft into Together requires a fresh recipient choice.
    # A subsequent failed follow-up can be moved back without replaying history.
    three.click()
    panel.locator("#mc-proceed").click()
    expect(text).to_have_value("stop me")
    expect(boxes).to_have_count(2)
    expect(panel.locator("#mc-devices input:checked")).to_have_count(0)
    expect(send).to_be_disabled()
    boxes.first.check()
    text.fill("One extra PC")
    send.click()
    expect(panel).to_contain_text("Oak reply")
    text.fill(draft)
    send.click()
    expect(panel.locator("#mc-alert")).to_contain_text("PC unavailable")
    attempts = len([a for _, a, _ in calls if a == "start"])
    panel.locator('[data-mode="one"]').click()
    panel.locator("#mc-proceed").click()
    expect(panel.locator('[data-mode="one"]')).to_have_attribute("aria-pressed", "true")
    expect(text).to_have_value(draft)
    expect(send).to_be_enabled()
    expect(panel.locator("article")).to_have_count(0)
    assert len([a for _, a, _ in calls if a == "start"]) == attempts
    text.fill("Laptop retry")
    send.click()
    expect(panel.locator("article p")).to_have_text(literal)
    assert launched[-1] == dict(devices=[], message="Laptop retry")
    panel.locator("#mc-close").click()
    panel.locator("#mc-proceed").click()
    expect(panel).to_be_hidden()
    expect(page.locator("#prompt")).to_have_value("Do not send this private draft")
    expect(panel.locator("article")).to_have_count(0)
    expect(text).to_have_value("")
    assert "private draft" not in str(calls) and "laptop-only draft" not in str(calls)
    assert not page.evaluate(
        "JSON.stringify([localStorage, sessionStorage]).includes('Independent')"
    )
    assert not errors, errors


def main():
    captures = os.getenv("JARVIS_SYNTHETIC_SCREENSHOTS")
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        fixture = WebTests()
        fixture.setUp()
        try:
            browser = p.chromium.launch()
            with patch.object(
                fixture.app.agent.ollama, "models", return_value=[qwen4.ABLITERATED_MODEL]
            ):
                for width, height in [(1440, 930), (320, 640), (390, 844)]:
                    page = browser.new_page(
                        viewport=dict(width=width, height=height), accept_downloads=True
                    )
                    check(page, fixture, Path(captures) if captures else None)
                    page.close()
            browser.close()
        finally:
            fixture.tearDown()
            fixture.doCleanups()
    print(
        "Verified Independent and Parallel, laptop summary, shared model, separate follow-ups, offline gating, partial results, save, cancellation and draft isolation."
    )


if __name__ == "__main__":
    main()
