"""In-place budget edits and automatic selection, with a synthetic local service."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright
from test_release import WebTests

from jarvis import qwen4


def check(page, f):
    errors, loads, unloads, writes = [], [], [], []
    power = {"active": False, "idle": None, "loading": None, "agent_running": False}

    def route_request(route):
        req = route.request
        if not req.url.startswith(f.server.origin + "/"):
            errors.append("External request")
            route.abort()
            return
        if req.url.endswith("/api/model-state"):
            route.fulfill(json=power)
        elif req.url.endswith("/api/model-load"):
            model = req.post_data_json["model"]
            loads.append(model)
            power["idle"] = {"name": model, "context_tokens": 16384, "idle_seconds_left": 10}
            route.fulfill(json={"ok": True}, status=202)
        elif req.url.endswith("/api/model-unload"):
            unloads.append(req.post_data_json["model"])
            power["idle"] = None
            route.fulfill(json={"ok": True})
        elif req.url.endswith("/api/agents"):
            route.fulfill(json={"agents": [], "job": None})
        else:
            if req.url.endswith("/api/model-settings") and req.method == "POST":
                writes.append(req.post_data_json)
            route.continue_()

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", route_request)
    page.set_default_timeout(6000)
    page.goto(f.server.origin + "/#token=" + f.app.token)
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    draft.fill("Synthetic local question")
    tokens = page.locator("#chat-tokens")
    dialog = page.locator("#quick-tokens")
    reply = dialog.locator("#quick-reply")
    context = dialog.locator("#quick-context")
    save = dialog.get_by_role("button", name="Save limits")
    page.evaluate("""async()=>{
        await refreshTokenSettings();
        tokenScope.value='shared';
        responseInput.value='1234';
        setTokenBudgetDirty();
    }""")
    tokens.click()
    expect(reply).to_be_editable()
    expect(dialog).to_contain_text("Shared defaults")
    expect(dialog).to_contain_text("unsaved edits")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth")
    reply.fill("8192")
    context.fill("8192")
    save.click()
    expect(dialog).to_contain_text("Keep the reply below")
    assert not writes
    dialog.get_by_role("button", name="2K reply", exact=True).click()
    save.click()
    expect(dialog).to_be_hidden()
    expect(tokens).to_contain_text("2,048")
    expect(draft).to_have_value("Synthetic local question")
    assert writes == [dict(scope="shared", response_tokens=2048, context_tokens=8192)]
    assert page.evaluate("responseInput.value") == "1234"
    assert page.evaluate("tokenForm.dataset.dirty") == "true"
    tokens.click()
    expect(reply).to_have_value("2048")
    reply.fill("500")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert len(writes) == 1

    # A trusted change is distinct from a status refresh or synthetic UI change.
    picker = page.locator("#model")
    page.evaluate("names=>refreshModelPicker(names)", [qwen4.MODEL, qwen4.ABLITERATED_MODEL])
    picker.press("End")
    expect(picker).to_have_value(qwen4.ABLITERATED_MODEL)
    button = page.locator("#quick-power")
    expect(button).to_have_accessible_name("Unload laptop model")
    expect(page.locator("#model-power")).to_be_hidden()
    assert loads == [qwen4.ABLITERATED_MODEL]
    picker.press("ArrowUp")
    picker.press("ArrowDown")
    page.wait_for_timeout(650)
    assert loads == [qwen4.ABLITERATED_MODEL]
    button.click()
    expect(button).to_have_accessible_name("Load laptop model")
    assert unloads == loads
    power["active"] = True
    picker.press("ArrowUp")
    page.wait_for_timeout(650)
    assert len(loads) == 1
    power["active"] = False

    # Selecting another model while a load finishes must not lose the new choice.
    power["loading"] = qwen4.ABLITERATED_MODEL
    picker.press("ArrowDown")
    picker.press("ArrowUp")
    expect(picker).to_have_value(qwen4.MODEL)
    page.wait_for_timeout(650)
    assert len(loads) == 1
    power.update(loading=None, idle={"name": qwen4.ABLITERATED_MODEL,
                                   "context_tokens": 16384, "idle_seconds_left": 10})
    expect(button).to_have_accessible_name("Unload laptop model")
    assert loads[-1] == qwen4.MODEL
    button.click()
    expect(button).to_have_accessible_name("Load laptop model")

    # Nested Model Chat budgets affect laptop Qwen only and preserve both drafts.
    page.locator("#open-model-chat").click()
    model_dialog = page.locator("#model-chat")
    model_draft = model_dialog.locator("#mc-input")
    model_draft.fill("Unsent team draft")
    model_dialog.locator("#mc-budget").click()
    expect(dialog).to_contain_text("Other PCs keep their own limits")
    dialog.get_by_role("button", name="Maximum").click()
    expect(context).to_have_value(str(qwen4.MAX_CONTEXT))
    expect(reply).to_have_value("65536")
    expect(dialog.locator("#quick-token-room")).to_contain_text("available memory")
    dialog.get_by_role("button", name="32K reply").click()
    expect(reply).to_have_value("32768")
    expect(dialog.locator("#quick-token-room")).not_to_contain_text("available memory")
    dialog.get_by_role("button", name="Maximum").click()
    save.click()
    expect(dialog).to_be_hidden()
    expect(model_dialog).to_be_visible()
    expect(model_draft).to_have_value("Unsent team draft")
    expect(draft).to_have_value("Synthetic local question")
    assert writes[-1] == dict(
        scope="qwen4", response_tokens=65536, context_tokens=qwen4.MAX_CONTEXT
    )
    assert page.evaluate("state.chatSharedBudget.response_tokens") == 2048
    assert len(loads) == 2 and not errors, errors


def main():
    cache = os.getenv("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"HOME": home, "PLAYWRIGHT_BROWSERS_PATH": cache}),
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        for width in (1366, 320):
            fixture = WebTests()
            fixture.setUp()
            page = browser.new_page(viewport={"width": width, "height": 680}, locale="en-US")
            try:
                check(page, fixture)
            finally:
                page.close()
                fixture.tearDown()
                fixture.doCleanups()
        browser.close()
    print("Quick tokens, drafts and automatic model selection passed on desktop and mobile.")


if __name__ == "__main__":
    main()
