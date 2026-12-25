"""Exercise PC, Network and Alerts in Chromium against a disposable local fixture."""

import json
import os
import tempfile
import threading
import time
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

_HOST = dict(
    apparmor_enabled=True,
    ufw_active=None,
    reboot_required=True,
    apt_lists_age_days=9,
    failed_units=2,
    root_used_pct=91,
)
_LINK = dict(
    default_route=True,
    link_type="wifi",
    wifi_security="sae",
    link_changed=False,
    rx_bps=4096,
    tx_bps=2048,
    errors=0,
    drops=0,
    interval_s=15,
)
_SIGNALS = dict(
    ssh_failed=6,
    ssh_accepted=1,
    tcp_current=36,
    login_sessions=3,
    cpu_pct=12,
    ram_pct=64,
)
_TAG = "abc123fed456"


def events():
    now = int(time.time())
    return [
        *(
            dict(time=now - n, source=_TAG, outcome="failed", scope="private", method="password")
            for n in range(7, 2, -1)
        ),
        dict(time=now - 2, source=_TAG, outcome="accepted", scope="private", method="publickey"),
        dict(time=now - 1, source=None, outcome="failed"),
    ]


def monitor_transitions(page, summary):
    """Use synthetic status responses to exercise navigation and failed checks."""
    locate = page.locator
    watch = locate("#guard-watch")
    page.evaluate("window.jarvisProtection.refresh()")
    expect(locate("#guard-export")).to_be_enabled()
    locate("#guard-pin").evaluate("button=>button.click()")
    expect(locate("#guard-comparing")).to_contain_text("Waiting for the next sample")
    # Even if the last good sample is still in memory, a failure from the
    # lightweight endpoint invalidates all ways to reuse it in this tab.
    status = {**summary, "fault": True}
    page.route("**/api/defense/alerts", lambda route: route.fulfill(json=status))
    page.evaluate("window.jarvisProtection.badge()")
    expect(locate("#guard-error")).to_contain_text("Sampling failed")
    expect(locate("#guard-comparing")).to_contain_text("Waiting for fresh readings")
    expect(locate("#guard-difference")).to_be_empty()
    expect(locate("#guard-origins")).to_be_empty()
    expect(locate("#guard-headline")).to_be_empty()
    for name in ("export", "pin", "alerts-ask"):
        expect(locate("#guard-" + name)).to_be_disabled()
    page.evaluate("window.jarvisProtection.refresh()")
    expect(locate("#guard-export")).to_be_enabled()
    expect(locate("#guard-error")).to_be_empty()

    # Start a toggle and navigate away in the same JS turn, before the POST
    # can return. No extra health sample is needed to learn the committed state.
    status.update(fault=False, watch=True, last=None)
    calls = []

    def intercept(route):
        endpoint = route.request.url.rsplit("/", 1)[-1]
        calls.append(endpoint)
        if endpoint == "watch":
            assert route.request.post_data_json == {"enabled": True}
        route.fulfill(json=status)

    page.route("**/api/defense/*", intercept)
    page.evaluate("""async()=>{
        const saved=document.getElementById('guard-watch').onclick();
        window.jarvisProtection.activate(false);
        await saved;
    }""")
    expect(watch).to_have_text("Stop monitoring")
    expect(locate("#guard-status")).to_contain_text("Monitoring on")
    assert calls == ["watch"], calls
    # Simulate a different browser tab disabling monitoring while away.
    status.update(watch=False)
    page.evaluate("window.jarvisProtection.activate('devices')")
    expect(watch).to_have_text("Start monitoring")
    expect(locate("#guard-status")).to_contain_text("On demand")
    assert calls == ["watch", "alerts"], calls


