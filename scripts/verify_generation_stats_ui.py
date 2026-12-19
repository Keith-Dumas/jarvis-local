"""Exercise per-reply generation counters in Chromium using a disposable JARVIS library."""

import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider, new_chat, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.streaming import Cancelled
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class TimingProvider(Provider):
    def __init__(self):
        super().__init__()
        self.finish = threading.Event()
        self.first_sample = threading.Event()

    def chat_stream(self, model, messages, tools=None, cancel=None):
        question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if question == "Stream a local example.":
            yield {"message": {"content": "Local "}, "done": False}
            if not self.first_sample.wait(10):
                raise RuntimeError("Timed out waiting for browser startup assertion")
            yield {
                "message": {"content": "example"},
                "timings": {"predicted_n": 3, "predicted_ms": 100},
                "done": False,
            }
            if not self.finish.wait(10):
                raise RuntimeError("Timed out waiting for browser live assertion")
            yield {
                "message": {"content": "."},
                "timings": {"predicted_n": 7, "predicted_ms": 200, "prompt_n": 29, "cache_n": 811},
                "done": True,
            }
        elif question == "Interrupt this reply.":
            yield {
                "message": {"content": "Partial output"},
                "timings": {"predicted_n": 3, "predicted_ms": 50},
                "done": False,
            }
            if cancel.wait(10):
                raise Cancelled("Turn cancelled")
            raise RuntimeError("Timed out waiting for browser cancellation")
        elif question == "Inspect the test workspace." and messages[-1]["role"] != "tool":
            yield {
                "message": {
                    "content": "Inspecting the workspace.",
                    "tool_calls": [{"function": {"name": "list_files", "arguments": {}}}],
                },
                "eval_count": 6,
                "eval_duration": 1_000_000_000,
                "done": True,
            }
        elif question == "Inspect the test workspace.":
            yield {
                "message": {"content": "Inspection complete."},
                "eval_count": 9,
                "eval_duration": 300_000_000,
                "done": True,
            }
        else:
            yield {"message": {"content": "An answer without timing data."}, "done": True}


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            "qwen3.5:4b",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db = Database(settings.database)
        provider = TimingProvider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        db.upsert_memory("name", "Rowan", "synthetic_test")
        app = WebApp(agent, "synthetic-counter-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                new_chat(page)
                send = page.locator("#send")
                bubbles = page.locator("#messages .message.assistant")
                all_rates = bubbles.locator(".generation-stats")
                latest_rate = bubbles.last.locator(".generation-stats")

                def submit(prompt):
                    page.locator("#prompt").fill(prompt)
                    send.click()

                meter = page.locator("#chat-live")
                limits = page.locator("#chat-tokens")
                expect(meter).to_be_hidden()
                submit("Stream a local example.")
                expect(bubbles.last.locator(".message-body")).to_have_text("Local")
                expect(latest_rate).to_have_count(0)
                expect(limits).to_be_disabled()
                expect(meter).to_have_text("Writing reply")
                provider.first_sample.set()
                expect(meter).to_have_text("20.0 tok/s · 3 tokens")
                expect(latest_rate).to_have_text("20.0 tok/s · 3 tokens")
                expect(latest_rate).to_have_attribute("aria-live", "off")
                provider.finish.set()
                expect(send).to_be_enabled()
                expect(latest_rate).to_have_text("30.0 tok/s · 7 tokens · 811 input tokens reused")
                assert "29 new input tokens" in latest_rate.get_attribute("title")
                expect(all_rates).to_have_count(1)
                expect(meter).to_be_hidden()
                expect(meter).to_be_empty()
                expect(limits).to_be_enabled()

                submit("Inspect the test workspace.")
                expect(send).to_be_enabled()
                expect(all_rates).to_have_text(
                    [
                        "30.0 tok/s · 7 tokens · 811 input tokens reused",
                        "6.0 tok/s · 6 tokens",
                        "30.0 tok/s · 9 tokens",
                    ]
                )
                submit("What is my name?")
                expect(send).to_be_enabled()
                expect(bubbles.last).to_contain_text("Rowan")
                expect(latest_rate).to_have_count(0)
                submit("Answer without measurements.")
                expect(send).to_be_enabled()
                expect(latest_rate).to_have_count(0)
                submit("Interrupt this reply.")
                expect(latest_rate).to_have_text("40.0 tok/s · 3 tokens")
                expect(meter).to_have_text("40.0 tok/s · 3 tokens")
                page.locator("#stop").click()
                expect(send).to_be_enabled()
                expect(latest_rate).to_have_count(0)

                expect(meter).to_be_hidden()
                expect(meter).to_be_empty()
                conversation = db.conversations()[0]["id"]
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                open_workspace(page, "chat")
                page.locator(f'[data-conversation="{conversation}"]').click()
                expect(all_rates).to_have_text(
                    [
                        "30.0 tok/s · 7 tokens · 811 input tokens reused",
                        "6.0 tok/s · 6 tokens",
                        "30.0 tok/s · 9 tokens",
                    ]
                )
                expect(bubbles.last).to_contain_text("Incomplete turn")
                for width in (390, 320):
                    page.set_viewport_size({"width": width, "height": 844})
                    assert all_rates.evaluate_all(
                        "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
                    )
                new_chat(page)
                expect(all_rates).to_have_count(0)
                browser.close()
                assert not errors, errors
                print(
                    json.dumps(
                        {
                            "passed": True,
                            "synthetic_data_only": True,
                            "live_and_final": True,
                            "sticky_rate_clears": True,
                            "tool_rounds": True,
                            "history": True,
                            "cancellation": True,
                            "untimed_and_memory": True,
                            "mobile_widths": [390, 320],
                            "javascript_errors": errors,
                        }
                    )
                )
        finally:
            provider.first_sample.set()
            provider.finish.set()
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
