"""Compare synthetic Qwen summaries in a disposable browser, without loading any model."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import qwen4
from jarvis.web import LocalServer

SC117 = qwen4.ABLITERATED_MODEL
READY, BLOCKED = "a" * 64, "b" * 64
ORIGINAL = "c" * 64
REPORT = {
    "prompts": 6,
    "sample": {"replies": 53, "threads": 7, "median_words": 8.5},
    "arms": {
        "base": {
            "passed": 6,
            "complete": 6,
            "median_words": 12,
            "median_ms": 2500,
            "format_match_pct": 65,
        },
        "profile": {
            "passed": 4,
            "complete": 5,
            "median_words": 8,
            "median_ms": 991,
            "format_match_pct": 89.4,
        },
        "adapter": {
            "passed": 0,
            "complete": 0,
            "median_words": None,
            "median_ms": 0,
            "format_match_pct": None,
        },
    },
    "skipped": 2,
    "extra": "Synthetic output must never appear",
}


def check_blind_drafts(page, ui, state, posts, cards, job):
    model = ui.get_by_label("Training model", exact=True)
    model.select_option(SC117)
    expect(cards).to_have_count(2)
    posts.clear()
    detail = cards.last.locator(".qwen-blind-draft")
    detail.locator("summary").click()
    expect(detail).to_contain_text("No library search")
    task = detail.locator("textarea")
    generate = detail.get_by_role("button", name="Generate 3 drafts")
    expect(generate).to_be_disabled()
    task.fill("  ")
    expect(generate).to_be_disabled()
    task.fill("x" * 401)
    expect(task).to_have_value("x" * 400)
    task.evaluate("el=>el.setSelectionRange(4,11)")
    page.evaluate("readQwenVersions()")
    expect(task).to_be_focused()
    expect(task).to_have_value("x" * 400)
    assert task.evaluate("el=>[el.selectionStart,el.selectionEnd]") == [4, 11]
    assert not posts

    generate.click()
    expect(job).to_contain_text("Blind draft · running")
    expect(job).to_contain_text("1 of 3 drafts written")
    expect(generate).to_be_disabled()
    job.get_by_role("button", name="Stop Learning job").click()
    expect(job).to_contain_text("cancelled")
    expect(generate).to_be_enabled()
    expect(task).to_have_value("x" * 400)
    assert posts == [{"model": SC117, "adapter_id": BLOCKED, "question": "x" * 400}, {}]
    posts.clear()

    question = "Write a quick thank-you for helping me move."
    answers = [
        {"arm": "profile", "answer": "<img src=x> Thanks for all the help!", "truncated": False},
        {"arm": "adapter", "answer": "Thank you for helping with the move.", "truncated": False},
        {"arm": "base", "answer": "Thanks for lifting the", "truncated": True},
    ]
    result = job.locator(".blind-results")
    for index, (option, outcome) in enumerate(
        [
            ("Choose B", "You chose draft B · Adapter"),
            ("Tie", "You chose a tie"),
            ("Skip vote", "You skipped the vote"),
        ]
    ):
        task.fill(question)
        generate.click()
        expect(job).to_contain_text("running")
        expect(result).to_have_count(0)
        task.fill("Keep this new unsent edit")
        with page.expect_response("**/api/learning/qwen-adapters?*"):
            state["job"].update(state="complete", result={"drafts": answers})
            page.evaluate("refreshLearningState()")
        expect(task).to_have_value("Keep this new unsent edit")
        expect(task).to_be_focused()
        expect(result.locator("h4")).to_have_text(["Draft A", "Draft B", "Draft C"])
        expect(result.locator("img")).to_have_count(0)
        expect(result).to_contain_text("<img src=x>")
        expect(result).to_contain_text("This draft was cut short")
        expect(result).not_to_contain_text(question)
        expect(result).not_to_contain_text("Writing profile")
        expect(result).not_to_contain_text("Original model")
        expect(result).not_to_contain_text("Adapter")
        if not index:
            for width in (1366, 390, 320):
                page.set_viewport_size({"width": width, "height": 840})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert result.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                assert detail.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                if folder := os.environ.get("JARVIS_STYLE_SHOTS"):
                    result.screenshot(path=Path(folder) / f"blind-{width}.png")
        result.get_by_role("button", name=option, exact=True).click()
        expect(result).to_contain_text(outcome)
        expect(result.locator("h4")).to_have_text(
            ["Draft A · Writing profile", "Draft B · Adapter", "Draft C · Original model"]
        )
        expect(result.locator(".blind-picked")).to_have_count(0 if index else 1)
        page.evaluate("refreshLearningState()")
        expect(result).to_contain_text(outcome)
        expect(result.get_by_role("button")).to_have_count(0)
        # Reading or voting must never cause an additional write.
        assert posts == [{"model": SC117, "adapter_id": BLOCKED, "question": question}] * (
            index + 1
        )
    expect(cards.last).to_contain_text("Activation blocked")
    model.select_option(qwen4.MODEL)
    expect(cards).to_have_count(1)
    expect(ui).not_to_contain_text("different scores before training")
    expect(cards.first.locator(".qwen-blind-draft textarea")).to_have_value("")


def exercise(page, server):
    errors, posts = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    state = {
        "job": None,
        "runs": [],
        "idle": {"enabled": False, "minimum_new_examples": 10, "model": ""},
        "preferred_model": SC117,
        "models": [
            {
                "id": model,
                "name": name,
                "available": False,
                "trainable": False,
                "trial": True,
                "dataset_export": True,
            }
            for model, name in [
                (qwen4.MODEL, "Qwen 4 35B A3B · GGUF"),
                (SC117, "Qwen 4 35B A3B · Less restrictive · SC117 GGUF"),
            ]
        ],
    }

    def serve(route):
        req = route.request
        query = urlsplit(req.url)
        if not req.url.startswith(server.origin + "/"):
            errors.append("Unexpected external request")
            route.abort()
        elif req.method == "GET":
            if query.path == "/api/learning/state":
                route.fulfill(json=state)
            elif query.path == "/api/learning/qwen-adapters":
                model = parse_qs(query.query)["model"][0]
                ids = (READY, BLOCKED) if model == SC117 else (ORIGINAL,)
                candidates = [
                    {
                        "id": key,
                        "digest": "f" * 64,
                        "skipped": 0,
                        "before": 2.4 if key != BLOCKED else 2.7,
                        "after": 2.2,
                        "steps": 12,
                        "held_out": 9,
                        "activation_block": "One check regressed." if key == BLOCKED else None,
                    }
                    for key in ids
                ]
                route.fulfill(
                    json={
                        "model": model,
                        "active": None,
                        "previous": None,
                        "blocked": False,
                        "candidates": candidates,
                    }
                )
            else:
                route.continue_()
        elif req.method == "POST" and query.path == "/api/learning/qwen-style-check":
            body = req.post_data_json
            posts.append(body)
            state["job"] = {
                **body,
                "action": "qwen-style-check",
                "state": "running",
                "progress": {"stage": "Checking writing", "done": 7, "total": 18},
            }
            if body["model"] == qwen4.MODEL:
                state["job"].update(state="error", error="Synthetic checkpoint unavailable")
            route.fulfill(json=state["job"])
        elif req.method == "POST" and query.path == "/api/learning/qwen-blind-draft":
            body = req.post_data_json
            posts.append(body)
            state["job"] = {
                "model": body["model"],
                "adapter_id": body["adapter_id"],
                "action": "qwen-blind-draft",
                "state": "running",
                "progress": {"stage": "Drafting replies", "done": 1, "total": 3},
            }
            route.fulfill(json=state["job"])
        elif req.method == "POST" and query.path == "/api/learning/stop":
            posts.append(req.post_data_json)
            state["job"].update(state="cancelled")
            route.fulfill(json={"stopped": True})
        else:
            errors.append("Unexpected write")
            route.abort()

    page.route("**/*", serve)
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "learning")
    ui = page.locator("#learning-view")
    model = ui.get_by_label("Training model", exact=True)
    expect(model).to_have_value(SC117)
    versions = ui.locator(".qwen-versions")
    versions.locator("summary").first.click()
    cards = versions.locator("article")
    expect(cards).to_have_count(2)
    expect(versions).to_contain_text("different scores before training")
    expect(cards.nth(1)).to_contain_text("Activation blocked")
    expect(cards.nth(1).get_by_text("Use in personal chat", exact=True)).to_have_count(0)
    expect(versions.get_by_text("Test writing and tools", exact=True)).to_have_count(2)
    action = versions.get_by_role("button", name="Compare writing styles", exact=True)
    expect(action).to_have_count(2)
    expect(cards.first).to_contain_text("No private examples are sent")
    assert not posts

    action.first.click()
    job = ui.locator("[data-running]")
    expect(job).to_contain_text("Writing style comparison · running")
    expect(job).to_contain_text("SC117")
    expect(job).to_contain_text("7 of 18 replies checked")
    expect(job).to_contain_text(READY[:10])
    expect(job.locator("progress")).to_have_attribute("value", "7")
    expect(job.locator("progress")).to_have_attribute("max", "18")
    expect(action.last).to_be_disabled()
    job.get_by_role("button", name="Stop Learning job").click()
    expect(job).to_contain_text("cancelled")
    expect(job.locator("table")).to_have_count(0)
    expect(action.last).to_be_enabled()

    action.last.click()
    expect(job).to_contain_text(BLOCKED[:10])
    expect(job).to_contain_text("running")
    state["job"].update(state="complete", result=REPORT)
    # Let the ordinary three-second Learning poll collect the benchmark.
    result = ui.locator(".style-comparison")
    expect(result).to_be_visible(timeout=8000)
    expect(result).to_contain_text("53 replies across 7 conversations")
    expect(result).to_contain_text("8.5")
    expect(result).to_contain_text("2 training examples")
    expect(result).to_contain_text("cannot judge writing quality")
    expect(ui).not_to_contain_text(REPORT["extra"])
    expect(result.locator("thead th")).to_have_text(["Measure", "Original", "Profile", "Adapter"])
    expected = [
        ["Required words", "6/6", "4/6", "0/6"],
        ["Finished replies", "6/6", "5/6", "0/6"],
        ["Format match", "65%", "89.4%", "—"],
        ["Median words", "12", "8", "—"],
        ["Median time", "2.5 s", "991 ms", "0 ms"],
    ]
    for i, values in enumerate(expected):
        expect(result.locator("tbody tr").nth(i).locator("th,td")).to_have_text(values)
    for width in (1366, 390, 320):
        page.set_viewport_size({"width": width, "height": 840})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert result.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        assert versions.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        if folder := os.environ.get("JARVIS_STYLE_SHOTS"):
            result.screenshot(path=Path(folder) / f"styles-{width}.png")
    expect(cards.last).to_contain_text("Activation blocked")
    model.select_option(qwen4.MODEL)
    expect(cards).to_have_count(1)
    action.first.click()
    expect(job).to_contain_text("Synthetic checkpoint unavailable")
    expect(result).to_have_count(0)
    assert posts == [
        {"model": SC117, "adapter_id": READY},
        {},
        {"model": SC117, "adapter_id": BLOCKED},
        {"model": qwen4.MODEL, "adapter_id": ORIGINAL},
    ]
    check_blind_drafts(page, ui, state, posts, cards, job)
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
            driver.chromium.launch() as browser,
        ):
            app = fixture(root)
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
        "Verified Qwen comparisons, blind voting, draft preservation, cancellation, blocked trials and three layouts."
    )


if __name__ == "__main__":
    main()
