"""Synthetic Learning check for owner style, overlap warnings and blocked trials."""

import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_instagram_learning_ui import OWNER, add_thread
from verify_projects_ui import open_workspace

from jarvis import model_controls, qwen4_lengths, qwen4_trial
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.identity import OwnerIdentityService
from jarvis.web import LocalServer, WebApp

SAMPLES = [
    ("What time?", "At noon."),
    ("WHAT   TIME?", "AT NOON."),
    ("When is lunch?", "At noon."),
    ("Where?", "At the park."),
    ("Food?", "bring an apple"),
    ("Who?", "my whole team"),
    ("Transport?", "we can walk"),
]


def exercise(page, server, app):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def local_only(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected external request")
            route.abort()

    page.route("**/*", local_only)
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "learning")
    ui = page.locator("#learning-view")
    ui.get_by_role("button", name="Check my writing style").click()
    profile = ui.locator(".writing-summary")
    expect(profile).to_contain_text("5 distinct replies")
    expect(profile).to_contain_text("2 repeated")
    expect(profile).to_contain_text("Write in my style")
    expect(profile).not_to_contain_text("noon")
    ui.get_by_text("Review training dataset", exact=True).click()
    expect(ui.locator(".learning-examples > details")).to_have_count(len(SAMPLES))
    plan = ui.locator(".qwen-plan")
    plan.locator("summary").first.click()
    checks = plan.get_by_role("checkbox")
    expect(checks).to_have_count(len(SAMPLES))
    order = [p["question"] for p in app.learning.backend.preview()["pairs"]]

    def check(index, selected):
        checks.nth(order.index(SAMPLES[index][0])).set_checked(selected)

    for i in range(2, len(SAMPLES)):
        check(i, False)
    quality = plan.locator(".split-quality")
    save = plan.get_by_role("button", name="Save and enable plan")
    expect(quality).to_contain_text("Training blocked")
    expect(quality).not_to_contain_text("noon")
    expect(save).to_be_disabled()
    check(1, False)
    check(2, True)
    expect(save).to_be_enabled()
    expect(quality).to_contain_text("repeat training text")
    quality.locator("summary").click()
    expect(quality).to_contain_text("matches the reply in #")
    check(2, False)
    check(3, True)
    expect(quality).to_contain_text("No repeated prompts or replies")
    expect(save).to_be_enabled()
    # Leave only the duplicated pair in this disposable library. The full
    # preview should block a manual launch but keep the local export available.
    plan.locator("summary").first.click()
    ui.get_by_text("Review training dataset", exact=True).click()
    originals = {question for question, _ in SAMPLES[:2]}
    for item in app.learning.dataset.reviewed()["examples"]:
        if item["question"] not in originals:
            app.learning.dataset.remove(item["id"], item["revision"])
    ui.get_by_text("Review training dataset", exact=True).click()
    expect(ui.locator(".learning-examples > details")).to_have_count(2)
    expect(ui.locator(".learning-preview:not(.qwen-plan) .split-quality")).to_contain_text(
        "Training blocked"
    )
    expect(ui.get_by_role("button", name="Run local Qwen 4 trial")).to_be_disabled()
    expect(ui.get_by_role("button", name="Save Qwen 4 dataset locally")).to_be_enabled()
    ui.get_by_role("button", name="Check my writing style").click()
    expect(profile).to_contain_text("Approve at least 5")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(
            root,
            root / "work",
            root / "db",
            "http://127.0.0.1:1",
            "fixture",
            "embed",
            4,
            20,
            import_watch=False,
        )
        app = WebApp(JarvisAgent.create(settings), "synthetic-style-" * 3)
        model_controls.save_policy(app.agent.database, "qwen4_abliterated")
        for i, pair in enumerate(SAMPLES):
            add_thread(app, f"inbox/fixture{i}", f"Peer {i}", [pair])
        owner = OwnerIdentityService(app.agent.database)
        owner.replace_aliases([OWNER], owner.snapshot()["review_token"])
        dataset = app.learning.dataset
        for item in dataset.candidates()["candidates"]:
            dataset.review_style(item["records"][-1]["id"], item["revision"], "approve")
        with (
            patch.object(qwen4_trial, "installed", return_value=True),
            patch.object(qwen4_trial, "latest", return_value=None),
            patch.object(qwen4_trial, "run") as train,
            patch.object(qwen4_lengths, "preflight", side_effect=lambda m, p: [38] * len(p)),
            LocalServer(("127.0.0.1", 0), app) as server,
            sync_playwright() as pw,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                exercise(page, server, app)
                train.assert_not_called()
            finally:
                browser.close()
                server.shutdown()
                thread.join(2)
    print("Verified style measurements, duplicate blocks, partial matches and mobile layout.")


if __name__ == "__main__":
    main()
