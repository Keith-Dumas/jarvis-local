"""Exercise document checks with simulated workers and a disposable local workspace."""

import hashlib
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_compute_ui import snapshot
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer

TEXT = b'{"prompt":"synthetic source","response":"example"}\ninvalid\ninvalid\n\n'
DIGEST = hashlib.sha256(TEXT).hexdigest()


def dimensions(page, panel):
    for el in [panel, page.locator("#workspace-view")]:
        assert el.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")


def check_remote(page, server, width):
    errors, reads, sent, held = [], [], [], []
    compute = snapshot()
    peer = dict(id="desk", label="Studio <svg>", state="ready")
    devices = [
        dict(id="local", label="Laptop", state="ready"),
        peer,
        dict(id="expired", label="Old helper", state="expired"),
    ]
    data = dict(devices=devices, job=None, stopped=False, remote_paused=False)
    wait = lost = False

    def respond(route):
        request = route.request
        if not request.url.startswith(server.origin + "/"):
            errors.append("unexpected external request")
            return route.abort()
        if request.url == server.origin + "/api/compute":
            if request.method == "POST":
                action = request.post_data_json["action"]
                assert action in ("stop", "reset")
                data["stopped"] = compute["stopped"] = action == "stop"
                peer["state"] = "blocked" if data["stopped"] else "ready"
            return route.fulfill(json=compute)
        if request.url == server.origin + "/api/utilities":
            if request.method == "GET":
                reads.append(request.url)
                return route.fulfill(json=data)
            body = request.post_data_json
            sent.append(body)
            if body["action"] == "preview":
                target = next(d for d in devices if d["id"] == body["device"])
                result = dict(
                    id="ticket",
                    device=target["id"],
                    label=target["label"],
                    sha256=DIGEST,
                    kind="jsonl",
                    bytes=len(TEXT),
                )
                if wait:
                    held.append((route, result))
                    return
                return route.fulfill(json=result)
            if body["action"] == "run":
                assert body == dict(action="run", id="ticket", confirmed=True)
                data["job"] = dict(
                    id="ticket",
                    device="desk",
                    label=peer["label"],
                    kind="jsonl",
                    state="running",
                    seconds=0,
                    report=None,
                    error="",
                )
                if lost:
                    return route.fulfill(status=503, json=dict(error="Reply interrupted"))
            else:
                assert body == dict(action="cancel", id="ticket")
                data["job"]["state"] = "cancelled"
            return route.fulfill(json=data)
        if request.method != "GET":
            errors.append("unexpected write")
            return route.abort()
        route.continue_()

    page.set_default_timeout(6000)
    page.route("**/*", respond)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "compute")
    expect(page.locator("#cpu-trial")).to_be_visible()
    panel = page.locator("#utility-panel")
    toggle = panel.locator(":scope > summary")
    device = panel.locator("#utility-device")
    file = panel.locator("#utility-path")
    review = panel.locator("#utility-review")
    preview = panel.locator("#utility-preview")
    run = panel.locator("#utility-run")
    cancel = panel.locator("#utility-cancel")
    job = panel.locator("#utility-job")
    refresh = panel.locator("#utility-refresh")
    expect(panel).to_be_visible()
    assert not sent and not reads
    toggle.click()
    expect(device).to_be_enabled()
    expect(device).to_have_value("local")
    expect(device.locator('option[value="expired"]')).to_have_js_property("disabled", True)
    assert len(reads) == 1 and not sent
    expect(preview).to_be_disabled()
    file.fill("../outside.txt")
    preview.click()
    expect(panel.locator("#utility-error")).to_contain_text("relative")
    file.fill("skip.jpg")
    preview.click()
    assert not sent
    file.fill("review/synthetic.jsonl")
    file.press("Enter")
    expect(run).to_have_text("Run locally")
    expect(review).to_contain_text(DIGEST)
    assert sent == [dict(action="preview", path="review/synthetic.jsonl", device="local")]
    device.select_option("desk")
    expect(review).to_be_hidden()

    # A stale preview can't bind to a new file, even after retyping the same path.
    wait = True
    with page.expect_request("**/api/utilities"):
        preview.click()
    file.fill("updated.jsonl")
    file.fill("review/synthetic.jsonl")
    wait = False
    prior, body = held.pop()
    prior.fulfill(json=body)
    expect(preview).to_be_enabled()
    expect(review).to_be_hidden()
    preview.click()
    expect(review).to_be_visible()
    expect(review).to_contain_text("Studio <svg> · desk")
    expect(review.locator("svg")).to_have_count(0)
    expect(review).to_contain_text("entire file over SSH")
    expect(run).to_have_text("Send to Studio <svg>")
    expect(review).to_contain_text(f"{len(TEXT)} bytes")
    dimensions(page, panel)
    output = os.getenv("JARVIS_FIXTURE_SCREENSHOTS")
    if output:
        panel.screenshot(path=str(Path(output) / f"review-{width}.png"))
    toggle.click()
    toggle.click()
    expect(review).to_be_hidden()
    expect(preview).to_be_enabled()
    preview.click()
    panel.locator("#utility-discard").click()
    expect(file).to_be_focused()
    assert all(body["action"] == "preview" for body in sent)
    preview.click()
    run.click()
    expect(cancel).to_be_enabled()
    expect(preview).to_be_disabled()
    expect(device).to_be_disabled()
    cancel.click()
    expect(job).to_contain_text("Cancelled")
    expect(preview).to_be_enabled()

    # Failed acknowledgement can still mean the server accepted the job.
    lost = True
    preview.click()
    run.click()
    expect(cancel).to_be_enabled()
    assert [body["action"] for body in sent[-2:]] == ["preview", "run"]
    count = len(sent)
    data["job"].update(state="failed", error="No verified report.")
    expect(job).to_contain_text("No verified report.")
    expect(cancel).to_be_hidden()
    assert len(sent) == count

    # Stop Compute removes remote availability without turning off local checks.
    preview.click()
    expect(run).to_be_visible()
    page.locator("#compute-stop").click()
    expect(review).to_be_hidden()
    expect(device.locator('option[value="desk"]')).to_have_js_property("disabled", True)
    expect(device).to_have_value("local")
    expect(panel.locator("#utility-access")).to_contain_text("Laptop checks still work")
    preview.click()
    expect(run).to_have_text("Run locally")
    page.locator("#compute-reset").click()
    expect(review).to_be_hidden()
    expect(device.locator('option[value="desk"]')).to_have_js_property("disabled", False)
    peer.update(state="blocked")
    data["remote_paused"] = True
    refresh.click()
    expect(panel.locator("#utility-access")).to_contain_text("Security")
    dimensions(page, panel)
    assert len(sent) == count + 2
    assert not errors, errors


