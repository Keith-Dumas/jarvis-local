"""Browser checks for explicit OpenAI coordination using only simulated requests."""

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from showcase import demo_server
from verify_agents_ui import LOCAL, REMOTE, RUNTIME, UNSAFE
from verify_projects_ui import open_workspace

from jarvis import agents, openai_lead

MODELS = ["gpt-5.4-mini", "gpt-6.3-astra"]
KEY = "sk-" + "synthetic" * 4
PRIVATE = "This private chat draft must stay out of agent tasks"


class Fixture:
    """Serve fake key management and agent results without a real model or worker."""

    def __init__(self, server):
        self.server = server
        self.runs = []
        self.actions = []
        self.errors = []
        self.reject = False
        self.roster = dict(
            agents=[dict(LOCAL, id="local"), dict(REMOTE, label="Studio PC")],
            installed=True,
            job=None,
        )
        self.job = None

    def session(self, value):
        self.roster["openai"] = dict(
            configured=bool(value), session=value, models=MODELS, expires_in_s=3600 if value else 0
        )

    def route(self, route):
        req = route.request
        if not req.url.startswith(self.server.origin + "/"):
            self.errors.append("An external request was attempted")
            route.abort()
            return
        path = req.url[len(self.server.origin) :]
        assert KEY not in path and KEY not in str(req.headers)
        if path != "/api/agents/openai":
            assert KEY not in (req.post_data or "")
        if path == "/api/runtime":
            route.fulfill(json=RUNTIME)
        elif not path.startswith("/api/agents"):
            route.continue_()
        elif req.method == "GET":
            if path == "/api/agents":
                route.fulfill(json=self.roster)
            else:
                assert path == "/api/agents/job?id=" + self.job["id"]
                route.fulfill(json=self.job)
        else:
            assert req.method == "POST"
            assert req.headers["authorization"] == "Bearer " + self.server.app.token
            body = req.post_data_json
            if path == "/api/agents/openai":
                self.actions.append(body["action"])
                if body["action"] == "connect":
                    assert body == dict(action="connect", key=KEY)
                    if self.reject:
                        # Simulate a proxy echoing the submitted credential.
                        route.fulfill(status=400, json={"error": "Invalid key " + KEY})
                        return
                    self.session("synthetic-session")
                else:
                    assert body == dict(action="forget")
                    self.session(None)
                route.fulfill(json=self.roster["openai"])
            else:
                assert path == "/api/agents/run"
                assert PRIVATE not in req.post_data
                self.runs.append(body)
                result = "Answer " + str(len(self.runs)) + " " + UNSAFE
                rows = [dict(agent="local", answer="Laptop draft")]
                job = dict(
                    id="test" + str(len(self.runs)),
                    mode=body["mode"],
                    stage="Complete",
                    answer=result,
                    status="done",
                    results=rows,
                    requests=[],
                )
                if body["mode"] == "openai":
                    roles = {"local": "Reasoning"}
                    # One astral character counts as one character in the review packet.
                    rows[0]["answer"] = "a" * 4499 + "📖"
                    rows.insert(0, dict(agent="planner", answer="Reasoning", planning=True))
                    if body["agents"]:
                        roles["helper"] = "Verification"
                        rows.append(dict(agent="helper", answer="Worker " + UNSAFE + "b" * 4500))
                    rows.append(
                        dict(agent="synthesis", answer=result, input_tokens=72, generated_tokens=10)
                    )
                    job.update(
                        cloud_model=body["cloud_model"],
                        assignment_source="openai",
                        assignments=roles,
                    )
                self.job = self.roster["job"] = job
                route.fulfill(json={"id": job["id"]})


def verify_layout(*locators):
    for element in locators:
        expect(element).to_be_visible()
        assert element.evaluate("el => el.scrollWidth <= el.clientWidth + 2"), str(element)


