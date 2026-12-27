"""Exercise live hardware with synthetic devices and intercepted monitoring controls."""

import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import test_release
from browser_smoke import open_workspace
from playwright.sync_api import expect, sync_playwright


def exercise(page, server):
    errors, reads = [], []
    intel = dict(name="Intel HD Graphics 630", kind="integrated", idle_pct=97.4)
    gpu = dict(
        name="NVIDIA RTX 4050 Laptop GPU",
        kind="discrete",
        gpu_pct=0,
        gpu_c=45,
        watts=12,
        vram_total_mib=6144,
        vram_used_mib=3072,
    )
    drive = dict(
        name="nvme0n1",
        kind="NVMe",
        size_mib=475136,
        read_mib_s=12.5,
        write_mib_s=0,
        read_mib=10240,
        write_mib=512,
    )
    cpu = dict(
        cpu="Intel Core i5-12500H",
        threads=16,
        cpu_pct=12.3,
        cpu_c=50,
        ram_available_mib=16384,
        ram_total_mib=49152,
        uptime_s=7820,
    )
    host = dict(
        id="local",
        kind="host",
        label="This laptop",
        state="online",
        observed_at=time.time(),
        telemetry=dict(
            cpu,
            gpus=[gpu, dict(intel, name="Intel Iris Xe")],
            drives=[
                drive,
                dict(drive, name="nvme1n1", read_mib_s=0.5, write_mib_s=None),
            ],
        ),
    )
    worker = dict(
        id="worker",
        kind="pc",
        label="AI worker",
        state="disabled",
        observed_at=time.time(),
        telemetry=dict(
            cpu, gpus=[dict(gpu, name="Desktop GPU")], drives=[dict(drive, kind="SSD", name="sda")]
        ),
        switch_role=dict(
            mode="ai",
            ready=True,
            agent="assistant",
            model="Example model",
            revision="c" * 64,
            busy=False,
            expires=3988353600,
        ),
    )
    server_pc = dict(
        id="server",
        kind="pc",
        label="Server",
        state="online",
        profiles=["compression"],
        expires=int(time.time()) + 60,
        monitor_expires=int(time.time()) + 86400,
        observed_at=time.time(),
        telemetry=dict(cpu, gpus=[intel], drives=[dict(drive, kind="SSD", name="sda")]),
    )
    # An outdated job list must never permit work on the AI worker.
    stale_job = dict(id="worker", label="AI worker", profiles=["compression"])
    data = dict(
        devices=[host, worker, server_pc],
        rates=[],
        stopped=False,
        trial=dict(state="idle", eligible=[stale_job], history=[]),
    )

    actions = []

    def intercept(route):
        request = route.request
        if request.url == server.origin + "/api/compute" and request.method == "POST":
            body = request.post_data_json
            action = body.get("action")
            if (
                server_pc.get("monitor_only")
                and action in {"pause-monitor", "resume-monitor"}
                and body == {"action": action, "device": "server"}
            ):
                actions.append(action)
                server_pc["monitor_state"] = "disabled" if action == "pause-monitor" else "online"
                return route.fulfill(json=data)
            errors.append("Unexpected Compute write")
            return route.abort()
        if not request.url.startswith(server.origin + "/") or request.method != "GET":
            errors.append("Unexpected origin or write")
            return route.abort()
        path = request.url.removeprefix(server.origin)
        if path == "/api/compute":
            reads.append(path)
            return route.fulfill(json=data)
        if path == "/api/compute/role":
            return route.fulfill(json=dict(devices=[server_pc]))
        if path == "/api/agents/inventory":
            return route.fulfill(json=dict(pcs=[], issues=[]))
        return route.continue_()

    page.set_default_timeout(5000)
    page.route("**/*", intercept)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server.origin + "/#token=" + server.app.token)
    page.locator("#home-pcs").click()
    registration = page.locator('#pc-role-list [data-compute="server"]')
    expect(registration).to_contain_text("Monitoring continues until")
    hardware = page.get_by_role("button", name="Live hardware")
    expect(hardware).to_be_enabled()
    assert not reads
    hardware.click()
    panel = page.locator("#compute-hardware")
    summary = panel.locator("summary")
    expect(panel).to_contain_text("3 of 3 online")
    expect(summary).to_be_focused()
    host_card, ai_card, server_card = [
        panel.locator(f'[data-key="{key}"]') for key in ("host:local", "pc:worker", "pc:server")
    ]
    expect(host_card).to_contain_text("32 / 48 GiB")
    expect(host_card).to_contain_text("3 / 6 GiB")
    expect(host_card).to_contain_text("Intel Iris Xe")
    expect(host_card).to_contain_text("0%")
    table = host_card.get_by_role("table", name="Drive activity")
    expect(table).to_contain_text("12.5 MiB/s")
    expect(table).to_contain_text("512 KiB/s")
    expect(table).to_contain_text("10 GiB total")
    expect(table).to_contain_text("0 MiB/s")
    expect(table).to_contain_text("—")
    expect(server_card).to_contain_text("Integrated · Shared RAM")
    expect(server_card).to_contain_text("Deep idle")
    expect(server_card).to_contain_text("97.4%")
    expect(server_card).not_to_contain_text("GPU load")
    expect(server_card).not_to_contain_text("VRAM")
    expect(ai_card).to_contain_text("Desktop GPU")
    expect(ai_card).to_contain_text("SSD")
    expect(ai_card.get_by_role("button", name="Unload AI")).to_be_enabled()
    expect(ai_card.locator(".compute-permit button")).to_have_count(0)
    expect(page.locator("#trial-queue")).to_be_disabled()
    expect(page.locator("#trial-device option[value=worker]")).to_have_count(0)
    for element in (host_card, ai_card, server_card, table, page.locator("#workspace-view")):
        assert element.evaluate("e=>e.scrollWidth<=e.clientWidth+1"), page.viewport_size

    # A job grant can end while the same PC keeps sharing readings. A stale
    # job list and a reused card must never restore the former authorization.
    expect(server_card).to_contain_text("Job access ends")
    expect(server_card).to_contain_text("Monitoring continues until")
    expect(server_card).to_contain_text("Compression")
    server_pc.update(
        monitor_only=True,
        monitor_state="online",
        expires=int(time.time()) - 1,
        state="expired",
        profiles=[],
    )
    data["trial"]["eligible"].append(dict(stale_job, id="server", label="Server"))
    page.locator("#compute-refresh").click()
    expect(server_card).to_contain_text("Job access expired")
    expect(server_card).to_contain_text("Monitoring only")
    expect(server_card).to_contain_text("97.4%")
    expect(server_card).not_to_contain_text("Compression")
    expect(panel).to_contain_text("3 of 3 online")
    expect(server_card.get_by_role("button")).to_have_count(1)
    expect(page.locator("#trial-device option[value=server]")).to_have_count(0)
    expect(page.locator("#trial-queue")).to_be_disabled()
    server_card.get_by_role("button", name="Pause monitoring for Server").click()
    expect(server_card).to_contain_text("Hardware monitoring is paused")
    expect(server_card).not_to_contain_text("97.4%")
    expect(server_card.get_by_role("button", name="Resume monitoring for Server")).to_be_enabled()
    page.locator("#compute-roles").click()
    expect(registration).to_contain_text("Monitoring only")
    expect(registration.get_by_role("button")).to_have_count(1)
    registration.get_by_role("button", name="Resume monitoring").click()
    registration.get_by_role("button", name="Pause monitoring").click()
    expect(registration.get_by_role("button", name="Resume monitoring")).to_be_enabled()
    page.locator("#pc-roles").get_by_role("button", name="Done").click()
    server_card.get_by_role("button", name="Resume monitoring for Server").click()
    expect(server_card).to_contain_text("97.4%")
    assert actions == ["pause-monitor", "resume-monitor"] * 2
    for inactive in ("offline", "expired"):
        server_pc["monitor_state"] = inactive
        page.locator("#compute-refresh").click()
        expect(server_card.locator(".compute-state")).to_have_text(inactive.title())
        expect(server_card).not_to_contain_text("97.4%")
    expect(server_card.get_by_role("button")).to_have_count(0)
    server_pc["monitor_state"] = "online"
    server_pc["telemetry"]["gpus"] = [dict(intel, idle_pct=None, suspended=True)]
    page.locator("#compute-refresh").click()
    expect(server_card).to_contain_text("Asleep")
    expect(server_card).not_to_contain_text("Deep idle")
    expect(server_card).not_to_contain_text("GPU load")
    # Simulate a lost AI sensor, skipped drive support and stale host status.
    worker["telemetry"] = None
    host["observed_at"] = time.time() - 60
    del server_pc["telemetry"]["drives"]
    server_pc["telemetry"]["gpus"] = [dict(name="GPU <img>", gpu_pct=None)]
    page.locator("#compute-refresh").click()
    expect(panel).to_contain_text("1 of 3 online")
    expect(ai_card).to_contain_text("Hardware readings are unavailable")
    expect(ai_card).not_to_contain_text("Desktop GPU")
    expect(host_card).to_contain_text("Stale")
    expect(table).to_have_count(0)
    expect(server_card).to_contain_text("sensor update")
    expect(server_card).to_contain_text("GPU <img>")
    expect(server_card.locator("img")).to_have_count(0)
    summary.click()
    expect(server_card).to_be_hidden()
    page.keyboard.press("Control+k")
    field = page.locator("#quick-dialog").get_by_role("combobox")
    field.fill("SSD read")
    field.press("Enter")
    expect(server_card).to_be_visible()
    # Chat must stay in place. Even with a pending model reply the hardware
    # preview is purely observational, and closes back onto the same draft.
    host["observed_at"] = time.time()
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    draft.fill("A synthetic question")
    pending = []
    page.route("**/api/chat", lambda route: pending.append(route))
    with page.expect_request("**/api/chat"):
        page.locator("#send").click()
    expect(draft).to_be_disabled()
    page.locator("#quick-pcs").click()
    roles = page.locator("#pc-roles")
    toggle = roles.get_by_role("button", name="Live hardware")
    toggle.click()
    preview = roles.locator("#pc-live-hardware")
    expect(preview).to_contain_text("Intel Iris Xe")
    expect(preview).to_contain_text("Monitoring only")
    expect(preview.get_by_role("button")).to_have_count(0)
    expect(page.locator("#chat-view")).to_be_visible()
    assert roles.evaluate("e=>e.scrollWidth<=e.clientWidth+1"), page.viewport_size
    toggle.click()
    expect(preview).to_be_hidden()
    roles.get_by_role("button", name="Done").click()
    expect(draft).to_be_disabled()
    pending.pop().fulfill(status=400, json={"error": "Simulated reply failure"})
    expect(draft).to_have_value("A synthetic question")
    assert not errors and actions == ["pause-monitor", "resume-monitor"] * 2, (errors, actions)


def main():
    with (
        tempfile.TemporaryDirectory() as directory,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
        patch.dict(
            os.environ, {"HOME": directory, "JARVIS_QWEN4_HOME": str(Path(directory) / "qwen")}
        ),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("Unexpected worker I/O")),
    ):
        for width in (1366, 1024, 390, 320):
            fixture = test_release.WebTests()
            fixture.setUp()
            try:
                with browser.new_context(
                    viewport=dict(width=width, height=860), service_workers="block"
                ) as context:
                    exercise(context.new_page(), fixture.server)
                    assert not fixture.provider.received
            finally:
                fixture.tearDown()
                fixture.doCleanups()
    print("Verified hardware, monitor-only controls, stale updates and AI job isolation.")


if __name__ == "__main__":
    main()
