"""Exercise subscription leads in Chromium with a real local server and simulated models."""

import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from showcase import demo_server
from verify_agents_ui import REMOTE, UNSAFE
from verify_openai_lead_ui import PRIVATE, verify_layout
from verify_projects_ui import open_workspace

from jarvis import agents, codex_lead, openai_lead

LAPTOP = "The synthetic laptop found an empty input."
WORKER = "The synthetic worker found the missing test."
FINAL = "The combined synthetic answer. " + UNSAFE
TASK = "Check this example for mistakes. <em>off-by-one</em>"


def exercise_saved_team(page, server, peer):
    """A team remembers a reviewed roster template without retaining the work."""
    panel = page.locator("#agent-panel")
    provider = panel.locator("#agent-provider")
    editor = panel.locator("#agent-prompt")
    mode = panel.locator("#agent-mode")
    deadline = panel.locator("#agent-deadline")
    remote = panel.locator('.agent-picks [data-device="helper"]')
    tools = panel.locator(".agent-access input")
    save = panel.locator("#agent-save-team")
    use = panel.locator("#agent-use-team")
    remove = panel.locator("#agent-remove-team")
    teams = panel.locator("#agent-team-list")

    def open_agents():
        open_workspace(page, "agents")
        panel.locator("#agent-window-toggle").click()
        expect(mode).to_have_value("solo")
        expect(editor).to_have_value("")
        expect(remote).to_have_attribute("aria-pressed", "false")

    def stored():
        return page.evaluate("localStorage.getItem('jarvis-teams-v1')") or ""

    def restore(current):
        use.click()
        expect(mode).to_have_value("subscription")
        expect(provider).to_have_value("claude")
        expect(remote).to_have_attribute("aria-pressed", "true")
        expect(deadline).to_have_value("120")
        expect(editor).to_have_value(current)
        expect(tools).not_to_be_checked()
        expect(tools).to_be_disabled()
        expect(page.locator("#agent-subscription-review")).to_be_hidden()

    page.goto(server.origin + "/#token=" + server.app.token)
    open_agents()
    mode.select_option("subscription")
    provider.select_option("claude")
    remote.click()
    deadline.select_option("120")
    editor.fill(TASK)
    save.click()
    expect(teams).to_be_visible()
    expect(use).to_be_enabled()
    saved = stored()
    # Only route, provider, deadline and an opaque registration revision may
    # survive. No task, label, device ID, transcript or account data is saved.
    assert json.loads(saved) == [["subscription", "claude", "120", ["pc@" + peer["revision"]]]]
    expect(save).to_be_disabled()
    verify_layout(panel, panel.locator("#agent-teams"), teams)
    mode.select_option("solo")
    deadline.select_option("900")
    editor.fill("An independent draft")
    restore("An independent draft")

    # Reopening the app neither selects a team nor restores workspace access.
    page.reload()
    open_agents()
    expect(use).to_be_enabled()
    assert stored() == saved
    mode.select_option("parallel")
    remote.click()
    tools.check()
    restore("")
    page.set_viewport_size(dict(width=360, height=800))
    verify_layout(page.locator("#agent-window"), panel, panel.locator("#agent-teams"), teams)
    mode.select_option("solo")
    peer["revision"] = "replacement-revision"
    with page.expect_response("**/api/agents"):
        panel.locator("#refresh-agents").click()
    expect(panel.locator("#agent-teams")).to_contain_text("Team unavailable")
    expect(use).to_be_disabled()
    expect(mode).to_have_value("solo")
    expect(remote).to_have_attribute("aria-pressed", "false")
    remove.click()
    assert not stored()
    page.close()


