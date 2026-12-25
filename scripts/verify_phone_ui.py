"""Run the iPhone scratchpad against a synthetic local server. No physical phone."""

import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_section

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
        calls = []

        def fake(config, request=None, *, guard=None):
            calls.append((config["transport"], request))
            if request is None:
                return {"data": [{"id": "test-phone", "owned_by": "on-device"}]}
            return {
                "choices": [{"message": {"content": "<b>plain text</b>"}}],
                "usage": {"completion_tokens": 4},
            }

        with LocalServer(("127.0.0.1", 0), app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with (
                    patch("jarvis.phone._call", side_effect=fake),
                    patch(
                        "jarvis.phone_tls.preview",
                        return_value={
                            "tls_pin": "sha256//" + "A" * 43 + "=",
                            "protocol": "TLSv1.3",
                        },
                    ) as identity,
                    sync_playwright() as pw,
                ):
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1380, "height": 880})
                    errors = []
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.goto(server.origin + "/#token=" + app.token)
                    settings_button = page.get_by_role("button", name="Settings", exact=True)
                    settings_button.click()
                    open_section(page, "settings", "phone")

                    def field(name):
                        return page.locator("#phone-" + name)

                    expect(field("wifi")).to_be_visible()
                    field("transport").select_option("usb")
                    expect(field("wifi")).to_be_hidden()
                    expect(field("key")).to_be_disabled()
                    field("probe").click()
                    expect(field("pin")).to_contain_text("sha256//")
                    expect(field("connect")).to_be_disabled()
                    field("match").check()
                    expect(field("key")).to_be_enabled()
                    field("sample").click()
                    expect(field("text")).to_have_value(
                        "List the four seasons in order, starting with spring. Give one sentence about each."
                    )
                    expect(field("from-chat")).to_be_disabled()
                    field("text").fill("Only this example")
                    expect(field("run")).to_be_disabled()
                    assert not calls
                    field("key").fill("test-credential")
                    field("connect").click()
                    expect(field("status")).to_contain_text("Connected over USB")
                    assert calls == [("usb", None)]
                    field("task").select_option("tasks")
                    field("run").click()
                    expect(field("answer")).to_have_text("<b>plain text</b>")
                    expect(field("answer").locator("b")).to_have_count(0)
                    assert calls[-1][1]["messages"][-1]["content"] == "Only this example"
                    expect(field("status")).to_contain_text("4 output tokens")
                    field("draft").click()
                    expect(page.locator("#prompt")).to_have_value("<b>plain text</b>")
                    settings_button.click()
                    open_section(page, "settings", "phone")
                    field("draft").click()
                    expect(field("status")).to_contain_text("already has a draft")
                    field("disconnect").click()
                    expect(field("key")).to_have_value("")
                    expect(field("text")).to_have_value("")
                    expect(field("result")).to_be_hidden()
                    page.set_viewport_size({"width": 375, "height": 812})
                    field("transport").select_option("wifi")
                    expect(field("key")).to_be_disabled()
                    field("address").fill("127.0.0.1")
                    field("probe").click()
                    expect(field("probe-status")).to_contain_text("private IPv4")
                    assert len(calls) == 3
                    field("address").fill("https://192.168.1.15:11434/v1")
                    field("probe").click()
                    field("match").check()
                    field("key").fill("test-credential")
                    field("port").fill("11435")
                    expect(field("key")).to_have_value("")
                    expect(field("connect")).to_be_disabled()
                    field("port").fill("11434")
                    field("probe").click()
                    field("match").check()
                    identity.assert_called_with(
                        {"transport": "wifi", "address": "192.168.1.15", "port": 11434}
                    )
                    field("key").fill("test-credential")
                    field("connect").click()
                    expect(field("status")).to_contain_text("Connected over Wi-Fi")
                    field("from-chat").click()
                    expect(field("text")).to_have_value("<b>plain text</b>")
                    expect(field("sample")).to_be_disabled()
                    assert len(calls) == 4
                    field("text").fill("Synthetic")
                    field("run").click()
                    expect(field("answer")).to_have_text("<b>plain text</b>")
                    expect(field("authorize")).to_be_enabled()
                    assert calls[-1][0] == "wifi"
                    assert field("panel").evaluate("el=>el.scrollWidth <= el.clientWidth + 1")
                    assert not page.evaluate(
                        "JSON.stringify([localStorage,sessionStorage]).includes('test-credential')"
                    )
                    field("authorize").click()
                    expect(field("agent-status")).to_contain_text(
                        "Online · test-phone · iPhone · HTTPS"
                    )
                    expect(field("agents")).to_be_visible()
                    field("forget").click()
                    expect(field("agents")).to_be_hidden()
                    expect(field("forget")).to_be_hidden()
                    page.reload()
                    expect(field("key")).to_have_value("")
                    assert len(calls) == 7
                    assert not errors, errors
                    browser.close()
            finally:
                server.shutdown()
                thread.join()
    print("iPhone panel passed USB, Wi-Fi, explicit transfer, drafts and clearing.")


if __name__ == "__main__":
    main()