def check_local(page, server):
    """Real local endpoint, synthetic file. No registrations or off-host calls."""
    errors = []

    def gate(route):
        if not route.request.url.startswith(server.origin + "/"):
            errors.append("unexpected external request")
            return route.abort()
        if route.request.url == server.origin + "/api/compute":
            return route.fulfill(json=snapshot())
        return route.continue_()

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", gate)
    page.goto(server.origin + "/#token=" + server.app.token)
    open_workspace(page, "compute")
    panel = page.locator("#utility-panel")
    panel.locator(":scope > summary").click()
    expect(panel.locator("#utility-device option")).to_have_count(1)
    path = server.app.agent.settings.workspace / "fixture.jsonl"
    path.write_bytes(TEXT)
    panel.locator("#utility-path").fill(path.name)
    panel.locator("#utility-preview").click()
    expect(panel.locator("#utility-review")).to_contain_text(DIGEST)
    path.write_bytes(TEXT + b"changed\n")
    panel.locator("#utility-run").click()
    expect(panel.locator("#utility-error")).to_contain_text("changed")
    expect(panel.locator("#utility-review")).to_be_hidden()
    path.write_bytes(TEXT)
    panel.locator("#utility-preview").click()
    panel.locator("#utility-run").click()
    report = panel.locator("#utility-report")
    expect(report).to_contain_text("Possible examples")
    expect(report).not_to_contain_text("synthetic source")
    for label, value in [
        ("Repeated lines", "1"),
        ("Possible examples", "1"),
        ("Invalid JSON lines", "2"),
    ]:
        expect(report.locator("dl>div").filter(has_text=label).locator("dd")).to_have_text(value)
    report.locator("summary").click()
    expect(report).to_contain_text(DIGEST)
    assert path.read_bytes() == TEXT
    for width in (1366, 390, 320):
        page.set_viewport_size({"width": width, "height": 860})
        dimensions(page, panel)
        if output := os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
            panel.screenshot(path=str(Path(output) / f"report-{width}.png"))
    page.set_viewport_size({"width": 1366, "height": 900})
    open_workspace(page, "activity")
    page.locator("#activity-tab-audit").click()
    entries = page.locator("#audit h3")
    expect(entries.filter(has_text="document_check · started")).to_have_count(1)
    expect(entries.filter(has_text="document_check · completed")).to_have_count(1)
    expect(entries.filter(has_text="document_check · blocked")).to_have_count(0)
    expect(page.locator("#audit")).not_to_contain_text("fixture.jsonl")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with (
            sync_playwright() as playwright,
            playwright.chromium.launch() as browser,
            patch.dict(os.environ, {"HOME": directory, "JARVIS_QWEN4_HOME": str(root / "qwen")}),
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width in (1366, 390, 320):
                    with browser.new_context(
                        viewport={"width": width, "height": 850}, locale="en-US"
                    ) as context:
                        check_remote(context.new_page(), server, width)
                with browser.new_context(locale="en-US") as context:
                    check_local(context.new_page(), server)
                assert not server.app.agent.ollama.received
            finally:
                server.shutdown()
                thread.join(2)
    print(
        "Verified model-free document previews, approval, local checks, stop and cancellation, interrupted replies and mobile layouts."
    )


if __name__ == "__main__":
    main()