def exercise(page, width, server, start, changes, rows):
    errors, outside, actions = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(7000)

    def restrict(route):
        request = route.request
        if not request.url.startswith(server.origin + "/"):
            outside.append(1)
            route.abort()
            return
        if request.method == "POST" and "/api/defense/" in request.url:
            actions.append(request.url.rsplit("/", 1)[-1])
        route.continue_()

    page.route("**/*", restrict)
    locate = page.locator

    def layout(name):
        for selector in (
            "#security-view",
            "#sec-panel",
            ".app-chrome",
            "body",
            "#guard-summary",
            "#sec-panel > div[id$='-pane']:visible",
        ):
            assert locate(selector).first.evaluate("e=>e.scrollWidth<=e.clientWidth+2"), (
                width,
                selector,
                name,
            )
        expect(locate("#guard-error")).to_have_text("")
        if top := os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
            page.screenshot(path=Path(top) / f"protection-{width}-{name}.png")

    def ask(area):
        count = start.call_count
        locate(f"#guard-{area}-ask").click()
        answer = locate(f"#sec-{area}-answer #sec-answer")
        expect(answer).to_contain_text("Local guidance <img>")
        expect(answer.locator("img")).to_have_count(0)
        assert start.call_count == count + 1
        request = start.call_args.kwargs
        assert request["allow_tools"] is False and request["mode"] == "solo"
        assert _TAG not in request["prompt"]
        data = json.loads(request["prompt"].rsplit("\n", 1)[-1])
        if area == "network":
            assert data == dict(_LINK, operator_router_checks=1)
        else:
            assert data["host"] == _HOST
            assert data["ssh_last_15_min"] == dict(failed=6, accepted=1, followed=1)

    def visit(view):
        locate("#sec-" + view).click()
        expect(locate("#sec-" + view + "-pane")).to_be_visible()
        expect(locate("#sec-" + view)).to_have_attribute("aria-pressed", "true")

    def open_security():
        page.goto(server.origin + "/#token=" + server.app.token)
        expect(locate("#home-content")).to_contain_text("Photo library")
        open_workspace(page, "security")
        expect(locate("#sec-indicators")).to_contain_text("64%")
        expect(locate("#sec-posture")).to_contain_text("91%")
        expect(locate("#sec-posture")).to_contain_text("Unavailable")
        expect(locate("#sec-posture")).to_contain_text("9 days ago")
        expect(locate("#sec-posture .guard-risk")).to_have_count(4)

    watch = locate("#guard-watch")
    open_security()
    start.assert_not_called()
    expect(watch).to_have_text("Start monitoring")
    watch.click()
    expect(watch).to_have_text("Stop monitoring")
    expect(locate("#guard-status")).to_contain_text("6 unread")
    locate("#sec-posture").scroll_into_view_if_needed()
    layout("pc")
    ask("pc")

    visit("network")
    expect(locate("#guard-link")).to_contain_text("Wi-Fi")
    expect(locate("#guard-link")).to_contain_text("WPA3")
    expect(locate("#guard-link")).to_contain_text("4.0 KiB/s")
    expect(locate("#guard-link")).to_contain_text("2.0 KiB/s")
    expect(locate("#guard-interval")).to_contain_text("15")
    checklist = locate("#guard-steps input[type=checkbox]")
    expect(checklist).to_have_count(5)
    expect(checklist.first).not_to_be_checked()
    with page.expect_response("**/api/defense/checklist"):
        checklist.first.check()
    expect(checklist.first).to_be_checked()
    layout("network")
    ask("network")

    visit("alerts")
    expect(locate("#guard-counts")).to_have_text("6 failed · 1 accepted")
    expect(locate("#guard-origins article")).to_have_count(2)
    expect(locate("#guard-origins")).to_contain_text(_TAG)
    expect(locate("#guard-origins")).to_contain_text("Failure before sign-in")
    history = locate("#guard-history li")
    expect(history).to_have_count(6)
    expect(history.first).to_contain_text("New ·")
    expect(locate("#guard-seen")).to_be_enabled()
    locate("#guard-log summary").click()
    timeline = locate("#guard-timeline li")
    expect(timeline).to_have_count(len(rows))
    expect(timeline.first).to_contain_text("Ungrouped · failed")
    expect(timeline.nth(1)).to_contain_text(_TAG + " · accepted")
    expect(locate("#guard-origins")).to_contain_text("Private address")
    expect(timeline.nth(1)).to_contain_text("Public key")
    expect(timeline.last).to_contain_text("Password")
    expect(timeline.last).to_contain_text(_TAG + " · failed")
    layout("alerts")
    with page.expect_download() as downloaded:
        locate("#guard-export").click()
    download = downloaded.value
    assert download.suggested_filename.endswith(".json")
    raw = download.path().read_text()
    assert server.app.token not in raw and server.app.protection.store.data["secret"] not in raw
    report = json.loads(raw)
    assert report["format"] == "jarvis-incident-1"
    assert "checklist" not in report and "devices" not in report
    assert len(report["events"]) == 6
    assert {"ssh_burst", "ssh_follow", "disk"} <= set(report["active"])
    assert report["ssh"]["rows"] == rows
    group, unknown = report["ssh"]["groups"]
    assert group["source"] == _TAG and group["followed"] and group["failed"] == 5
    assert group["accepted"] == 1 and unknown["source"] is None and not unknown["followed"]
    assert report["host"] == _HOST and report["link"] == _LINK
    # Compare in-tab only. A saved file is never sent to a model or an upload endpoint.
    locate("#guard-compare summary").click()
    locate("#guard-pin").click()
    expect(locate("#guard-comparing")).to_contain_text("Waiting for the next sample")
    before_actions = list(actions)
    previous = {
        **report,
        "time": report["time"] - 600,
        "host": {**_HOST, "root_used_pct": 45},
        "ssh": {**report["ssh"], "accepted": 0},
        "note": "UNKNOWN_FILE_STRING<img>",
    }

    def compare(data):
        locate("#guard-saved").set_input_files(
            {
                "name": "evidence.json",
                "mimeType": "application/json",
                "buffer": json.dumps(data).encode(),
            }
        )

    compare(previous)
    difference = locate("#guard-difference")
    expect(difference).to_contain_text("2 changed")
    expect(difference).to_contain_text("45% → 91%")
    expect(difference).to_contain_text("0 → 1")
    expect(difference).not_to_contain_text("UNKNOWN_FILE_STRING")
    expect(difference.locator("img")).to_have_count(0)
    layout("compare")
    compare(
        {
            **report,
            "time": report["time"] - 600,
            "active": [],
            "events": [],
            "link": {**_LINK, "errors": 500},
        }
    )
    expect(difference).to_contain_text("11 selected indicators · 0 changed")
    expect(locate("#guard-compare")).to_contain_text("Check active alerts")
    compare({**previous, "link": {**_LINK, "link_type": "arbitrary <img>"}})
    expect(locate("#guard-comparing")).to_contain_text("valid JARVIS")
    expect(difference).to_be_empty()
    compare({**previous, "time": report["time"] + 900})
    expect(locate("#guard-comparing")).to_contain_text("newer")
    expect(difference).to_be_empty()
    locate("#guard-clear").click()
    expect(locate("#guard-comparing")).to_contain_text("cleared")
    assert actions == before_actions
    ask("alerts")
    assert "UNKNOWN_FILE_STRING" not in start.call_args.kwargs["prompt"]
    locate("#guard-seen").click()
    expect(locate("#guard-seen")).to_be_disabled()
    expect(locate("#guard-status")).not_to_contain_text("unread")
    expect(locate("#guard-history")).not_to_contain_text("New ·")
    locate("#guard-contain").click()
    expect(locate("#sec-device-pane")).to_be_visible()
    expect(locate("#sec-net")).to_be_enabled()
    expect(locate("#sec-remote")).to_be_enabled()
    expect(locate("#sec-net")).to_be_in_viewport()
    expect(locate("#sec-remote")).to_be_in_viewport()
    expect(locate("#sec-confirm")).not_to_be_visible()
    layout("contain")
    watch.click()
    expect(watch).to_have_text("Start monitoring")

    # A fresh browser page should show saved checks and read history with monitoring off.
    page.reload()
    expect(locate("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "security")
    expect(watch).to_have_text("Start monitoring")
    visit("network")
    expect(checklist.first).to_be_checked()
    with page.expect_response("**/api/defense/checklist"):
        checklist.first.uncheck()
    expect(checklist.first).not_to_be_checked()
    locate("#guard-status").click()
    expect(locate("#sec-alerts-pane")).to_be_visible()
    expect(locate("#guard-seen")).to_be_disabled()
    expect(history).to_have_count(6)
    expect(locate("#guard-history")).not_to_contain_text("New ·")
    monitor_transitions(page, server.app.protection.summary())
    assert actions.count("watch") == 2 and actions.count("seen") == 1
    assert actions.count("checklist") == 2
    assert not set(actions) & {"prepare", "confirm", "peer"}
    changes.assert_not_called()
    assert not server.app.team.remote_paused and not server.app.protection.store.data["watch"]
    assert start.call_count == 3
    assert not errors, errors
    assert not outside, "Unexpected external request"


def verify(browser, width):
    rows = events()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with (
            patch.dict(os.environ, {"HOME": folder, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            patch.object(defense_signals, "collect", return_value=_SIGNALS),
            patch.object(
                defense_network, "status", return_value=dict(enabled=True, permitted=True)
            ),
            patch.object(defense_network, "set_enabled", return_value={}) as changes,
            patch.object(defense_posture, "collect", return_value=_HOST),
            patch.object(defense_link.Link, "sample", return_value=_LINK),
            patch.object(defense_evidence, "collect", return_value=rows),
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
            patch.object(agents.qwen4, "assets", return_value=True),
            patch.object(server.app.team, "start", return_value={"id": "demo"}) as start,
            patch.object(
                server.app.team,
                "wait",
                return_value=dict(status="done", answer="**Local guidance** <img>"),
            ),
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with browser.new_context(
                    viewport={"width": width, "height": 900}, service_workers="block"
                ) as context:
                    exercise(context.new_page(), width, server, start, changes, rows)
            finally:
                server.shutdown()
                thread.join(2)


def main():
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for width in (1360, 390, 320):
            verify(browser, width)
    print(
        "Verified PC, Network and Alerts at three widths with synthetic data and advisory-only AI."
    )


if __name__ == "__main__":
    main()
