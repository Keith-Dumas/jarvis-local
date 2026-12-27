"""Check automatic Qwen selection, evaluation and rollback using synthetic local replies."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_instagram_learning_ui import OWNER, add_thread
from verify_projects_ui import open_workspace

from jarvis import model_controls, model_drop, qwen4, qwen4_adapters, qwen4_lengths, qwen4_trial
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.identity import OwnerIdentityService
from jarvis.web import LocalServer, WebApp

MODEL = qwen4.ABLITERATED_MODEL
ADAPTER = "a" * 64


def exercise(page, app, server):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def local_only(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Non-local request")
            route.abort()

    page.route("**/*", local_only)
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "learning")
    ui = page.locator("#learning-view")
    model = ui.get_by_label("Training model", exact=True)
    expect(model).to_have_value(MODEL)
    ui.get_by_text("New Instagram conversations", exact=True).click()
    choices = ui.get_by_role("checkbox", name="Include this reply")
    expect(choices).to_have_count(3)
    for choice in choices.all():
        choice.check()
    ui.get_by_role("button", name="Approve selected replies (3)").click()
    expect(choices).to_have_count(0)
    ui.get_by_text("New Instagram conversations", exact=True).click()
    expect(choices).to_have_count(0)

    plan = ui.locator(".qwen-plan")
    plan.locator("summary").first.click()
    expect(plan.locator("summary").first).to_contain_text("Off")
    checks = plan.get_by_role("checkbox")
    expect(checks).to_have_count(3)
    plan.get_by_text("Check text", exact=True).first.click()
    expect(plan.locator("pre")).to_have_count(2)
    plan.get_by_text("Statements and sources", exact=True).click()
    save = plan.get_by_role("button", name="Save and enable plan")
    expect(save).to_be_disabled()
    plan.get_by_text("Writing style", exact=True).click()
    mode = plan.get_by_label("Automatic training and evaluation")
    expect(mode).to_have_value("manual")
    mode.select_option("owner")
    expect(plan).to_contain_text("Your Instagram reply")
    checks.first.uncheck()
    expect(plan).to_contain_text("1 for training · 1 held out · 2 groups")
    trigger = plan.get_by_label("Automatic training trigger")
    trigger.select_option("drop")
    page.once("dialog", lambda dialog: dialog.dismiss())
    save.click()
    assert app.learning.plans._load(MODEL)["state"] == "off"
    page.once("dialog", lambda dialog: dialog.accept())
    save.click()
    expect(plan.locator("summary").first).to_contain_text("Waiting for files")
    expect(checks.first).not_to_be_checked()
    stored = app.learning.plans._load(MODEL)
    assert stored["owner_checks"] is True
    assert stored["ids"] == [p["id"] for p in app.learning.backend.preview()["pairs"][1:]]
    plan.locator("summary").first.click()
    expect(plan.locator("input")).to_have_count(0)
    plan.locator("summary").first.click()
    expect(trigger).to_have_value("drop")
    expect(mode).to_have_value("owner")
    expect(checks.first).not_to_be_checked()
    expect(plan).to_contain_text("1 for training · 1 held out · 2 groups")
    plan.get_by_text("Model folder", exact=False).first.click()
    for name in model_drop.names(MODEL):
        expect(plan.get_by_text(name, exact=True)).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    plan.get_by_text("Disable this plan", exact=True).click()
    expect(plan.locator("summary").first).to_contain_text("Off")
    mode.select_option("manual")
    trigger.select_option("installed")
    save.click()
    expect(plan.locator("summary").first).to_contain_text("Waiting for idle time")
    plan.get_by_text("Disable this plan", exact=True).click()
    expect(plan.locator("summary").first).to_contain_text("Off")
    versions = ui.locator(".qwen-versions")
    versions.locator("summary").first.click()
    expect(versions).to_contain_text("1 of 2 held-out style replies")
    expect(versions).to_contain_text("2.00 GiB peak job memory")
    versions.get_by_text("Test writing and tools", exact=True).click()
    expect(versions).to_contain_text("Checks passed · Base 2/2 · Adapter 1/2")
    expect(versions).to_contain_text("Regressions · tool choice")

    expect(versions).to_contain_text("Activation blocked.")
    expect(versions.get_by_text("Use in personal chat", exact=True)).to_have_count(0)
    versions.get_by_text("Test writing and tools", exact=True).click()
    expect(versions).to_contain_text("Checks passed · Base 2/2 · Adapter 2/2")
    expect(versions).not_to_contain_text("Activation blocked.")

    def acknowledge(dialog):
        assert "Use adapter" in dialog.message
        dialog.accept()

    page.once("dialog", acknowledge)
    versions.get_by_text("Use in personal chat", exact=True).click()
    expect(versions).to_contain_text("Active in personal chat · aaaaaaaaaa")
    versions.get_by_text("Use base Qwen", exact=True).click()
    expect(versions).to_contain_text("Personal chat uses the base model")
    versions.get_by_text("Roll back Qwen", exact=True).click()
    expect(versions).to_contain_text("Active in personal chat · aaaaaaaaaa")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    model.select_option(qwen4.MODEL)
    expect(versions).to_contain_text("No verified adapters yet")
    expect(versions).not_to_contain_text("aaaaaaaaaa")
    assert not errors, errors


def main():
    candidate = {
        "id": ADAPTER,
        "steps": 3,
        "held_out": 2,
        "before": 3.6,
        "after": 3.1,
        "style_held_out": 2,
        "style_improved": 1,
        "style_conversations": [{"number": 1, "count": 2, "before": 3.6, "after": 3.1}],
        "peak_scope_memory_mib": 2048,
        "evaluation": None,
    }
    state = {
        "model": MODEL,
        "active": None,
        "previous": None,
        "blocked": False,
        "candidates": [candidate],
    }

    def status(learner, model):
        if model == MODEL:
            return state
        return {
            "model": model,
            "active": None,
            "previous": None,
            "blocked": False,
            "candidates": [],
        }

    def evaluate(learner, model, ident, cancel, progress):
        assert model == MODEL and ident == ADAPTER
        recovered = candidate["evaluation"] is not None
        candidate["activation_block"] = None if recovered else "One check regressed."
        candidate["evaluation"] = {
            "passed": {"base": 2, "adapter": 2 if recovered else 1},
            "total": 2,
            "synthetic_checks": {
                "base": {"tool_choice": True, "writing": True},
                "adapter": {"tool_choice": recovered, "writing": True},
            },
            "regressions": [] if recovered else ["tool_choice"],
        }
        return candidate["evaluation"]

    def activate(learner, model, ident):
        assert model == MODEL and ident in (ADAPTER, None)
        state["active"], state["previous"] = ident, state["active"]
        return state

    def rollback(learner, model):
        return activate(learner, model, state["previous"])

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(
            root / "state",
            root / "work",
            root / "state/db",
            "http://127.0.0.1:1",
            "fixture",
            "embed",
            4,
            20,
            import_watch=False,
        )
        with (
            patch.dict(
                os.environ,
                {
                    "JARVIS_QWEN4_HOME": str(root / "qwen"),
                    "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
                },
            ),
            patch.object(model_drop, "DROP", root / "drop"),
            patch.object(qwen4_trial, "LAB", root / "lab"),
            patch.object(qwen4_trial, "installed", return_value=True),
            patch.object(qwen4_trial, "latest", return_value=None),
            patch.object(qwen4_trial, "run") as train,
            patch.object(
                qwen4_lengths, "preflight", side_effect=lambda model, pairs: [32] * len(pairs)
            ),
            patch.multiple(
                qwen4_adapters,
                status=status,
                activate=activate,
                rollback=rollback,
                evaluate=evaluate,
            ),
        ):
            app = WebApp(JarvisAgent.create(settings))
            for name, colour in (("Alex", "red"), ("Casey", "green"), ("Jamie", "purple")):
                add_thread(
                    app,
                    "inbox/" + colour,
                    name,
                    [(f"What colour for {name}?", f"Go with {colour}.")],
                )
            identities = OwnerIdentityService(app.agent.database)
            identities.replace_aliases([OWNER], identities.snapshot()["review_token"])
            model_controls.save_policy(app.agent.database, "qwen4_abliterated")
            server = LocalServer(("127.0.0.1", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch()
                    try:
                        page = browser.new_page(viewport={"width": 1400, "height": 900})
                        page.set_default_timeout(6500)
                        exercise(page, app, server)
                        train.assert_not_called()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)
    print(
        "Verified new conversations, Qwen plans, evaluation, switching, rollback and mobile layout."
    )


if __name__ == "__main__":
    main()