def exercise(page, server):
    fixture = Fixture(server)
    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: fixture.errors.append(str(error)))
    page.route("**/*", fixture.route)
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill(PRIVATE)
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    editor = panel.locator("#agent-prompt")
    mode = panel.locator("#agent-mode")
    option = mode.locator('option[value="openai"]')
    config = panel.locator("#agent-openai")
    key = panel.locator("#agent-openai-key")
    model = panel.locator("#agent-openai-model")
    connect = panel.locator("#agent-openai-connect")
    forget = panel.locator("#agent-openai-forget")
    review = page.locator("#agent-openai-review")
    confirm = review.locator("#agent-openai-confirm")
    run = panel.locator("button[type=submit]").first
    tools = panel.locator(".agent-access input")
    refresh = panel.locator("#refresh-agents")
    peer = panel.locator('.agent-picks [data-device="helper"]')
    final = panel.locator(".agent-final")

    def key_cleared():
        expect(key).to_have_value("")
        assert KEY not in page.url
        assert KEY not in page.evaluate(
            "JSON.stringify([localStorage, sessionStorage, document.body.outerHTML])"
        )

    # A server without cloud support cannot accidentally receive credentials.
    expect(panel.locator("#agent-status")).to_have_text("2 of 2 ready")
    expect(mode).to_have_value("solo")
    expect(option).to_have_count(0)
    fixture.session(None)
    refresh.click()
    expect(option).to_have_count(1)
    expect(mode).to_have_value("solo")
    expect(config).to_be_hidden()
    editor.fill("Review this fictional note. " + UNSAFE)
    mode.select_option("parallel")
    peer.click()
    tools.check()
    mode.select_option("openai")
    expect(tools).not_to_be_checked()
    expect(tools).to_be_disabled()
    expect(run).to_be_disabled()
    expect(key).to_have_attribute("type", "password")
    expect(key).to_have_attribute("autocomplete", "off")
    expect(config).to_contain_text("billed separately")
    expect(config.locator("#agent-openai-link")).to_have_attribute(
        "href", "https://platform.openai.com/api-keys"
    )
    key.fill(KEY)
    key.press("Enter")
    mode.select_option("solo")
    key_cleared()
    assert not fixture.actions and not fixture.runs
    mode.select_option("openai")
    key.fill(KEY)
    connect.click()
    expect(forget).to_be_visible()
    expect(run).to_be_enabled()
    expect(run).to_contain_text("Review & send")
    key_cleared()
    expect(model).to_have_value(MODELS[0])
    assert fixture.actions == ["connect"] and not fixture.runs

    # A shortcut and the submit button both require explicit per-task approval.
    # Ensure sending the laptop draft works even with zero optional workers.
    expect(panel.locator("#agent-roster input:checked")).to_have_count(0)
    editor.press("Control+Enter")
    expect(review).to_be_visible()
    expect(review).to_contain_text(editor.input_value())
    expect(review).to_contain_text("OpenAI")
    expect(review).to_contain_text(re.compile("laptop", re.I))
    expect(review).not_to_contain_text("Studio PC")
    expect(review).not_to_contain_text(PRIVATE)
    expect(review.locator("img")).to_have_count(0)
    expect(review).to_contain_text(re.compile("bill|paid|charge", re.I))
    expect(review).to_contain_text(re.compile("replies|drafts|answers", re.I))
    expect(review).to_contain_text("4,500")
    expect(review).to_contain_text(MODELS[0])
    review.locator("#agent-openai-cancel").click()
    expect(review).to_be_hidden()
    assert not fixture.runs
    run.click()
    expect(review).to_be_visible()
    assert not fixture.runs
    confirm.click()
    expect(final).to_have_text("Answer 1 " + UNSAFE)
    expect(panel.locator("#agent-reports")).to_contain_text("72 input tokens")
    expect(panel.locator("#agent-reports")).to_contain_text("10 output tokens")
    expect(panel.locator("#agent-reports")).not_to_contain_text("First 4,500 characters")
    expected = dict(
        mode="openai",
        prompt=editor.input_value(),
        agents=[],
        allow_tools=False,
        cloud_model=MODELS[0],
        cloud_session="synthetic-session",
        cloud_peers={},
        cloud_consent=True,
    )
    assert fixture.runs == [expected]
    expect(
        panel.locator(".agent-step").filter(has_text=re.compile("OpenAI.*Plan", re.I))
    ).to_have_count(1)
    expect(
        panel.locator(".agent-step").filter(has_text=re.compile("OpenAI.*Final", re.I))
    ).to_have_count(1)

    # The second task must show its own recipients and selected model, including
    # at narrow widths and while the separate full-screen task window is open.
    panel.locator("#agent-window-toggle").click()
    window = page.locator("#agent-window")
    page.set_viewport_size(dict(width=360, height=800))
    panel.locator("#agent-cloud-lead").click()
    editor.fill("Validate this fictional example with two workers.")
    model.select_option(MODELS[1])
    peer.click()
    expect(mode).to_have_value("openai")
    expect(panel.locator("#agent-recipients")).to_contain_text("Studio PC")
    verify_layout(window, panel, config)
    run.click()
    expect(review).to_contain_text("Studio PC")
    expect(review).to_contain_text(re.compile("laptop", re.I))
    expect(review).to_contain_text(re.compile("Astra", re.I))
    expect(review).to_contain_text(editor.input_value())
    verify_layout(review)
    page.keyboard.press("Escape")
    expect(review).to_be_hidden()
    expect(window).to_be_visible()
    assert len(fixture.runs) == 1

    # Mimic a background refresh changing the selected PC during confirmation.
    # Consent must not silently carry over to the revised set of recipients.
    run.click()
    expect(review).to_be_visible()
    fixture.roster["agents"][1]["revision"] = "replaced"
    refresh.evaluate("button => button.click()")
    expect(panel.locator("#agent-roster input:checked")).to_have_count(0)
    if review.is_visible():
        confirm.click()
    expect(review).to_be_hidden()
    expect(run).to_be_enabled()
    assert len(fixture.runs) == 1
    peer.click()
    run.click()
    confirm.click()
    expect(final).to_have_text("Answer 2 " + UNSAFE)
    summaries = panel.locator("#agent-reports summary")
    expect(summaries.filter(has_text="First 4,500 characters")).to_have_count(1)
    expect(summaries.filter(has_text="Studio PC")).to_contain_text(
        "First 4,500 characters for OpenAI"
    )
    expect(panel.locator("#agent-reports")).not_to_contain_text("Draft · token limit")
    second = dict(
        expected,
        prompt=editor.input_value(),
        agents=["helper"],
        cloud_model=MODELS[1],
        cloud_peers={"helper": "replaced"},
    )
    assert fixture.runs == [expected, second]
    expect(panel.locator(".agent-step").filter(has_text="Studio PC")).to_contain_text(
        "Verification"
    )
    expect(panel.locator("#agent-reports img")).to_have_count(0)
    verify_layout(window, panel)
    panel.get_by_role("button", name="Follow up", exact=True).click()
    expect(mode).to_have_value("solo")
    expect(panel.locator("#agent-recipients")).to_have_text("Laptop only")
    editor.fill("An unrelated local question")
    run.click()
    expect(final).to_have_text("Answer 3 " + UNSAFE)
    assert fixture.runs[-1] == dict(
        mode="solo", prompt=editor.input_value(), agents=[], allow_tools=False
    )
    assert len(fixture.runs) == 3

    # Forgetting the key and expiry both prevent subsequent cloud submissions.
    mode.select_option("openai")
    forget.click()
    expect(key).to_be_visible()
    key_cleared()
    expect(run).to_be_disabled()
    key.fill(KEY)
    connect.click()
    expect(run).to_be_enabled()
    run.click()
    expect(review).to_be_visible()
    fixture.session(None)
    refresh.evaluate("button => button.click()")
    expect(review).to_be_hidden()
    expect(key).to_be_visible()
    expect(run).to_be_disabled()
    assert fixture.actions == ["connect", "forget", "connect"] and len(fixture.runs) == 3
    fixture.reject = True
    key.fill(KEY)
    connect.click()
    expect(config.locator("#agent-openai-status")).to_contain_text("Could not connect")
    key_cleared()
    expect(run).to_be_disabled()
    assert len(fixture.runs) == 3
    assert not fixture.errors, fixture.errors


