"""Verify inbox training review on a disposable local library and simulated tokenizer."""

import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace

from jarvis import model_controls, qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import LocalServer, WebApp


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        settings = Settings(
            root,
            root / "work",
            root / "db",
            "http://127.0.0.1:1",
            "test-model",
            "test-embed",
            4,
            20,
            import_watch=False,
        )
        app = WebApp(JarvisAgent.create(settings), "synthetic-browser-token-" * 3)
        model_controls.save_policy(app.agent.database, "qwen4_abliterated")
        records = []
        for i, reply in enumerate(("I prefer cedar.", "My favorite color is blue.")):
            mapping = {}
            for part, (role, text) in enumerate(
                (("assistant", "I prefer GPT words."), ("user", reply))
            ):
                key = f"test-{i}-{part}"
                mapping[key] = {
                    "parent": f"test-{i}-0" if part else None,
                    "message": {
                        "id": key,
                        "author": {"role": role},
                        "create_time": 1700000000 + part,
                        "content": {"content_type": "text", "parts": [text]},
                    },
                }
            records.append(
                {"mapping": mapping, "current_node": key, "id": f"thread-{i}", "title": "Synthetic"}
            )
        sample = settings.inbox / "conversations.json"
        sample.write_text(json.dumps(records))
        app.imports.import_path(sample)
        app.imports.store.identify("chatgpt", "user")
        with LocalServer(("127.0.0.1", 0), app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with (
                    patch("jarvis.qwen4_trial.installed", return_value=True),
                    patch("jarvis.qwen4_trial.latest", return_value=None),
                    patch(
                        "jarvis.qwen4_lengths.preflight",
                        side_effect=lambda m, p: [52, 65][: len(p)],
                    ),
                    sync_playwright() as pw,
                ):
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1380, "height": 880})
                    errors = []
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.goto(server.origin + "/#token=" + app.token)
                    open_workspace(page, "learning")
                    ui = page.locator("#learning-view")
                    pane = ui.locator(".learning-priority")
                    expect(ui.get_by_label("Training model", exact=True)).to_have_value(
                        qwen4.ABLITERATED_MODEL
                    )
                    ui.get_by_role("button", name="New ChatGPT conversations").click()
                    expect(ui.get_by_text("Owner reply", exact=True)).to_have_count(2)
                    expect(ui).to_contain_text("2 pending replies from 2 conversations.")
                    expect(ui).to_contain_text("52 tokens · Fits this trial")
                    expect(ui).to_contain_text("65 tokens · Too long for this trial")
                    expect(pane.locator(".priority-source strong").first).to_have_text("2")
                    pane.get_by_role("button", name="Review ChatGPT statements").click()
                    expect(pane.locator("article")).to_have_count(2)
                    expect(pane).not_to_contain_text("GPT words")
                    expect(pane).to_contain_text("Too long for this trial")
                    expect(pane.get_by_text("Approve statements (0)")).to_be_disabled()
                    pane.get_by_label("Select statement").first.check()
                    pane.get_by_text("Approve statements (1)").click()
                    expect(pane).to_contain_text("Approved 1 statement.")
                    pane.get_by_label("Select statement").check()
                    pane.get_by_text("Exclude statements (1)").click()
                    expect(pane).to_contain_text("Excluded 1 statement.")
                    expect(pane.locator("article")).to_have_count(0)
                    ui.get_by_role("button", name="Preview ChatGPT replies").click()
                    expect(ui.get_by_text("Owner reply", exact=True)).to_have_count(2)
                    ui.get_by_text("Review training dataset", exact=True).click()
                    expect(ui).to_contain_text("Fits this trial · 1 training · 0 held out")
                    expect(ui.get_by_role("button", name="Run local Qwen 4 trial")).to_be_disabled()
                    page.set_viewport_size({"width": 380, "height": 812})
                    page.wait_for_timeout(120)
                    assert pane.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                    assert len(app.learning.dataset.training_pairs()) == 1
                    assert not errors, errors
                    browser.close()
                    print(
                        "Verified ChatGPT roles, approval, exclusion, short-trial fit and mobile width."
                    )
            finally:
                server.shutdown()
                thread.join(5)


if __name__ == "__main__":
    main()
