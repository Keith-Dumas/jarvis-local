"""Verify source review and learning controls in a disposable Chromium session."""

import hashlib
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.training_models import DEFAULT_TRAINING_MODEL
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
        sample = settings.inbox / "synthetic.md"
        excerpt = "The operations team approved a cedar test fixture."
        sample.write_text(excerpt)
        result = app.imports.import_path(sample)
        record = app.imports.store.records(result["id"])["records"][0]
        backend = app.learning.backend
        qwen = "qwen3.5-0.8b"
        default = backend.profile(DEFAULT_TRAINING_MODEL).name
        profile = backend.profile(qwen)
        worker_calls = []

        def worker(action, request, directory, fd, *, cancel=None, progress=None):
            worker_calls.append((action, request["model"], bool(directory)))
            if action == "ask":
                return {
                    "answer": "Trained adapter fixture" if directory else "Original model fixture"
                }
            progress({"stage": "Training", "done": 1, "total": 1})
            files = {}
            for name in ("adapter_config.json", "adapter_model.safetensors"):
                content = f"{request['model']} fixture {name}".encode()
                (directory / name).write_bytes(content)
                files[name] = hashlib.sha256(content).hexdigest()
            selected = backend.profile(request["model"])
            return {
                "base": selected.base,
                "revision": selected.revision,
                "format": 1,
                "files": files,
                "steps": len(request["pairs"]),
                "training_message_ids": [pair["id"] for pair in request["pairs"]],
                "heldout_message_ids": [],
            }

        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                patch.object(backend, "model_available", return_value=True),
                patch("jarvis.qwen4_trial.installed", return_value=False),
                patch.object(backend, "_run", worker),
                sync_playwright() as p,
            ):
                browser = p.chromium.launch()
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                open_workspace(page, "learning")
                ui = page.locator("#learning-view")
                expect(ui).to_be_visible()
                ui.get_by_text("Add a question from a source", exact=True).click()
                ui.get_by_label("Record ID").fill(record["id"])
                ui.get_by_label("Exact excerpt").fill(excerpt)
                ui.get_by_label("Question", exact=True).fill("What did the team approve?")
                ui.get_by_label("Reviewed answer").fill("A cedar test fixture.")
                ui.get_by_role("button", name="Preview example").click()
                expect(ui.get_by_text("Source-grounded answer")).to_be_visible()
                ui.get_by_role("button", name="Approve example").click()
                expect(ui.get_by_text("Review saved.")).to_be_visible()
                ui.get_by_text("Review training dataset").click()
                expect(ui.get_by_text("1 example ready", exact=False)).to_be_visible()
                training_model = ui.get_by_label("Training model", exact=True)
                expect(training_model).to_have_value(DEFAULT_TRAINING_MODEL)
                expect(
                    ui.get_by_role("button", name=f"Train {default}", exact=True)
                ).to_be_enabled()
                training_model.select_option("jarvis-qwen4:latest")
                expect(
                    ui.get_by_text("Its experimental GGUF trainer is separate", exact=False)
                ).to_be_visible()
                expect(
                    ui.get_by_role("button", name="Train Qwen 4 35B A3B · GGUF").or_(
                        ui.get_by_role("button", name="Run local Qwen 4 trial")
                    )
                ).to_be_disabled()
                save_dataset = ui.get_by_role("button", name="Save Qwen 4 dataset locally")
                expect(save_dataset).to_be_enabled()
                save_dataset.click()
                expect(ui.get_by_text("Dataset saved to ", exact=False)).to_be_visible()
                exported = list((root / "learning-datasets").glob("qwen4-*"))
                assert len(exported) == 1
                assert "A cedar test fixture." in (exported[0] / "train.jsonl").read_text()
                training_model.select_option(qwen)
                train = ui.get_by_role("button", name=f"Train {profile.name}", exact=True)
                expect(train).to_be_enabled()
                train.click()
                expect(ui.get_by_text("Training · complete · Training")).to_be_visible(
                    timeout=10000
                )
                expect(ui.get_by_role("heading", name=f"{profile.name} adapter")).to_be_visible()
                expect(
                    ui.get_by_text(f"Base revision {profile.revision}", exact=True)
                ).to_be_visible()
                ui.get_by_role("button", name="Activate adapter").click()
                expect(ui.get_by_text("Active adapter ", exact=False)).to_be_visible()
                ui.get_by_label("Comparison question").fill("What did the team approve?")
                ui.get_by_role("button", name="Compare with original model").click()
                expect(ui.get_by_text("Original model fixture")).to_be_visible()
                expect(ui.get_by_text("Trained adapter fixture")).to_be_visible()
                ui.get_by_role("button", name="Roll back active adapter").click()
                expect(ui.get_by_text("Original model is active.")).to_be_visible()
                assert worker_calls == [
                    ("train", qwen, True),
                    ("ask", qwen, False),
                    ("ask", qwen, True),
                ]
                ui.get_by_label("Train newly approved examples while JARVIS is idle").check()
                idle_model = ui.get_by_label("Idle training model")
                idle_model.select_option(qwen)
                ui.get_by_role("button", name="Save idle training").click()
                page.wait_for_function(
                    "async expected => (await api('learning/state')).idle.model === expected",
                    arg=qwen,
                )
                training_model.select_option(DEFAULT_TRAINING_MODEL)
                expect(idle_model).to_have_value(qwen)
                expect(
                    ui.get_by_label("Train newly approved examples while JARVIS is idle")
                ).to_be_checked()
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors, errors
                browser.close()
                print(
                    "Verified source review, model-specific preview and training, matched base comparison, rollback, idle model and mobile layout."
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
