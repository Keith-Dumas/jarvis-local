"""Stop during a delayed preference write. No generation requests reach a server."""

import os
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import model_controls, qwen4


def check(browser):
    fixture = WebTests()
    fixture.setUp()
    page = browser.new_page(viewport={"width": 1366, "height": 800})
    page.set_default_timeout(5000)
    errors, delayed, agent_requests = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    local = dict(
        id="laptop",
        kind="local",
        label="Laptop",
        enabled=True,
        online=True,
        busy=False,
        model="Synthetic",
    )
    peer = dict(local, id="pc", label="PC", revision="a" * 64, reasoning_control=True)
    fixtures = {
        "agents": {"agents": [local], "job": None},
        "prompt-studio/devices": {"devices": [peer], "paused": False},
        "shared-chat/status": dict(available=True, reasoning_control=True, state="idle"),
    }

    def intercept(route):
        request = route.request
        path = request.url.removeprefix(fixture.server.origin + "/api/")
        if not request.url.startswith(fixture.server.origin + "/"):
            errors.append("Unexpected external request")
            route.abort()
        elif path in fixtures:
            route.fulfill(json=fixtures[path])
        elif request.method == "GET":
            route.continue_()
        elif path == "reasoning":
            delayed.append(route)
        elif path == "agents/run":
            agent_requests.append(request.post_data_json)
            route.fulfill(status=400, json={"error": "Synthetic task received"})
        else:
            errors.append("Unexpected request to " + path)
            route.abort()

    locate = page.locator

    @contextmanager
    def saving(selector):
        picker = locate(selector)
        expect(picker).to_be_enabled()
        target = "low" if picker.input_value() == "high" else "high"
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/reasoning")):
            picker.select_option(target)
        expect(picker).to_be_disabled()
        yield
        assert len(delayed) == 1
        delayed.pop().continue_()
        expect(locate("#chat-reasoning")).to_be_enabled()
        expect(locate("#chat-reasoning")).to_have_value(target)
        assert not errors, errors

    page.route("**/*", intercept)
    message = "Compare two numbers."
    try:
        fixture.agent.settings = replace(fixture.agent.settings, auto_route=True)
        model_controls.save_policy(fixture.db, "qwen4_abliterated")
        with patch.object(fixture.provider, "models", return_value=[qwen4.ABLITERATED_MODEL]):
            page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
            open_workspace(page, "chat")
            locate("#prompt").fill(message)
            with saving("#chat-reasoning"):
                locate("#send").click()
                locate("#stop").click()
            expect(locate("#prompt")).to_have_value(message)

            locate("#open-model-chat").click()
            for mode in ["one", "shared"]:
                if mode == "shared":
                    locate('#mc-modes [data-mode="shared"]').click()
                    locate("#mc-consent").check()
                locate("#mc-input").fill(message)
                with saving("#mc-reasoning"):
                    locate("#mc-send").click()
                    locate("#mc-stop").click()
                expect(locate("#mc-input")).to_have_value(message)
                expect(locate("#mc-turns")).to_be_empty()
                locate("#mc-input").fill("")
            locate('#mc-modes [data-mode="one"]').click()
            locate("#open-remote-chat").click()
            expect(locate("#remote-device")).to_have_value("pc")
            for stop in ["#remote-stop", "#remote-close"]:
                locate("#remote-input").fill(message)
                with saving("#remote-reasoning"):
                    locate("#remote-send").click()
                    locate(stop).click()
                if stop == "#remote-stop":
                    expect(locate("#remote-input")).to_have_value(message)
            expect(locate("#remote-chat")).to_have_count(0)

            with saving("#chat-reasoning"):
                if not locate("#prompt-studio-open").is_visible():
                    locate("#workspace-more").click()
                locate("#prompt-studio-open").click()
                locate("#prompt-studio-idea").fill(message)
                locate("#prompt-studio-start").click()
                locate("#prompt-studio-cancel").click()
            locate("#prompt-studio-close").click()

            open_workspace(page, "agents")
            panel = locate("#agent-panel")
            task = locate("#agent-prompt")
            task.fill(message)
            run = panel.get_by_role("button", name="Run task", exact=True)
            with saving("#agent-reasoning"):
                run.click()
                panel.get_by_role("button", name="Cancel task").click()
            expect(run).to_be_enabled()
            expect(task).to_have_value(message)
            assert not agent_requests
            # A queued task the user leaves alone must still be sent once.
            with saving("#agent-reasoning"):
                run.click()
                expect(panel.get_by_role("button", name="Cancel task")).to_be_enabled()
                assert not agent_requests
            expect(panel).to_contain_text("Synthetic task received")
            assert [body["prompt"] for body in agent_requests] == [message]
            locate("#agent-build-here").click()
            build = locate("#agent-builder")
            with saving("#build-reasoning"):
                build.get_by_role("button", name="Start build").click()
                build.get_by_role("button", name="Stop build").click()
            expect(locate("#agent-builder-stage")).to_contain_text("Stopped before sending")
            build.get_by_role("button", name="Close").click()

            with saving("#agent-reasoning"):
                locate("#agent-build-app").click()
                locate("#ai-app-design").click()
                locate("#ai-app-stop").click()
            locate("#ai-app-close").click()
            task.fill("")
            with saving("#agent-reasoning"):
                locate("#agent-build-app").click()
                locate("#ai-app-demo").click()
                locate("#ai-app-field-0").fill(message)
                locate("#ai-app-field-1").select_option("Browser")
                locate("#ai-app-action-0").click()
                locate("#ai-app-stop").click()
            expect(locate("#ai-app-status")).to_contain_text("Cancelled")
            assert not errors, errors
    finally:
        page.close()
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
        check(browser)
        browser.close()
    print("Queued cancellation passed across chat, PCs, builds, agents, writers and apps.")
