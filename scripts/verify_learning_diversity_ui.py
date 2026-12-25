"""Check new-conversation review against a disposable synthetic Instagram library."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_instagram_learning_ui import OWNER, add_thread
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import qwen4_trial
from jarvis.identity import OwnerIdentityService
from jarvis.web import LocalServer


def exercise(page, server):
    posts, errors = [], []
    page.set_default_timeout(6000)
    page.on("pageerror", lambda err: errors.append(str(err)))

    def local(route):
        req = route.request
        if req.method == "GET" and req.url.startswith(server.origin + "/"):
            route.continue_()
        elif req.method == "POST" and req.url == server.origin + "/api/learning/approve-batch":
            posts.append(req.post_data_json)
            route.continue_()
        else:
            errors.append("Unexpected request")
            route.abort()

    page.route("**/*", local)
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "learning")
    ui = page.locator("#learning-view")
    ui.get_by_role("button", name="New Instagram conversations", exact=True).click()
    checks = ui.get_by_role("checkbox", name="Include this reply")
    expect(checks).to_have_count(2)
    expect(ui).to_contain_text("Current approvals cover 1 Instagram conversation.")
    repeated = ui.get_by_text("This wording matches an approved Instagram reply", exact=False)
    expect(repeated).to_be_visible()
    expect(ui.get_by_role("button", name="Approve selected replies (0)")).to_be_disabled()
    select_all = ui.get_by_role("button", name="Select all displayed pending replies")
    select_all.click()
    expect(ui.get_by_role("button", name="Approve selected replies (2)")).to_be_enabled()
    hide = ui.get_by_role("button", name="Hide repeated replies (1)")
    hide.click()
    expect(repeated).to_be_hidden()
    expect(checks).to_have_count(1)
    expect(checks.first).to_be_checked()
    ui.get_by_role("button", name="Show repeated replies (1)").click()
    expect(repeated).to_be_visible()
    expect(ui.get_by_role("button", name="Approve selected replies (1)")).to_be_enabled()
    hide.click()
    select_all.click()
    assert not posts
    assert len(server.app.learning.dataset.training_pairs()) == 1
    for width in (1366, 390, 320):
        page.set_viewport_size({"width": width, "height": 840})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    ui.get_by_role("button", name="Approve selected replies (1)").click()
    expect(ui).to_contain_text("Current approvals cover 2 Instagram conversations.")
    expect(checks).to_have_count(1)
    expect(checks.first).not_to_be_checked()
    expect(repeated).to_be_visible()
    [body] = posts
    [item] = body["items"]
    assert item["filters"] == {"platform": "instagram", "thread_id": "inbox/new"}
    assert set(item) == {"filters", "record_id", "revision"}
    assert {r["answer"] for r in server.app.learning.dataset.training_pairs()} == {
        "Take the green bus.",
        "Meet me at noon.",
    }
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver:
        root = Path(tmp)
        with (
            patch.dict(
                os.environ,
                {
                    "HOME": tmp,
                    "JARVIS_QWEN4_HOME": str(root / "qwen"),
                    "JARVIS_MODEL_LAB_HOME": str(root / "lab"),
                },
            ),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={"state": "unavailable", "devices": []},
            ),
            patch.object(qwen4_trial, "installed", return_value=False),
            driver.chromium.launch() as browser,
        ):
            app = fixture(root)
            owner = OwnerIdentityService(app.agent.database)
            owner.replace_aliases([OWNER], owner.snapshot()["review_token"])
            for thread, text in [
                ("known", "Take the green bus."),
                ("repeat", "TAKE the  green bus."),
                ("new", "Meet me at noon."),
            ]:
                add_thread(app, "inbox/" + thread, "Peer " + thread, [("What's the plan?", text)])
            dataset = app.learning.dataset
            scope = {"platform": "instagram", "thread_id": "inbox/known"}
            [item] = dataset.candidates(scope)["candidates"]
            dataset.review_style(item["records"][-1]["id"], item["revision"], "approve", scope)
            with LocalServer(("127.0.0.1", 0), app) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    exercise(browser.new_page(viewport={"width": 1366, "height": 840}), server)
                finally:
                    server.shutdown()
                    thread.join(2)
            assert not app.agent.ollama.received
    print(
        "Verified repeated reply filtering, hidden selection removal and explicit approval in a synthetic library."
    )


if __name__ == "__main__":
    main()
