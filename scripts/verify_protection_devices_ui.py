"""Check Devices in a temporary app, with synthetic PCs, router data and model."""

import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import call, patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis import (
    agents,
    defense_evidence,
    defense_link,
    defense_network,
    defense_peers,
    defense_posture,
    defense_signals,
)
from jarvis.web import LocalServer


def exercise_group(page, server, roster, check, find):
    """No real agents. Block a synthetic request to exercise each queue boundary."""
    pc = roster[0]
    roster[1:1] = [
        dict(pc, id="relay", label="Relay", revision="c" * 64),
        dict(pc, id="desk", label="Office " + "x" * 40, revision="d" * 64),
    ]
    roster.extend(
        dict(pc, id=state, label=state, state=state)
        for state in ("paused", "busy", "expired", "remote_paused")
    )
    check.reset_mock(side_effect=True)
    picks = page.locator("#sec-peers .sec-peer-pick")
    run = find("check-selected")
    select_all = find("select-all")
    results = find("results")
    rows = page.locator("#sec-peers .sec-pc")

    def refresh():
        find("refresh").click()
        expect(find("refresh")).to_be_enabled()

    def sent(*indices):
        assert check.call_args_list == [
            call(server.app.team, roster[i]["id"], roster[i]["revision"]) for i in indices
        ], check.call_args_list

    refresh()
    expect(picks).to_have_count(3)
    expect(run).to_be_disabled()
    select_all.click()
    expect(run).to_have_text("Check selected (3)")
    expect(select_all).to_have_text("Clear selection")
    select_all.click()
    expect(run).to_be_disabled()
    picks.nth(0).check()
    picks.nth(2).check()
    expect(run).to_have_text("Check selected (2)")
    check.assert_not_called()
    run.click()
    expect(results).to_contain_text("2 checked")
    sent(0, 2)
    expect(run).to_be_disabled()
    expect(rows.nth(2)).to_contain_text("64%")
    expect(rows.nth(1).locator("time")).to_have_count(0)

    # A changed registration or pause invalidates choices and old readings.
    check.reset_mock()
    picks.first.check()
    pc["revision"] = "e" * 64
    roster[2]["state"] = "paused"
    refresh()
    expect(run).to_be_disabled()
    expect(picks).to_have_count(2)
    expect(page.locator("#sec-peers time")).to_have_count(0)
    roster[2]["state"] = "enabled"
    refresh()
    check.assert_not_called()

    for action in ("partial", "stop", "leave", "hide"):
        gate = threading.Event()
        blocked = threading.Event()
        check.reset_mock()

        def fake(team, name, revision):
            if name == ("relay" if action == "partial" else pc["id"]):
                blocked.set()
                if not gate.wait(12):
                    raise AssertionError("Fixture request stayed blocked")
                if action == "partial":
                    raise ValueError("Helper unavailable")
            return check.return_value

        check.side_effect = fake
        select_all.click()
        try:
            if action == "stop":
                run.press("Enter")
                expect(find("stop")).to_be_focused()
            else:
                run.click()
            current = 2 if action == "partial" else 1
            expect(results).to_contain_text(f"Checking {current} of 3")
            assert blocked.wait(3)
            expect(find("progress")).to_have_js_property("value", current - 1)
            expect(find("refresh")).to_be_disabled()
            expect(picks.first).to_be_disabled()
            expect(find("file")).to_be_disabled()
            expect(find("ask")).to_be_disabled()
            expect(find("stop")).to_be_enabled()
            if action == "partial":
                for width in (320, 390, 768, 1360):
                    page.set_viewport_size({"width": width, "height": 850})
                    assert find("group").evaluate("e=>e.scrollWidth<=e.clientWidth+2"), width
                    expect(find("stop")).to_be_visible()
            elif action == "stop":
                find("stop").press("Enter")
                expect(results).to_contain_text("Finishing")
            elif action == "leave":
                page.locator("#sec-alerts").click()
                page.locator("#sec-devices").click()
            elif action == "hide":
                page.evaluate("""() => {
                    Object.defineProperty(document,'hidden',{configurable:true,value:true});
                    document.dispatchEvent(new Event('visibilitychange'));
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
            sent(*range(current))
        finally:
            gate.set()
        expect(find("refresh")).to_be_enabled()
        expect(find("stop")).to_be_hidden()
        expect(run).to_be_disabled()
        if action == "partial":
            sent(0, 1, 2)
            expect(results).to_contain_text("2 checked · 1 unavailable")
            expect(rows.nth(1)).to_contain_text("Helper unavailable")
            expect(rows.nth(2)).to_contain_text("64%")
        else:
            sent(0)
            if action != "leave":
                expect(results).to_contain_text("1 checked · 2 skipped")
    check.reset_mock()
    check.side_effect = ValueError("Helper unavailable")
    select_all.click()
    run.click()
    expect(results).to_contain_text("0 checked · 3 unavailable")
    sent(0, 1, 2)
    expect(page.locator("#sec-peers time")).to_have_count(0)
    expect(page.locator("#sec-peers img")).to_have_count(0)
    check.reset_mock(side_effect=True)


def exercise(page, server, roster, check, start):
    pc = roster[0]
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def only_fixture(route):
        if route.request.url.startswith(server.origin + "/"):
            route.continue_()
        else:
            errors.append("Unexpected external request")
            route.abort()

    def find(key):
        return page.locator("#sec-devices-" + key)

    def preview(csv):
        expect(find("file")).to_be_enabled()
        find("file").set_input_files({"name": "clients.csv", "mimeType": "text/csv", "buffer": csv})

    page.route("**/*", only_fixture)
    page.set_default_timeout(6000)
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "security")
    page.locator("#sec-devices").click()
    peers = page.locator("#sec-peers")
    checks = peers.locator(".sec-peer-check")
    expect(checks.first).to_be_enabled()
    expect(checks.last).to_be_disabled()
    expect(find("group")).to_be_hidden()
    find("refresh").click()
    expect(find("refresh")).to_be_enabled()
    check.assert_not_called()
    start.assert_not_called()
    checks.first.click()
    expect(peers).to_contain_text("Last checked")
    check.assert_called_once_with(server.app.team, pc["id"], pc["revision"])
    expect(peers).to_contain_text("64%")
    expect(peers.locator("img")).to_have_count(0)
    page.clock.set_fixed_time(datetime.now(timezone.utc) + timedelta(minutes=6))
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(peers).to_contain_text("Stale")
    pc["revision"] = "b" * 64
    find("refresh").click()
    expect(peers.locator("time")).to_have_count(0)
    check.side_effect = ValueError("Helper unavailable")
    checks.first.click()
    expect(peers).to_contain_text("Helper unavailable")
    assert check.call_count == 2
    page.clock.set_fixed_time(datetime.now(timezone.utc))
    exercise_group(page, server, roster, check, find)
    start.assert_not_called()

    a = b"MAC,Device Name\n02:00:00:00:FA:10,Reader<img>\n"
    b = b"MAC,Device Name\n02:00:00:00:FA:11,Tablet\n"
    preview(b"\xff")
    expect(find("status")).to_contain_text("UTF-8")
    preview(b"Name,Address\nReader,unknown\n")
    expect(find("status")).to_contain_text("MAC address column")
    peers.locator(".sec-peer-pick").first.check()
    expect(find("check-selected")).to_be_enabled()
    preview(a)
    expect(find("preview")).to_contain_text("1 added")
    expect(find("select-all")).to_be_disabled()
    expect(find("check-selected")).to_be_disabled()
    expect(checks.first).to_be_disabled()
    expect(find("list").locator("img")).to_have_count(0)
    find("cancel").click()
    expect(find("list")).to_be_empty()
    # Another tab replaces the ticket. Save must fail without committing either CSV.
    preview(a)
    expect(find("preview")).to_be_visible()
    server.app.protection.prepare(b.decode())
    find("save").click()
    expect(find("status")).to_contain_text("again before saving")
    expect(find("list")).to_be_empty()
    assert not server.app.protection.inventory()["devices"]
    preview(a)
    find("save").click()
    mark = find("list").locator(".sec-device-recognize").first
    mark.click()
    expect(mark).to_have_text("Unmark")
    preview(b)
    expect(find("preview")).to_contain_text("1 missing")
    expect(mark).to_have_count(0)
    for width in (1360, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 850})
        for selector in (
            "#sec-devices-pane",
            "#sec-devices-list",
            "#sec-devices-group",
            "#sec-peers",
            "body",
        ):
            assert page.locator(selector).evaluate("e=>e.scrollWidth<=e.clientWidth+2"), (
                width,
                selector,
            )
    find("save").click()
    expect(find("summary")).to_contain_text("1 unknown")
    preview(a)
    expect(find("preview")).to_contain_text("1 returned")
    expect(find("summary")).to_contain_text("1 known")
    find("save").click()
    expect(mark).to_have_text("Unmark")
    mark.click()
    expect(mark).to_have_text("Recognize")
    find("ask").click()
    expect(find("answer")).to_contain_text("Local guidance")
    start.assert_called_once()
    params = start.call_args.kwargs
    assert params["allow_tools"] is False and params["mode"] == "solo"
    assert all(word not in params["prompt"] for word in ("Reader", "FA:10", "Tablet", pc["label"]))
    check.assert_not_called()
    assert not errors, errors


def main():
    pc = dict(id="demo", label="Demo<img>", revision="a" * 64, state="enabled", expires_at=None)
    roster = [pc, dict(pc, id="second", label="Other", state="dedicated")]
    flags = dict(
        ufw_active=None,
        apparmor_enabled=True,
        reboot_required=False,
        apt_lists_age_days=1,
        root_used_pct=64,
        failed_units=0,
    )
    with (
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        tempfile.TemporaryDirectory() as folder,
        patch.dict(os.environ, {"HOME": folder, "JARVIS_QWEN4_HOME": str(Path(folder) / "qwen")}),
        patch.object(defense_posture, "collect", return_value=flags),
        patch.object(defense_link.Link, "sample", return_value={}),
        patch.object(defense_evidence, "collect", return_value=[]),
        patch.object(defense_signals, "collect", return_value={}),
        patch.object(defense_network, "status", return_value=dict(enabled=True, permitted=False)),
        patch.object(defense_peers, "snapshot", return_value=roster),
        patch.object(defense_peers, "check", return_value=flags) as check,
        LocalServer(("127.0.0.1", 0), fixture(Path(folder))) as server,
        patch.object(agents.qwen4, "assets", return_value=True),
        patch.object(server.app.team, "start", return_value={"id": "fixture"}) as start,
        patch.object(
            server.app.team, "wait", return_value=dict(status="done", answer="Local guidance")
        ),
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(browser.new_page(), server, roster, check, start)
        finally:
            server.shutdown()
            thread.join(2)
    print("Verified single and grouped checks, partial replies, stop, navigation and hidden tab.")
    print("Verified expiry, private CSV snapshots and guidance at four widths.")


if __name__ == "__main__":
    main()
