"""Exercise Security Center on a temporary fixture with fake local AI and host controls."""

import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import (
    agents,
    defense_evidence,
    defense_link,
    defense_network,
    defense_posture,
    defense_signals,
)
from jarvis.web import LocalServer


def exercise(browser, server, width, network, start, wait, cancel):
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors, outside = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: outside.append(1) if not r.url.startswith(server.origin) else None)
    page.set_default_timeout(7000)

    def find(key):
        return page.locator("#sec-" + key)

    def layout():
        for sel in ("#security-view", "#sec-panel", ".app-chrome", "body"):
            assert page.locator(sel).first.evaluate("e=>e.scrollWidth<=e.clientWidth+2"), (
                width,
                sel,
            )

    def photo(name):
        if os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
            top = Path(os.environ["JARVIS_FIXTURE_SCREENSHOTS"])
            page.screenshot(path=top / f"security-{width}-{name}.png")

    for mock in (start, wait, cancel):
        mock.reset_mock()
    wait.side_effect = None
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "security")
    expect(find("indicators")).to_contain_text("Unavailable")
    expect(find("indicators")).to_contain_text("64%")
    expect(find("net")).to_be_enabled()
    expect(page.locator("#bounties-view")).to_have_count(0)
    start.assert_not_called()
    layout()
    photo("ready")
    open_workspace(page, "chat")
    page.locator("#security-emergency").click()
    expect(find("first")).to_be_visible()
    expect(find("answer")).to_contain_text("Local advice <img>")
    expect(find("answer").locator("img")).to_have_count(0)
    expect(find("answer").locator("strong")).to_have_text("Local advice")
    assert start.call_count == 1
    assert start.call_args.kwargs["allow_tools"] is False
    assert start.call_args.kwargs["mode"] == "solo"
    layout()
    photo("emergency")
    find("picks").locator('[data-scene="account"]').click()
    expect(find("steps")).to_contain_text("two-factor")
    expect(find("answer")).to_contain_text("Local advice")
    assert start.call_count == 2
    # Test a burst of clicks, an actual stop request, and a subsequent fresh attempt.
    wait.side_effect = lambda *a, **k: dict(status="cancelled" if cancel.called else "running")
    page.evaluate("for(let i=0;i<5;i++)window.jarvisDefense.start()")
    expect(find("stop")).to_be_visible()
    expect(find("ai-state")).to_contain_text("assessing")
    find("stop").click()
    expect(find("ai-state")).to_contain_text("stopped")
    assert start.call_count == 3 and cancel.call_count == 1
    wait.side_effect = None
    find("retry").click()
    expect(find("answer")).to_contain_text("Local advice")
    assert start.call_count == 4
    # No action is performed when a confirmation is dismissed.
    find("remote").click()
    expect(find("confirm")).to_be_visible()
    find("no").click()
    assert not server.app.team.remote_paused
    for key, label in (
        ("remote", "Resume"),
        ("remote", "Pause"),
        ("net", "Reconnect"),
        ("net", "Disconnect"),
    ):
        find(key).click()
        expect(find("confirm")).to_be_visible()
        if key == "net":
            expect(find("explain-control")).to_contain_text("NetworkManager")
        find("yes").click()
        expect(find(key)).to_contain_text(label)
        expect(find(key)).to_be_enabled()
    assert network["enabled"] and not server.app.team.remote_paused
    find("site").click()
    upload = find("file")
    upload.set_input_files({"name": "bad.txt", "mimeType": "text/plain", "buffer": b"<p>bad"})
    expect(find("file-state")).to_contain_text("Could not check")
    html = (
        b'<html><title>Never send me</title><img src="https://example.invalid/test">'
        b'<script>window.bad=true</script><a href="#absent">label</a><input></html>'
    )
    upload.set_input_files({"name": "demo.html", "mimeType": "text/html", "buffer": html})
    expect(find("issues")).to_contain_text("Broken in-page links")
    assert page.evaluate("typeof window.bad") == "undefined"
    find("explain").click()
    expect(find("answer")).to_contain_text("Local advice")
    assert "Never send" not in start.call_args.kwargs["prompt"]
    assert "example.invalid" not in start.call_args.kwargs["prompt"]
    layout()
    photo("site")
    find("device").click()
    # No local model must still show the emergency steps and readings.
    with patch.object(agents.qwen4, "assets", return_value=None):
        find("start").click()
        expect(find("ai-state")).to_contain_text("unavailable")
        expect(find("first")).to_be_visible()
        assert start.call_count == 5
    # Quick Find offers the two new destinations without starting an assessment.
    for term, target in (
        ("customize jarvis", "#customize-dialog"),
        ("Website checks", "#sec-file"),
    ):
        page.locator("#quick-find").click()
        search = page.locator("#quick-dialog input")
        search.fill(term)
        search.press("Enter")
        expect(page.locator(target)).to_be_visible()
        if target == "#customize-dialog":
            page.keyboard.press("Escape")
    assert start.call_count == 5

    # A new incident should show immediate guidance, cancel only the old AI run
    # and start the replacement once it has finished.
    def switch_scenario(*args, **kwargs):
        if start.call_count == 6:
            return dict(status="cancelled" if cancel.call_count > 1 else "running")
        return dict(status="done", answer="Current situation only")

    wait.side_effect = switch_scenario
    page.locator("#security-emergency").click()
    expect(find("ai-state")).to_contain_text("assessing")
    find("picks").locator('[data-scene="files"]').click()
    expect(find("steps")).to_contain_text("offline backups")
    expect(find("answer")).to_contain_text("Current situation only")
    assert start.call_count == 7 and cancel.call_count == 2
    assert "Files appear" in start.call_args.kwargs["prompt"]
    assert not errors, errors
    assert not outside, "Unexpected external request"
    page.close()


def main():
    # Keep the browser installation visible when the fixture isolates HOME.
    cache = Path.home() / ".cache/ms-playwright"
    if cache.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        network = dict(enabled=True, permitted=True)

        def switch(enabled):
            network["enabled"] = enabled
            return network.copy()

        values = dict(
            ssh_failed=None,
            ssh_accepted=1,
            tcp_current=36,
            login_sessions=3,
            cpu_pct=12,
            ram_pct=64,
        )
        with (
            patch.dict(os.environ, {"HOME": folder, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            patch.object(defense_signals, "collect", return_value=values),
            patch.object(defense_evidence, "collect", return_value=[]),
            patch.object(defense_link.Link, "sample", return_value={}),
            patch.object(
                defense_posture,
                "collect",
                return_value=dict(
                    apparmor_enabled=None,
                    ufw_active=None,
                    reboot_required=None,
                    apt_lists_age_days=None,
                    root_used_pct=None,
                    failed_units=None,
                ),
            ),
            patch.object(defense_network, "status", side_effect=network.copy),
            patch.object(defense_network, "set_enabled", side_effect=switch),
            sync_playwright() as pw,
            pw.chromium.launch() as browser,
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
            patch.object(agents.qwen4, "assets", return_value=True),
            patch.object(server.app.team, "start", return_value={"id": "demo"}) as start,
            patch.object(
                server.app.team,
                "wait",
                return_value=dict(status="done", answer="**Local advice** <img>"),
            ) as wait,
            patch.object(server.app.team, "interrupt", return_value={"ok": True}) as cancel,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width in (1360, 768, 390, 320):
                    exercise(browser, server, width, network, start, wait, cancel)
            finally:
                server.shutdown()
                thread.join(2)
    print(
        "Verified four widths, emergency triage, rapid presses, cancellation, controls and offline HTML."
    )


if __name__ == "__main__":
    main()