def exercise_loopback(page, server):
    """Drive the actual authenticated server. Only the model transports are simulated."""
    calls = []
    errors = []
    team = server.app.team

    def api_reply(payload, timeout, authorize, sockets):
        assert authorize() == KEY
        assert PRIVATE not in payload.decode() and KEY not in payload.decode()
        calls.append(json.loads(payload))
        return dict(answer="RC" if len(calls) == 1 else "Reviewed both suggestions.")

    @contextmanager
    def laptop(*args):
        yield lambda *args, **kwargs: dict(answer="Synthetic laptop suggestion")

    def local_only(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected outside request")
            route.abort()

    page.route("**/*", local_only)
    page.on("pageerror", lambda _: errors.append("Javascript error"))
    page.set_default_timeout(7000)
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill(PRIVATE)
    peer = dict(REMOTE, label="Synthetic PC", revision="synthetic-revision")
    with (
        patch.object(agents.qwen4, "assets", return_value=True),
        patch.object(agents, "coordinator", laptop),
        patch.object(team.registry, "describe", side_effect=lambda *args: [peer.copy()]),
        patch.object(
            team.registry, "ask", return_value=dict(answer="Synthetic PC suggestion")
        ) as ask,
        patch.object(openai_lead, "_post", side_effect=api_reply),
    ):
        page.locator("#open-agents").click()
        panel = page.locator("#agent-panel")
        panel.locator("#agent-window-toggle").click()
        panel.locator("#agent-cloud-lead").click()
        panel.locator("#agent-openai-key").fill(KEY)
        panel.locator("#agent-openai-connect").click()
        panel.locator('.agent-picks [data-device="helper"]').click()
        panel.locator("#agent-prompt").fill("Review just this synthetic example.")
        panel.locator("button[type=submit]").first.click()
        expect(page.locator("#agent-openai-review")).to_contain_text("Synthetic PC")
        assert not calls
        page.locator("#agent-openai-confirm").click()
        expect(panel.locator(".agent-final")).to_have_text("Reviewed both suggestions.")
        assert len(calls) == 2
        assert "Synthetic laptop suggestion" in calls[1]["input"]
        assert "Synthetic PC suggestion" in calls[1]["input"]
        assert ask.call_args.kwargs["expected_revision"] == peer["revision"]
        panel.locator("#agent-openai-forget").click()
        expect(panel.locator("#agent-openai-key")).to_be_visible()
        assert not team.openai.status()["configured"] and not errors


def main():
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            with (
                patch.dict(os.environ, {"HOME": temp, "PATH": os.defpath}, clear=True),
                demo_server(Path(temp)) as server,
            ):
                page = browser.new_page(service_workers="block")
                exercise(page, server)
                page.close()
                exercise_loopback(browser.new_page(service_workers="block"), server)
        finally:
            browser.close()
    print(
        "Verified opt-in OpenAI coordination, per-task consent, mobile, session expiry and local defaults using synthetic requests."
    )


if __name__ == "__main__":
    main()
