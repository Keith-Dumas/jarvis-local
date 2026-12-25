"""Chromium round trip for AI apps with synthetic model output and real workspace saves."""

import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import ai_apps, prompt_studio

IDEA = "Make a short study planner with a topic, a notes box and a time choice."
CHANGE = "Rename the app to Study station."
SPEC = {
    "title": "Study desk",
    "description": "Turn your notes into a short study plan.",
    "fields": [
        {"label": "Topic", "type": "text", "options": []},
        {"label": "Notes", "type": "multiline", "options": []},
        {"label": "Time", "type": "choice", "options": ["10 minutes", "30 minutes"]},
    ],
    "actions": [{"label": "Plan session", "instruction": "Write a timed study plan."}],
}
REVISED = dict(SPEC, title="Study station")
REPLY = 'Practice: <img src=x onerror="alert(1)">. ' + "x" * 100
VALUES = ["Solar wind", "Private session notes\nAuroras", "30 minutes"]


DEVICE = {
    "id": "study-pc",
    "label": "Desk computer",
    "model": "Synthetic",
    "revision": "a" * 64,
    "online": True,
    "enabled": True,
    "busy": False,
}


def fits(dialog):
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2"), "Horizontal dialog overflow"
    expect(dialog.locator("img, script, iframe")).to_have_count(0)