def exercise(page, server):
    """Keep all HTTP on loopback. Simulate the clipboard, login check and model calls."""
    team = server.app.team
    errors, actions, runs, calls = [], [], [], []
    release_review = threading.Event()
    peer = dict(REMOTE, label="Studio PC", revision="original-revision")
    status = dict(
        available=False, reason="Synthetic sign-in unavailable", identity="synthetic-account-hash"
    )

    def local_only(route):
        request = route.request
        if not request.url.startswith(server.origin + "/"):
            errors.append("Attempted external browser request")
            route.abort()
            return
        path = request.url[len(server.origin) :]
        if request.method == "POST" and path == "/api/model-load":
            errors.append("Unexpected model load")
            route.abort()
            return
        if request.method == "POST" and path.startswith("/api/agents"):
            assert request.headers["authorization"] == "Bearer " + server.app.token
            body = request.post_data_json
            assert PRIVATE not in request.post_data
            if path == "/api/agents/subscription":
                actions.append(body)
            elif path == "/api/agents/run":
                runs.append(body)
            else:
                errors.append("Unexpected agent POST")
                route.abort()
                return
        route.continue_()

    def suggest(instructions, prompt, *, planning, cancel, deadline, identity):
        assert identity == status["identity"]
        calls.append((planning, prompt))
        assert instructions and not cancel.is_set()
        if planning:
            return dict(answer="R", input_tokens=10, generated_tokens=1)
        if "quota example" in prompt:
            raise ValueError("Synthetic plan limit reached")
        assert release_review.wait(12), "The active draft was never shown"
        return dict(answer=FINAL, input_tokens=99, generated_tokens=12)

    @contextmanager
    def local(*args):
        def draft(*args, **kwargs):
            if runs[-1].get("provider") == "codex":
                return dict(answer=LAPTOP, partial=True, generated_tokens=640, token_limit=640)
            if runs[-1].get("provider") == "claude":
                return dict(answer=LAPTOP, token_limit=640)
            return dict(answer=LAPTOP)

        yield draft

    def guard(tab):
        tab.route("**/*", local_only)
        tab.on("pageerror", lambda error: errors.append(str(error)))
        tab.set_default_timeout(7000)
        return tab

    guard(page)
    page.add_init_script(
        """window.copies=[];
        Object.defineProperty(navigator, 'clipboard', {
          value: {writeText: async text => {window.copies.push(text)}}
        });
        window.changeTab=hidden=>{
          Object.defineProperty(document,'hidden',{value:hidden,configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));
        };"""
    )
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill(PRIVATE)
    panel = page.locator("#agent-panel")
    mode = panel.locator("#agent-mode")
    shortcut = panel.locator("#agent-subscription-lead")
    config = panel.locator("#agent-subscription")
    provider = panel.locator("#agent-provider")
    check = panel.locator("#agent-provider-check")
    editor = panel.locator("#agent-prompt")
    run = panel.locator("button[type=submit]").first
    peer_button = panel.locator('.agent-picks [data-device="helper"]')
    review = page.locator("#agent-subscription-review")
    confirm = page.locator("#agent-subscription-confirm")
    cancel = page.locator("#agent-subscription-cancel")
    codes = page.locator("#agent-plan-codes")
    final = panel.locator(".agent-final")
    with (
        patch.object(agents.qwen4, "assets", return_value=True),
        patch.object(agents, "coordinator", local),
        patch.object(team.registry, "describe", side_effect=lambda *args: [peer.copy()]),
        patch.object(team.registry, "ask", return_value=dict(answer=WORKER)) as ask,
        patch.object(codex_lead, "status", side_effect=lambda **_: status.copy()),
        patch.object(codex_lead, "ask", side_effect=suggest),
        patch.object(openai_lead, "_post", side_effect=AssertionError("Paid API blocked")) as paid,
    ):
        page.locator("#open-agents").click()
        panel.locator("#agent-window-toggle").click()
        window = page.locator("#agent-window")
        expect(shortcut).to_be_visible()
        expect(mode).to_have_value("solo")
        expect(config).to_be_hidden()
        assert not actions and not calls
        shortcut.click()
        expect(mode).to_have_value("subscription")
        expect(provider).to_have_value("codex")
        expect(panel.locator("#agent-openai-key")).to_be_hidden()
        expect(panel.locator(".agent-access input")).to_be_disabled()
        editor.fill(TASK)
        expect(panel.locator("#agent-provider-status")).to_contain_text(status["reason"])
        expect(run).to_be_disabled()
        status.update(available=True, reason="")
        check.click()
        expect(run).to_be_enabled()
        assert actions == [{"action": "check"}] * 2
        editor.press("Control+Enter")
        expect(review).to_be_visible()
        expect(review).to_contain_text("Codex")
        expect(review).to_contain_text(TASK)
        expect(review).not_to_contain_text(PRIVATE)
        expect(review).not_to_contain_text(peer["label"])
        expect(review.locator("em")).to_have_count(0)
        expect(review).to_contain_text("4,500")
        expect(review).to_contain_text("ChatGPT allowance")
        verify_layout(panel, config, review)
        cancel.click()
        expect(review).to_be_hidden()
        assert not runs and not calls
        run.click()
        expect(review).to_be_visible()
        page.evaluate("changeTab(true)")
        expect(review).to_be_hidden()
        page.evaluate("changeTab(false)")
        run.click()
        expect(review).to_be_visible()
        assert not calls and not runs
        confirm.click()
        partial = "Draft · token limit"
        laptop_step = panel.locator(".agent-step").filter(has_text="Laptop")
        reports = panel.locator("#agent-reports")
        try:
            expect(laptop_step).to_contain_text(partial)
            expect(laptop_step).to_have_attribute("data-phase", "partial")
            expect(panel.locator(".agent-participants")).to_contain_text(partial)
            expect(reports).to_contain_text(re.compile(r"640 / \d+ output tokens"))
            expect(final).to_have_count(0)
            expect(panel.locator("#agent-resume")).to_have_count(0)
        finally:
            release_review.set()
        expect(final).to_have_text(FINAL)
        expect(laptop_step).to_contain_text(partial)
        expect(reports.locator("summary")).to_contain_text([partial])
        expect(reports).to_contain_text("A worker hit its token limit")
        expect(reports).not_to_contain_text("replies match")
        expect(panel.locator("#agent-reports img")).to_have_count(0)
        expect(panel.locator("#agent-reports")).to_contain_text("Codex")
        assert [planning for planning, _ in calls] == [True, False]
        assert LAPTOP not in calls[0][1] and LAPTOP in calls[1][1]
        assert '"incomplete": true' in calls[1][1]
        assert all(
            PRIVATE not in prompt and TASK in prompt and status["identity"] not in prompt
            for _, prompt in calls
        )
        assert len(runs) == 1 and runs[0]["ticket"] and "role_codes" not in runs[0]
        assert runs[0]["cloud_consent"] is True and runs[0]["allow_tools"] is False
        assert runs[0]["mode"] == "subscription" and runs[0]["provider"] == "codex"
        ask.assert_not_called()

        # A failed synthesis must leave an editable local option, never a paid retry.
        editor.fill("Use the quota example.")
        run.click()
        confirm.click()
        resume = panel.locator("#agent-resume")
        expect(resume).to_be_visible()
        expect(reports).to_contain_text("1 partial draft")
        expect(reports).not_to_contain_text("completed repl")
        assert len(calls) == 4 and len(runs) == 2
        resume.click()
        expect(mode).to_have_value("solo")
        expect(editor).to_have_value(re.compile(re.escape(LAPTOP)))
        assert "partial draft, cut off at the token limit" in editor.input_value()
        assert len(runs) == 2
        expect(run).to_contain_text("Run task")
        run.click()
        expect(final).to_have_text(LAPTOP)
        assert runs[-1]["mode"] == "solo" and len(calls) == 4
        paid.assert_not_called()

        # Manual leads never trigger an assistant call. A stale device must fail
        # before either local worker receives the reviewed task.
        page.set_viewport_size(dict(width=360, height=800))
        editor.fill(TASK)
        mode.select_option("subscription")
        for name in ("chatgpt", "other", "claude"):
            provider.select_option(name)
            expect(check).to_be_hidden()
            expect(run).to_be_enabled()
            if name != "claude":
                run.click()
                expect(review).to_be_visible()
                links = review.locator("a:visible")
                if name == "other":
                    expect(links).to_have_count(0)
                else:
                    expect(links).to_have_attribute("href", "https://chatgpt.com/")
                page.keyboard.press("Escape")
                expect(review).to_be_hidden()
        peer_button.click()
        run.click()
        expect(review).to_contain_text("Claude")
        expect(review.locator("a:visible")).to_have_attribute("href", "https://claude.ai/new")
        expect(review).to_contain_text(peer["label"])
        expect(review).not_to_contain_text(PRIVATE)
        verify_layout(window, panel, config, review)
        codes.fill("RV")
        expect(confirm).to_be_enabled()
        peer["revision"] = "new-revision"
        with page.expect_response("**/api/agents/run") as rejected:
            confirm.click()
        assert rejected.value.status in (400, 403, 409)
        ask.assert_not_called()
        assert len(calls) == 4
        if review.is_visible():
            cancel.click()
        panel.locator("#refresh-agents").click()
        expect(panel.locator("#agent-roster input:checked")).to_have_count(0)
        peer_button.click()
        run.click()
        expect(review).to_be_visible()
        assert not page.evaluate("copies")
        page.locator("#agent-copy-plan").click()
        (plan,) = page.evaluate("copies")
        assert TASK in plan and PRIVATE not in plan and peer["label"] not in plan
        assert "new-revision" not in plan and WORKER not in plan
        page.evaluate("changeTab(true)")
        page.evaluate("changeTab(false)")
        expect(review).to_be_visible()
        codes.fill("RR")
        expect(confirm).to_be_disabled()
        codes.fill(" rv ")
        expect(confirm).to_be_enabled()
        ask.return_value = dict(answer=WORKER, partial=True, generated_tokens=448, token_limit=448)
        confirm.click()
        copy_drafts = page.locator("#agent-copy-drafts")
        expect(copy_drafts).to_be_visible()
        expect(reports).to_contain_text("1 completed reply · 1 partial draft")
        expect(reports).to_contain_text(re.compile(r"448 / \d+ output tokens"))
        expect(reports).to_contain_text(re.compile(r"Up to \d+ tokens"))
        expect(reports).not_to_contain_text("The replies differ")
        expect(panel.locator(".agent-step").filter(has_text="Studio PC")).to_contain_text(partial)
        assert runs[-1]["cloud_peers"] == {"helper": "new-revision"}
        assert runs[-1]["provider"] == "claude" and runs[-1]["role_codes"] == "RV"
        assert runs[-1]["ticket"] != runs[-2]["ticket"]
        assert ask.call_count == 1 and TASK in ask.call_args.args[1]
        assert "mistakes" in ask.call_args.args[1].partition(TASK)[0]
        assert len(calls) == 4 and len(page.evaluate("copies")) == 1
        copy_drafts.click()
        _, packet = page.evaluate("copies")
        assert all(text in packet for text in (TASK, LAPTOP, WORKER))
        assert '"incomplete": true' in packet and '"incomplete": false' in packet
        assert all(text not in packet for text in (PRIVATE, peer["label"], peer["revision"]))
        pasted = page.locator("#agent-final-paste")
        finish = page.locator("#agent-finish-manual")
        expect(finish).to_be_disabled()
        # The same job stays "done" while a pasted answer arrives. A second
        # tab must replace its old draft screen without starting a second job.
        second = guard(page.context.new_page())
        second.goto(server.origin + "/#token=" + server.app.token)
        open_workspace(second, "agents")
        expect(second.locator("#agent-final-paste")).to_be_visible()
        expect(second.locator("#agent-mode")).to_have_value("solo")
        pasted.fill(FINAL)
        page.evaluate("changeTab(true)")
        page.evaluate("changeTab(false)")
        expect(pasted).to_have_value(FINAL)
        finish.click()
        expect(final).to_have_text(FINAL)
        expect(panel.locator("#agent-reports img")).to_have_count(0)
        expect(panel.locator("#agent-reports")).to_contain_text("Claude answer · pasted")
        second.locator("#refresh-agents").click()
        expect(second.locator("#agent-final-paste")).to_have_count(0)
        expect(second.locator(".agent-final")).to_have_text(FINAL)
        second.get_by_role("button", name="Follow up", exact=True).click()
        assert FINAL in second.locator("#agent-prompt").input_value()
        assert "Previous reply" in second.locator("#agent-prompt").input_value()
        second.close()
        verify_layout(window, panel)
        assert actions[-1]["action"] == "finish" and actions[-1]["answer"] == FINAL
        draft_block = reports.locator("details").filter(has_text=partial)
        draft_block.locator("summary").click()
        draft_block.get_by_role("button", name="Ask about this reply").click()
        assert "Partial draft, cut off at the token limit" in editor.input_value()
        assert WORKER in editor.input_value()
        expect(mode).to_have_value("solo")
        expect(panel.locator("#agent-recipients")).to_have_text("Laptop only")
        run_count, action_count = len(runs), len(actions)
        exercise_saved_team(guard(page.context.new_page()), server, peer)
        assert run_count == len(runs)
        assert all(item == {"action": "check"} for item in actions[action_count:])
        assert len(calls) == 4 and ask.call_count == 1 and not errors, errors
        paid.assert_not_called()


def main():
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            with (
                patch.dict(os.environ, {"HOME": temp, "PATH": os.defpath}, clear=True),
                demo_server(Path(temp)) as server,
            ):
                exercise(browser.new_context(service_workers="block").new_page(), server)
        finally:
            browser.close()
    print(
        "Verified subscription review, saved teams, Codex, manual Claude handoff and local recovery in Chromium."
    )


if __name__ == "__main__":
    main()
