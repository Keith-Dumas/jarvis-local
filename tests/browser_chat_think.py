"""Persistent reasoning across local request surfaces, using only synthetic data."""

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

import test_release
from browser_smoke import new_chat, open_workspace
from playwright.sync_api import expect, sync_playwright

from jarvis import model_controls, qwen4


def check(browser, width):
    fixture = test_release.WebTests()
    fixture.setUp()
    context = browser.new_context(viewport={"width": width, "height": 800})
    page = context.new_page()
    errors, writes, chats, delayed = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6500)
    page.route(
        "**/*",
        lambda r: (
            r.fallback() if r.request.url.startswith(fixture.server.origin + "/") else r.abort()
        ),
    )
    local = dict(
        id="laptop",
        kind="local",
        label="Laptop",
        enabled=True,
        online=True,
        busy=False,
        model="Synthetic",
    )
    page.route("**/api/agents", lambda r: r.fulfill(json={"agents": [local], "job": None}))
    page.route(
        "**/api/team-chat/devices",
        lambda r: r.fulfill(
            json={
                "laptop": dict(id="local", model="Qwen 4", label="Laptop", online=True),
                "devices": [],
                "paused": False,
            }
        ),
    )
    page.route("**/api/model-load", lambda r: r.abort())

    shared = dict(available=True, state="idle")
    peers = [
        dict(local, id="old", label="Older PC", revision="a" * 64),
        dict(local, id="new", label="Newer PC", revision="b" * 64, reasoning_control=True),
    ]
    page.route("**/api/shared-chat/status", lambda r: r.fulfill(json=shared))
    page.route(
        "**/api/prompt-studio/devices",
        lambda r: r.fulfill(json={"devices": peers, "paused": False}),
    )

    def save(route):
        req = route.request
        if req.method == "GET":
            route.continue_()
            return
        assert (
            req.method == "POST" and req.headers["authorization"] == "Bearer " + fixture.app.token
        )
        body = req.post_data_json
        assert body in (dict(reasoning="low"), dict(reasoning="high"))
        writes.append(body["reasoning"])
        if len(writes) == 1:
            # Simulate an immediate send before this delayed write is confirmed.
            delayed.append(route)
        elif len(writes) == 2:
            route.fulfill(status=400, json={"error": "Synthetic failure"})
        elif len(writes) == 3:
            # Let the temporary server commit, then lose the response.
            assert route.fetch().ok
            route.abort()
        else:
            route.continue_()

    def watch(request):
        if request.url.endswith("/api/chat"):
            chats.append(request.post_data_json)

    release = Event()

    def answer(*args, on_event, **kwargs):
        on_event(dict(type="inference", phase="thinking", warm=True, window=16384))
        on_event(
            dict(type="generation_stats", generated_tokens=7, tokens_per_second=22, final=False)
        )
        if not release.wait(12):
            raise TimeoutError
        on_event(dict(type="delta", text="Correct"))
        return "Correct"

    page.on("request", watch)
    page.route("**/api/reasoning", save)
    try:
        fixture.agent.settings = replace(fixture.agent.settings, auto_route=True)
        model_controls.save_policy(fixture.db, "qwen4_abliterated")
        model_controls.save_token_budget(fixture.db, 16384, 2048, native=True)
        with (
            patch.object(
                fixture.provider, "models", return_value=[qwen4.ABLITERATED_MODEL, "other"]
            ),
            patch.object(fixture.agent, "ask", side_effect=answer) as ask,
        ):
            page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
            open_workspace(page, "chat")
            think = page.locator("#chat-reasoning")
            select = page.locator("#model")
            select.select_option(qwen4.ABLITERATED_MODEL)
            expect(think).to_be_visible()
            expect(think).to_be_in_viewport(ratio=1)
            expect(think).to_have_accessible_name("Reasoning")
            expect(think).to_have_value("low")
            assert think.locator("option").all_text_contents() == ["Low", "High"]
            page.locator("#chat-builds").click()
            shelf = page.locator("#build-shelf")
            expect(shelf).to_contain_text("No builds here yet")
            shelf.get_by_role("button", name="Close").click()
            expect(shelf).to_have_count(0)
            page.locator("#prompt").fill("Compare two values")
            with page.expect_request("**/api/reasoning"):
                think.press("End")
            expect(think).to_be_disabled()
            page.locator("#send").click()
            assert not chats
            with page.expect_response("**/api/chat") as response:
                delayed.pop().continue_()
            assert response.value.status == 202
            expect(page.locator("#inference-phase")).to_contain_text("Thinking")
            expect(page.locator("#messages")).to_contain_text("22.0 tok/s")
            release.set()
            expect(think).to_be_enabled()
            expect(page.locator("#inference-phase")).to_have_count(0)
            expect(think).to_have_value("high")
            assert ask.call_count == 1
            assert (fixture.root / "reasoning-level").read_text().strip() == "high"
            assert len(chats) == 1 and "think" not in chats[0] and "reasoning" not in chats[0]
            select.select_option("other")
            expect(think).to_be_hidden()
            select.select_option(qwen4.ABLITERATED_MODEL)
            expect(think).to_be_visible()
            new_chat(page)
            expect(think).to_have_value("high")
            page.reload()
            open_workspace(page, "chat")
            expect(think).to_be_visible()
            expect(think).to_have_value("high")
            assert writes == ["high"]
            think.select_option("low")
            notice = page.locator("#chat-view .reasoning-control [role=status]")
            expect(notice).to_contain_text("Try again")
            expect(think).to_be_enabled()
            expect(think).to_have_value("high")
            think.select_option("low")
            expect(think).to_be_enabled()
            expect(think).to_have_value("low")
            expect(notice).to_be_empty()
            assert (fixture.root / "reasoning-level").read_text().strip() == "low"
            page.locator("#open-model-chat").click()
            team = page.locator("#mc-reasoning")
            expect(team).to_be_visible()
            expect(team).to_have_value("low")
            assert page.locator("#model-chat").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            team.select_option("high")
            expect(team).to_be_enabled()
            page.locator('#mc-modes [data-mode="shared"]').click()
            expect(page.locator("#mc-consent")).to_be_visible()
            expect(team).to_be_hidden()
            shared["reasoning_control"] = True
            page.locator("#mc-refresh").click()
            expect(team).to_be_visible()
            expect(team).to_have_value("high")
            team.select_option("low")
            expect(team).to_be_enabled()
            page.locator('#mc-modes [data-mode="one"]').click()
            page.locator("#open-remote-chat").click()
            pc = page.locator("#remote-device")
            expect(pc).to_have_value("old")
            remote = page.locator("#remote-reasoning")
            expect(remote).to_be_hidden()
            pc.select_option("new")
            expect(remote).to_be_visible()
            expect(remote).to_have_value("low")
            assert page.locator("#remote-chat").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            remote.select_option("high")
            expect(remote).to_be_enabled()
            pc.select_option("old")
            expect(remote).to_be_hidden()
            page.locator("#remote-close").click()
            expect(think).to_have_value("high")
            open_workspace(page, "agents")
            agent = page.locator("#agent-reasoning")
            expect(agent).to_be_visible()
            assert page.locator("#agent-mode").evaluate("m=>m.clientWidth>=120")
            expect(agent).to_have_value("high")
            agent.select_option("low")
            expect(agent).to_be_enabled()
            page.locator("#agent-prompt").fill("Create an example.py file that prints 55")
            page.locator("#agent-build-here").click()
            build = page.locator("#build-reasoning")
            expect(build).to_have_value("low")
            expect(build).to_be_visible()
            build.select_option("high")
            expect(build).to_be_enabled()
            assert (fixture.root / "reasoning-level").read_text().strip() == "high"
            assert page.locator("#agent-builder").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            page.keyboard.press("Escape")
            expect(agent).to_have_value("high")
            open_workspace(page, "chat")
            expect(think).to_have_value("high")
            assert writes == ["high", "low", "low", "high", "low", "high", "low", "high"]
            other = page.context.new_page()
            try:
                other.goto(fixture.server.origin + "/#token=" + fixture.app.token)
                open_workspace(other, "chat")
                secondary = other.locator("#chat-reasoning")
                expect(secondary).to_have_value("high")
                secondary.select_option("low")
                expect(secondary).to_be_enabled()
                expect(think).to_have_value("low")
                (fixture.root / "reasoning-level").write_text("high\n")
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(think).to_have_value("high")
            finally:
                other.close()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            assert not errors, errors
    finally:
        release.set()
        context.close()
        fixture.tearDown()
        fixture.doCleanups()


if __name__ == "__main__":
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": cache}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width in (1366, 320):
            check(browser, width)
        browser.close()
    print("Saved reasoning passed across personal chat, agents, builds and model chat.")
