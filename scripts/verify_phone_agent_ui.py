"""Synthetic iPhone registration and disconnect. No real phone, model or library."""

import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_section

from jarvis import phone, phone_agent
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import LocalServer, WebApp


def exercise(page, app, server):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.origin + "/#token=" + app.token)

    def panel():
        page.get_by_role("button", name="Settings", exact=True).click()
        open_section(page, "settings", "phone")

    def field(name):
        return page.locator("#phone-" + name)

    panel()
    expect(field("authorize")).to_be_disabled()
    field("provider").select_option("pocketpal")
    expect(field("port")).to_have_value("8080")
    field("key").fill("synthetic-test-key")
    field("connect").click()
    expect(field("status")).to_contain_text("Connected over USB")
    expect(field("authorize")).to_be_enabled()
    assert not phone_agent.describe(app)["enabled"]
    field("authorize").click()
    expect(field("agent-status")).to_contain_text("Online · test <phone>")
    expect(field("agent-status").locator("phone")).to_have_count(0)
    assert phone_agent.describe(app)["enabled"]
    assert "synthetic-test-key" not in json.dumps(phone_agent.describe(app))
    assert "synthetic-test-key" not in page.evaluate(
        "JSON.stringify([localStorage,sessionStorage])"
    )
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 840})
        assert field("panel").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    page.set_viewport_size({"width": 1380, "height": 880})
    page.reload()
    panel()
    expect(field("key")).to_have_value("")
    expect(field("forget")).to_be_visible()
    field("forget").click()
    expect(field("forget")).to_be_hidden()
    assert not phone_agent.describe(app)["enabled"]
    field("provider").select_option("pocketpal")
    field("key").fill("test-key-synthetic")
    field("connect").click()
    expect(field("status")).to_contain_text("Connected over USB")
    field("authorize").click()
    expect(field("agent-status")).to_contain_text("Online")
    field("disconnect").click()
    expect(field("forget")).to_be_hidden()
    assert not phone_agent.describe(app)["enabled"]
    field("transport").select_option("wifi")
    field("address").fill("192.168.0.9")
    field("key").fill("test-key-synthetic")
    field("connect").click()
    expect(field("status")).to_contain_text("Connected over Wi-Fi")
    expect(field("authorize")).to_be_disabled()
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        settings = Settings(
            root,
            root / "sandbox",
            root / "db",
            "http://127.0.0.1:1",
            "test-model",
            "test-embed",
            4,
            20,
            import_watch=False,
        )
        app = WebApp(JarvisAgent.create(settings), "test-desktop-auth-" * 3)

        def fake(config, request=None, *, check_auth=False, guard=None):
            assert request is None
            if guard:
                assert config["transport"] == "usb"
                guard.pin(42, "test-phone")
            if check_auth:
                return {}
            return {
                "data": [
                    {
                        "id": "test <phone>",
                        "owned_by": "pocketpal"
                        if config["provider"] == "pocketpal"
                        else "on-device",
                    }
                ]
            }

        with LocalServer(("127.0.0.1", 0), app) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(phone, "_call", side_effect=fake), sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1380, "height": 880})
                    exercise(page, app, server)
                    browser.close()
            finally:
                phone_agent.forget(app)
                server.shutdown()
                thread.join()
    print(
        "Verified USB consent, scratchpad isolation, temporary registration, reload, removal, Wi-Fi exclusion and 320px layout."
    )


if __name__ == "__main__":
    main()