def check(page, fixture, narrow):
    errors, posts, calls = [], [], []

    def start(self, *, task, device, revision, design=False):
        calls.append((task, device, revision, design))
        with self.app.lock:
            key = self.ident = secrets.token_hex(16)
            if design and len(calls) > 2:
                # Keep the last revision pending until the user stops it.
                self.result = {"status": "running"}
                return {"id": key}
            if design:
                result = {"spec": SPEC if len(calls) == 1 else REVISED}
            else:
                result = {"answer": REPLY}
            self.result = dict(status="done", seconds=0.2, tokens_per_second=12, **result)
            return {"id": key}

    def route(r):
        req = r.request
        if not req.url.startswith(fixture.server.origin + "/"):
            errors.append("Unexpected external request")
            r.abort()
            return
        path = req.url.removeprefix(fixture.server.origin + "/api/")
        if req.method == "POST":
            posts.append((path, req.post_data_json))
        if path == "agents":
            local = dict(
                id="laptop",
                kind="local",
                label="Laptop",
                enabled=True,
                online=True,
                busy=False,
                model="Synthetic",
            )
            r.fulfill(json={"agents": [local], "job": None})
        else:
            r.continue_()

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", route)
    page.set_default_timeout(6500)
    page.goto(fixture.server.origin + "/#token=" + fixture.app.token)
    open_workspace(page, "agents")
    if narrow:
        page.locator("#agent-window-toggle").click()
    task = page.locator("#agent-prompt")
    draft = "" if narrow else IDEA
    task.fill(draft)
    page.locator("#agent-build-app").click()
    dialog = page.locator("#ai-app")
    expect(dialog).to_be_visible()
    idea = dialog.locator("#ai-app-idea")
    expect(idea).to_have_value(draft)
    expect(dialog.locator("#ai-app-review")).to_be_hidden()
    fits(dialog)
    assert not posts and not calls
    outside = dialog.locator("#ai-app-standalone")
    outside.locator("summary").click()
    expect(dialog.locator("#ai-app-request")).to_have_value(re.compile("jarvis-ask"))
    fits(dialog)
    outside.locator("summary").click()
    if not draft:
        dialog.locator("#ai-app-demo").click()
        expect(dialog.locator("#ai-app-title")).to_have_text("Build Brief")
        spec = ai_apps.parse_design(dialog.locator("#ai-app-json").text_content())
        assert "headless" in spec["actions"][0]["instruction"]
        fits(dialog)
        dialog.locator("#ai-app-close").click()
        page.locator("#agent-build-app").click()
        assert not posts and not calls
        idea.fill(IDEA)
    status = dialog.locator("#ai-app-status")
    title = dialog.locator("#ai-app-title")
    with (
        patch.object(prompt_studio.Studio, "start_app", start),
        patch.object(
            prompt_studio.Studio, "devices", return_value=dict(devices=[DEVICE], paused=False)
        ),
    ):
        dialog.locator("#ai-app-design").click()
        expect(title).to_have_text(SPEC["title"])
        expect(status).to_contain_text("Ready")
        expect(dialog.locator("#ai-app-device")).to_have_value("local")
        fits(dialog)
        assert len(calls) == 1 and calls[0][3] and IDEA in calls[0][0]
        dialog.locator("#ai-app-change").fill(CHANGE)
        dialog.locator("#ai-app-revise").click()
        expect(title).to_have_text(REVISED["title"])
        assert len(calls) == 2 and calls[1][3] and CHANGE in calls[1][0]

        def run(device="local", revision=""):
            for n, value in enumerate(VALUES):
                field = dialog.locator(f"#ai-app-field-{n}")
                if n == 2:
                    field.select_option(value)
                else:
                    field.fill(value)
            count = len(calls)
            dialog.locator("#ai-app-action-0").click()
            expect(dialog.locator("#ai-app-output")).to_have_text(REPLY)
            fits(dialog)
            assert len(calls) == count + 1 and not calls[-1][3]
            assert all(value in calls[-1][0] for value in ("Solar wind", "Auroras", VALUES[2]))
            assert calls[-1][1:3] == (device, revision)

        run()
        assert not list(fixture.workspace.iterdir())
        dialog.locator("#ai-app-name").fill("study-station")
        dialog.locator("#ai-app-save").click()
        approve = dialog.locator("#ai-app-approve")
        expect(approve).to_be_visible()
        expect(dialog.locator("#ai-app-path")).to_contain_text("study-station")
        shown = dialog.locator("#ai-app-json").text_content()
        assert REVISED["title"] in shown and "Solar wind" not in shown and REPLY not in shown
        fits(dialog)
        assert not list(fixture.workspace.iterdir())
        approve.click()
        expect(status).to_contain_text("Saved")
        paths = [p for p in fixture.workspace.rglob("*") if p.is_file()]
        assert len(paths) == 1
        original = paths[0].read_text()
        assert original == shown and json.loads(shown) == REVISED
        dialog.locator("#ai-app-close").click()
        expect(dialog).to_be_hidden()
        expect(task).to_have_value(draft)
        page.locator("#agent-my-builds").click()
        shelf = page.locator("#build-shelf")
        open_button = shelf.get_by_role("button", name="Open app", exact=True)
        expect(open_button).to_be_visible()
        fits(shelf)
        shelf.get_by_role("button", name="Preview source").click()
        expect(shelf.locator(".shelf-lines")).to_contain_text(REVISED["title"])
        shelf.get_by_role("button", name="Back", exact=True).click()
        expect(open_button).to_be_visible()
        open_button.click()
        expect(title).to_have_text(REVISED["title"])
        expect(dialog.locator("#ai-app-field-0")).to_have_value("")
        expect(dialog.locator("#ai-app-field-1")).to_have_value("")
        expect(dialog).not_to_contain_text(REPLY)
        assert len(calls) == 3
        picker = dialog.locator("#ai-app-device")
        expect(picker).to_have_value("local")
        dialog.locator("#ai-app-devices").click()
        expect(picker.locator("option[value=study-pc]")).to_have_count(1)
        expect(picker).to_have_value("local")
        picker.select_option(DEVICE["id"])
        assert len(calls) == 3
        run(DEVICE["id"], DEVICE["revision"])
        assert IDEA not in calls[-1][0] and REPLY not in calls[-1][0]
        dialog.locator("#ai-app-change").fill("Add one more study method.")
        dialog.locator("#ai-app-revise").click()
        with page.expect_response("**/api/prompt-studio/cancel") as cancelled:
            dialog.locator("#ai-app-stop").click()
        assert cancelled.value.ok
        expect(status).to_contain_text("Cancelled")
        expect(title).to_have_text(REVISED["title"])
        expect(dialog.locator("#ai-app-field-0")).to_have_value(VALUES[0])
        assert calls[-1][1:] == ("local", "", True)
        assert "Solar wind" not in calls[-1][0] and REPLY not in calls[-1][0]
        assert paths[0].read_text() == original

    actions = [path for path, _ in posts if path != "prompt-studio/status"]
    assert actions == [
        "apps/design",
        "apps/design",
        "apps/run",
        "apps/save-plan",
        "apps/save",
        "builds/preview",
        "apps/open",
        "prompt-studio/devices",
        "apps/run",
        "apps/design",
        "prompt-studio/cancel",
    ], actions
    assert all(body["values"] == VALUES for path, body in posts if path == "apps/run")
    assert not fixture.provider.received and not fixture.app.approvals.pending
    assert not errors, errors


def main():
    browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": browsers}),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("unexpected worker I/O")),
        sync_playwright() as p,
    ):
        browser = p.chromium.launch()
        for width, height in [(1366, 860), (320, 640)]:
            fixture = WebTests()
            fixture.setUp()
            page = browser.new_page(viewport=dict(width=width, height=height))
            try:
                check(page, fixture, narrow=width < 600)
                print(f"Passed {width}px · design, revise, run, review, save and reopen")
            finally:
                page.close()
                fixture.tearDown()
                fixture.doCleanups()
        browser.close()


if __name__ == "__main__":
    main()
