"""Model preferences, RAM fallback and rejection recovery on a temporary library."""

import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider, open_section, open_workspace

from jarvis import qwen4
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.model_controls import read_policy
from jarvis.model_tiers import TIERS
from jarvis.retrieval import Retriever
from jarvis.routing import MODELS
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class TierProvider(Provider):
    def __init__(self):
        super().__init__()
        self.calls = []

    def models(self):
        return (
            [profile["model"] for profile in TIERS.values()]
            + list(MODELS)
            + list(qwen4.CHECKPOINTS)
        )

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.calls.append((model, messages))
        yield {"message": {"content": "Model selected: " + model}, "done": True}


def new_chat(page):
    button = page.locator("#new-chat")
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            MODELS[0],
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), TierProvider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        db.upsert_memory("test_notebook", "My test notebook is green", "synthetic_test")
        memory = {"available": 40}
        with (
            patch("jarvis.routing.available_memory_gib", side_effect=lambda: memory["available"]),
            patch(
                "jarvis.readiness.memory_snapshot",
                side_effect=lambda: {
                    "state": "observed",
                    "total_gib": 40,
                    "available_gib": memory["available"],
                },
            ),
            patch(
                "jarvis.model_controls.gpu_snapshot",
                return_value={
                    "state": "observed",
                    "devices": [
                        {
                            "name": "Synthetic GPU",
                            "total_vram_bytes": 6144 * 2**20,
                            "used_vram_bytes": 600 * 2**20,
                        }
                    ],
                },
            ),
            patch(
                "jarvis.model_controls.memory_snapshot",
                side_effect=lambda: {"total_gib": 40, "available_gib": memory["available"]},
            ),
        ):
            app = WebApp(agent, "synthetic-token-" * 3)
            server = LocalServer(("127.0.0.1", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            errors = []
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1100})
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(server.origin + "/#token=" + app.token)
                    page.locator("#shell").wait_for(state="visible")
                    assert page.request.get(server.origin + "/api/model-settings").status == 403
                    # The first-run path can recover without reloading or losing a draft.
                    no_models = {"empty": True}

                    def empty_status(route):
                        response = route.fetch()
                        body = response.json()
                        if no_models["empty"]:
                            body.update(models=[], ollama_error="Offline")
                        route.fulfill(response=response, json=body)

                    page.route("**/api/status", empty_status)
                    page.reload()
                    page.locator("#shell").wait_for(state="visible")
                    new_chat(page)
                    setup = page.locator(".chat-setup")
                    expect(setup).to_be_visible()
                    setup.get_by_role("button", name="Search library").click()
                    expect(page.locator("#library-section-search")).to_be_visible()
                    open_workspace(page, "chat")
                    prompt = page.locator("#prompt")
                    prompt.fill("Keep this draft")
                    no_models["empty"] = False
                    setup.get_by_role("button", name="Check again").click()
                    expect(setup).to_be_hidden()
                    expect(prompt).to_have_value("Keep this draft")
                    expect(page.locator(".suggestions button").first).to_be_disabled()
                    prompt.fill("")
                    expect(page.locator(".suggestions button").first).to_be_enabled()
                    page.unroute("**/api/status")
                    assert not provider.calls
                    for view in ["home", "library", "projects", "memory", "activity", "settings"]:
                        open_workspace(page, view)
                        expect(page.locator(f"#{view}-view")).to_be_visible()
                    open_workspace(page, "chat")
                    open_workspace(page, "settings")
                    open_section(page, "settings", "models")
                    expect(page.locator("#models-dialog")).to_contain_text("40.0 GiB RAM available")
                    assert not provider.calls
                    page.locator("#model-policy").select_option("adaptive")
                    page.get_by_role("button", name="Save default", exact=True).click()
                    expect(page.locator("#model-preference-result")).to_contain_text("Saved")
                    assert read_policy(db) == "adaptive"
                    open_section(page, "settings", "tools")
                    catalog = page.locator("#settings-section-tools")
                    expect(catalog).to_contain_text(str(settings.workspace))
                    expect(catalog).to_contain_text(str(settings.inbox))
                    catalog.get_by_text("read_file", exact=True).click()
                    expect(catalog).to_contain_text("path · string · required")
                    open_section(page, "settings", "tokens")
                    expect(page.locator("#token-recommendations")).to_contain_text("High-memory")
                    # Sizing is read-only. The preview never calls a model or saves a draft.
                    check = page.locator("#check-capacity")
                    page.locator("#capacity-model").select_option(qwen4.ABLITERATED_MODEL)
                    previous = agent.settings.context_tokens
                    with (
                        patch("jarvis.model_capacity.qwen4.assets", return_value=True),
                        patch("jarvis.model_capacity._cgroup_available", return_value=None),
                        patch(
                            "jarvis.model_capacity.memory_snapshot",
                            return_value={"total_bytes": 40 * 2**30, "available_bytes": 33 * 2**30},
                        ),
                        patch(
                            "jarvis.model_capacity.gpu_snapshot",
                            return_value={
                                "state": "observed",
                                "devices": [
                                    {
                                        "name": "Mock accelerator",
                                        "total_vram_bytes": 6 * 2**30,
                                        "used_vram_bytes": 0,
                                    }
                                ],
                            },
                        ),
                    ):
                        check.click()
                        result = page.locator("#capacity-result")
                        expect(result).to_contain_text("Mock accelerator")
                        expect(result).to_contain_text("262,144")
                        for width in [390, 320, 1440]:
                            page.set_viewport_size({"width": width, "height": 900})
                            assert page.locator("#workspace-view").evaluate(
                                "el=>el.scrollWidth<=el.clientWidth+1"
                            )
                        page.locator("#preview-capacity").click()
                        expect(page.locator("#context-token-budget")).to_have_value("262144")
                        expect(page.locator("#token-scope")).to_have_value("qwen4")
                        page.locator("#context-token-budget").fill("32768")
                        page.once("dialog", lambda prompt: prompt.dismiss())
                        page.locator("#preview-capacity").click()
                        expect(page.locator("#context-token-budget")).to_have_value("32768")
                        assert agent.settings.context_tokens == previous
                        page.get_by_role("button", name="Discard edits", exact=True).click()
                        expect(result).to_be_empty()
                        page.locator("#token-scope").select_option("shared")
                    page.locator("#context-token-budget").fill("16384")
                    page.locator("#response-token-budget").fill("4096")
                    page.get_by_role("button", name="Save allocation", exact=True).click()
                    expect(page.locator("#token-settings-result")).to_contain_text("Saved")
                    assert agent.settings.context_tokens == 16384
                    assert agent.settings.response_tokens == 4096
                    page.reload()
                    page.locator("#shell").wait_for(state="visible")
                    open_workspace(page, "settings")
                    open_section(page, "settings", "tokens")
                    expect(page.locator("#context-token-budget")).to_have_value("16384")
                    expect(page.locator("#response-token-budget")).to_have_value("4096")
                    page.get_by_role("button", name="Use Qwen 4 estimate").click()
                    expect(page.locator("#token-scope")).to_have_value("qwen4")
                    expect(page.locator("#context-token-budget")).to_have_value("1048576")
                    expect(page.locator("#response-token-budget")).to_have_value("4096")
                    page.get_by_role("button", name="Discard edits", exact=True).click()
                    expect(page.locator("#context-token-budget")).to_have_value("16384")
                    page.get_by_role("button", name="Shorter replies").click()
                    expect(page.locator("#response-token-budget")).to_have_value("8192")
                    page.get_by_role("button", name="Maximum context and reply").click()
                    expect(page.locator("#context-token-budget")).to_have_attribute(
                        "max", "1048576"
                    )
                    expect(page.locator("#response-token-budget")).to_have_value("65536")
                    page.get_by_role("button", name="Save allocation", exact=True).click()
                    expect(page.locator("#token-settings-result")).to_contain_text("Saved")
                    expect(page.locator("#context-token-budget")).to_be_enabled()
                    assert agent.settings.context_tokens == 16384
                    page.locator("#token-scope").select_option("shared")
                    expect(page.locator("#response-token-budget")).to_have_attribute("max", "32768")
                    expect(page.locator("#context-token-budget")).to_have_attribute("max", "131072")
                    expect(page.locator("#context-token-budget")).to_have_value("16384")
                    page.locator("#token-scope").select_option("qwen4")
                    expect(page.locator("#response-token-budget")).to_have_value("65536")
                    expect(page.locator("#context-token-budget")).to_have_value("1048576")
                    # Quick edits in chat must not replace unfinished work in Settings.
                    page.locator("#response-token-budget").fill("2500")
                    new_chat(page)
                    web = page.locator("#chat-auto-web")
                    expect(web).to_have_attribute("aria-pressed", "true")
                    web.click()
                    expect(web).to_have_attribute("aria-pressed", "false")
                    expect(page.locator("#prompt")).to_have_attribute("maxlength", "8000")
                    page.locator("#model").select_option(qwen4.MODEL)
                    expect(page.locator("#prompt")).to_have_attribute("maxlength", "1048576")
                    caps = page.locator("#chat-tokens")
                    expect(caps).to_contain_text("65,536")
                    expect(caps).to_have_attribute(
                        "title",
                        "Tokens · 1,048,576 context · 65,536 maximum reply. Adjust here.",
                    )
                    expect(caps).to_have_attribute("aria-controls", "quick-tokens")
                    prompt.fill("Keep my draft while adjusting tokens")
                    caps.click()
                    quick = page.locator("#quick-tokens")
                    expect(quick).to_be_visible()
                    expect(page.locator("#quick-token-scope")).to_contain_text("Both laptop Qwen")
                    expect(page.locator("#quick-token-scope")).to_contain_text("unsaved edits")
                    expect(page.locator("#quick-context")).to_have_value("1048576")
                    expect(page.locator("#quick-reply")).to_have_value("65536")
                    page.locator("#quick-reply").fill("3000")
                    quick.get_by_role("button", name="Cancel").click()
                    expect(quick).to_be_hidden()
                    expect(caps).to_contain_text("65,536")
                    page.locator("#model").select_option("")
                    expect(caps).to_contain_text("4,096")
                    caps.click()
                    expect(page.locator("#quick-token-scope")).to_contain_text("Shared defaults")
                    expect(page.locator("#quick-context")).to_have_value("16384")
                    expect(page.locator("#quick-reply")).to_have_value("4096")
                    quick.get_by_role("button", name="2K reply", exact=True).click()
                    expect(page.locator("#quick-reply")).to_have_value("2048")
                    quick.get_by_role("button", name="Save limits").click()
                    expect(quick).to_be_hidden()
                    expect(caps).to_contain_text("2,048")
                    assert agent.settings.response_tokens == 2048
                    expect(prompt).to_have_value("Keep my draft while adjusting tokens")
                    # Preserve an unsaved Qwen change when opening from a shared model.
                    open_workspace(page, "settings")
                    open_section(page, "settings", "tokens")
                    expect(page.locator("#token-scope")).to_have_value("qwen4")
                    expect(page.locator("#response-token-budget")).to_have_value("2500")
                    page.get_by_role("button", name="Discard edits", exact=True).click()
                    expect(page.locator("#response-token-budget")).to_have_value("65536")
                    open_workspace(page, "chat")
                    caps.click()
                    expect(page.locator("#quick-token-scope")).to_contain_text("Shared defaults")
                    expect(page.locator("#quick-reply")).to_have_value("2048")
                    quick.get_by_role("button", name="Cancel").click()
                    expect(quick).to_be_hidden()
                    expect(prompt).to_have_value("Keep my draft while adjusting tokens")
                    page.locator("#model").select_option("")
                    expect(page.locator("#model option").first).to_have_text("Auto · Adaptive")
                    for question, tier in [
                        ("Hello", "fast"),
                        ("Tell me about Cedar", "balanced"),
                        ("Analyze the Cedar tradeoffs", "heavy"),
                    ]:
                        page.locator("#prompt").fill(question)
                        page.locator("#send").click()
                        expect(
                            page.locator("#messages .message.assistant .message-body").last
                        ).to_have_text("Model selected: " + TIERS[tier]["model"])
                        expect(page.locator("#send")).to_be_enabled()
                    assert all(
                        "My test notebook is green" in messages[0]["content"]
                        for _, messages in provider.calls
                    )
                    memory["available"] = 12
                    page.locator("#prompt").fill("Analyze more Cedar tradeoffs")
                    page.locator("#send").click()
                    expect(page.locator("#route")).to_contain_text("RAM headroom")
                    expect(page.locator("#send")).to_be_enabled()
                    assert provider.calls[-1][0] == TIERS["balanced"]["model"]
                    open_workspace(page, "settings")
                    open_section(page, "settings", "models")
                    expect(
                        page.get_by_role("button", name="Use Heavy for this chat", exact=True)
                    ).to_be_disabled()
                    out = Path(__file__).resolve().parents[1] / "dist"
                    page.screenshot(path=str(out / "jarvis-models.png"))
                    page.set_viewport_size({"width": 390, "height": 844})
                    expect(page.locator("#models-dialog")).to_contain_text("Below RAM threshold")
                    assert page.locator("#models-dialog").evaluate(
                        "el=>el.scrollWidth<=el.clientWidth+1"
                    )
                    page.screenshot(path=str(out / "jarvis-models-mobile.png"))
                    conversation = db.conversations()[0]["id"]
                    open_workspace(page, "chat")
                    before = len(db.transcript(conversation)["turns"])
                    call_count = len(provider.calls)
                    page.locator("#model").select_option(TIERS["heavy"]["model"])
                    page.locator("#prompt").fill("Please analyze my project")
                    page.locator("#send").click()
                    expect(page.locator("#notice")).to_contain_text("36 GiB")
                    expect(page.locator("#send")).to_be_enabled()
                    expect(page.locator("#prompt")).to_have_value("Please analyze my project")
                    assert len(provider.calls) == call_count
                    assert len(db.transcript(conversation)["turns"]) == before
                    expect(page.locator("#messages .answer-evidence-button")).to_have_count(before)
                    memory["available"] = 24
                    open_workspace(page, "settings")
                    open_section(page, "settings", "models")
                    page.locator("#model-policy").select_option("qwen4_abliterated")
                    page.get_by_role("button", name="Save default", exact=True).click()
                    expect(page.locator("#model-preference-result")).to_contain_text("Saved")
                    assert read_policy(db) == "qwen4_abliterated"
                    new_chat(page)
                    expect(page.locator("#prompt")).to_have_attribute("maxlength", "1048576")
                    expect(caps).to_contain_text("65,536")
                    expect(caps).to_be_visible()
                    assert page.locator("#composer").evaluate(
                        "el => el.scrollWidth <= el.clientWidth + 1"
                    )
                    expect(page.locator("#model option").first).to_have_text(
                        "Qwen 4 · Less restrictive · Default"
                    )
                    expect(page.locator(f'#model option[value="{qwen4.MODEL}"]')).to_have_count(1)
                    page.locator("#prompt").fill("Write one fictional detective line")
                    page.locator("#send").click()
                    expect(
                        page.locator("#messages .message.assistant .message-body").last
                    ).to_have_text("Model selected: " + qwen4.ABLITERATED_MODEL)
                    browser.close()
                assert not errors, errors
                result = {
                    "synthetic_data_only": True,
                    "read_only_availability": True,
                    "saved_policy_after_reload": True,
                    "adaptive_three_profiles": True,
                    "shared_memory_context": True,
                    "ram_fallback_explained": True,
                    "manual_heavy_rejected_before_inference": True,
                    "rejected_prompt_restored_no_old_evidence_attached": True,
                    "desktop_mobile": True,
                    "empty_chat_model_recovery": True,
                    "composer_preserves_unsaved_token_edits": True,
                    "less_restrictive_default_and_stock_override": True,
                    "javascript_errors": errors,
                }
                (out / "model-controls-browser-verification.json").write_text(
                    json.dumps(result, indent=2) + "\n"
                )
                print(json.dumps(result))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)


if __name__ == "__main__":
    main()
