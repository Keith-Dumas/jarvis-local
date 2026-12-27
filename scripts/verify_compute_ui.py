"""Check the independent Compute workspace with fictional sensors and jobs."""

import os
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_quick_find_ui import fixture

from jarvis.web import LocalServer


def snapshot():
    return {
        "devices": [
            {
                "kind": "host",
                "label": "This laptop",
                "state": "online",
                "observed_at": time.time(),
                "telemetry": {
                    "cpu": "Example processor 12",
                    "threads": 16,
                    "cpu_pct": 3,
                    "cpu_c": 42,
                    "ram_total_mib": 49152,
                    "ram_available_mib": 32768,
                    "gpus": [
                        {
                            "name": "Laptop GPU",
                            "gpu_pct": 0,
                            "vram_total_mib": 6144,
                            "vram_used_mib": 64,
                            "gpu_c": 37,
                            "watts": 10,
                        }
                    ],
                    "uptime_s": 9128,
                },
            },
            {
                "kind": "pc",
                "id": "worker",
                "label": "Studio PC",
                "profiles": ["randomx", "compression", "gpu-copy"],
                "expires": int(time.time()) + 86400,
                "state": "online",
                "observed_at": time.time(),
                "telemetry": {
                    "cpu": "Example desktop processor",
                    "threads": 12,
                    "cpu_pct": 23.5,
                    "cpu_c": 49,
                    "ram_total_mib": 24576,
                    "ram_available_mib": 16896,
                    "gpus": [
                        {
                            "name": "Desktop GPU",
                            "gpu_pct": 0,
                            "gpu_c": 39,
                            "vram_used_mib": 5276,
                            "vram_total_mib": 6144,
                            "watts": None,
                        }
                    ],
                    "uptime_s": 561,
                },
            },
        ],
        "trial": {
            "eligible": [
                {
                    "id": "worker",
                    "label": "Studio PC",
                    "profiles": ["randomx", "compression", "gpu-copy"],
                }
            ],
            "state": "idle",
            "history": [],
            "device": None,
            "threads": None,
            "profile": None,
        },
        "stopped": False,
        "benchmark": {
            "device": "worker",
            "algorithm": "RandomX (rx/0)",
            "threads": 2,
            "hashes_per_second": 250.5,
            "at": 1726600000,
            "elapsed_s": 60,
            "peak_cpu_c": 52,
        },
    }


def exercise(page, server):
    errors, actions, reads, held = [], [], [], []
    data = snapshot()
    job = data["trial"]
    permit = job["eligible"][0]
    second = dict(id="second", label="Desk <svg>", profiles=["randomx"])
    expected_profile = "compression"
    slow = fail = False
    miss_queue_reply = False

    def respond(route):
        request = route.request
        if not request.url.startswith(server.origin + "/"):
            errors.append("Unexpected external request")
            return route.abort()
        if request.url == server.origin + "/api/compute":
            if request.method == "GET":
                reads.append(request.url)
                if len(data["devices"]) > 1 and data["devices"][1]["state"] == "unavailable":
                    data["devices"][1]["state"] = "online"
                    job["eligible"] = [permit]
                if slow:
                    return held.append(route)
                if fail:
                    return route.fulfill(status=503, json={"error": "Unavailable"})
            else:
                action = request.post_data_json["action"]
                assert request.method == "POST"
                actions.append(action)
                if action == "queue":
                    body = request.post_data_json
                    assert body == dict(
                        action=action,
                        device="worker",
                        threads=1 if expected_profile == "gpu-copy" else 4,
                        profile=expected_profile,
                    )
                    data["trial"].update(
                        state="queued",
                        device="worker",
                        threads=body["threads"],
                        seconds_left=10,
                        profile=expected_profile,
                        detail="Waiting for idle",
                    )
                    if miss_queue_reply:
                        return route.fulfill(status=503, json={"error": "Missed response"})
                    return route.fulfill(json=data)
                if action in {"pause", "resume"}:
                    assert request.post_data_json == dict(action=action, device="worker")
                    paused = action == "pause"
                    data["devices"][1]["state"] = "disabled" if paused else "unavailable"
                    job["eligible"] = []
                    return route.fulfill(json=data)
                assert request.post_data_json == {"action": action}
                if action == "cancel-trial":
                    data["trial"].update(
                        state="stopping", detail="Waiting for the test to stop", seconds_left=None
                    )
                elif action in {"stop", "reset"}:
                    data["stopped"] = action == "stop"
                    if data["stopped"] and job["state"] in ("queued", "running"):
                        job.update(state="stopped", seconds_left=None, detail="Stopped by request")
                else:
                    errors.append("Unexpected action")
            return route.fulfill(json=data)
        if request.method == "GET":
            return route.continue_()
        errors.append("Unexpected write")
        return route.abort()

    page.set_default_timeout(5000)
    page.route("**/*", respond)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    assert not actions and not reads
    open_workspace(page, "compute")
    view = page.locator("#compute-view")
    cards = page.locator("#compute-devices")
    result = page.locator("#compute-result")
    stop = view.get_by_role("button", name="Stop Compute")
    reset = view.get_by_role("button", name="Allow Compute again")
    refresh = page.locator("#compute-refresh")
    expect(view).to_be_visible()
    expect(view).to_contain_text("Mining is off")
    expect(view).to_contain_text("2 of 2 online")
    trial = page.locator("#cpu-trial")
    expect(trial).to_be_visible()
    expect(view).not_to_contain_text("Manage PCs")
    expect(view).not_to_contain_text("Agents")
    expect(cards).to_contain_text("Key expires")
    expect(cards).to_contain_text("Observed")
    expect(cards).to_contain_text("Compression · GPU memory copy · RandomX")
    expect(cards.locator("button")).to_have_count(1)
    setup = page.locator("#compute-setup")
    setup.get_by_text("Add a worker PC", exact=True).click()
    expect(setup.get_by_role("button", name="Add PC", exact=True)).to_be_visible()
    expect(setup).to_contain_text("Test a PC")
    setup.get_by_text("Advanced setup for other jobs", exact=True).click()
    expect(setup).to_contain_text("scripts/compute_hub.py add NAME USER@IP --days 7")
    expect(setup).to_contain_text("separate key")
    setup.get_by_text("Add a worker PC", exact=True).click()
    expect(cards).to_contain_text("16 / 48 GiB")
    expect(cards).to_contain_text("0%")
    expect(cards).to_contain_text("5.2 / 6 GiB")
    expect(view).to_contain_text("250.5 H/s")
    estimate = page.locator("#compute-estimate")
    expect(estimate).to_contain_text("CA$0.26 gross")
    estimate.locator("summary").click()
    hours = page.locator("#compute-hours")
    hours.fill("0")
    expect(estimate).to_contain_text("no payout")
    hours.fill("25")
    expect(estimate).to_contain_text("Check the four")
    hours.fill("12")
    expect(estimate).to_contain_text("CA$0.13 gross")
    expect(estimate).to_contain_text("0.000254 XMR")
    assert not actions
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#workspace-view").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    state = page.locator("#trial-state")
    queue = trial.get_by_role("button", name="Queue test", include_hidden=True)
    cancel = trial.get_by_role("button", name="Stop test")
    worker = trial.get_by_label("Worker PC")
    profile = trial.get_by_label("Job")
    threads = trial.get_by_label("CPU threads")
    expect(worker).to_have_value("worker")
    expect(profile).to_have_value("compression")
    expect(trial).to_contain_text("15 seconds")
    expect(queue).to_be_enabled()
    expect(cancel).to_be_hidden()
    assert not actions

    # A late read cannot undo the global stop or reset the local calculator.
    slow = True
    refresh.click()
    expect(refresh).to_be_disabled()
    stop.click()
    expect(result).to_contain_text("Compute is stopped")
    slow = False
    assert len(held) == 1
    held.pop().fulfill(json=snapshot())
    expect(queue).to_be_disabled()
    expect(worker).to_be_disabled()
    expect(hours).to_have_value("12")
    reset.click()
    expect(queue).to_be_enabled()

    # A worker can only be paused or resumed from its own Compute card.
    data["devices"][1]["dedicated"] = True
    pause = cards.get_by_role("button", name="Pause Studio PC")
    pause.focus()
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(pause).to_be_focused()
    pause.click()
    expect(cards).to_contain_text("Paused")
    expect(cards).to_contain_text("Mining only")
    expect(queue).to_be_disabled()
    expect(state).to_have_text("Waiting for worker")
    expect(stop).to_be_enabled()
    cards.get_by_role("button", name="Resume Studio PC").click()
    expect(worker).to_be_enabled()
    assert actions == ["stop", "reset", "pause", "resume"]

    # Removing the current worker must never redirect the next click. A
    # RandomX-only worker requires deliberate profile selection too.
    job["eligible"] = [second, permit]
    refresh.click()
    expect(worker.locator("option")).to_have_count(3)
    expect(queue).to_be_disabled()
    expect(trial.locator("svg")).to_have_count(0)
    worker.select_option("second")
    expect(profile).to_have_value("")
    expect(profile.locator('option[value="compression"]')).to_have_count(0)
    expect(queue).to_be_disabled()
    profile.select_option("randomx")
    expect(trial).to_contain_text("74 seconds")
    expect(queue).to_be_enabled()
    worker.select_option("worker")
    expect(profile).to_have_value("compression")
    threads.select_option("4")
    expect(queue).to_be_enabled()
    assert actions == ["stop", "reset", "pause", "resume"]
    queue.click()
    expect(state).to_have_text("Queued")
    expect(trial).to_contain_text("10 s left")
    expect(threads).to_be_disabled()
    expect(worker).to_have_value("worker")
    expect(queue).to_be_hidden()
    expect(cancel).to_be_enabled()
    job.update(state="running", eligible=[], detail="Checking CPU speed", seconds_left=14)
    expect(state).to_have_text("Running", timeout=4000)
    expect(trial).to_contain_text("14 s until time limit")
    expect(worker).to_have_value("worker")
    expect(threads).to_have_value("4")
    expect(cancel).to_be_enabled()
    expect(stop).to_be_enabled()
    slow = True
    refresh.click()
    expect(refresh).to_be_disabled()
    cancel.click()
    expect(state).to_have_text("Stopping")
    expect(cancel).to_be_disabled()
    slow = False
    held.pop().fulfill(json=snapshot())
    job.update(state="stopped", eligible=[permit], detail="Stopped by request")
    refresh.click()
    expect(state).to_have_text("Stopped")
    expect(cancel).to_be_hidden()
    expect(queue).to_be_enabled()

    expected_profile = "randomx"
    profile.select_option("randomx")
    miss_queue_reply = True
    queue.click()
    expect(page.locator("#compute-warning")).to_be_visible()
    expect(cancel).to_be_enabled()
    expect(queue).to_be_hidden()
    job.update(state="interrupted", detail="Worker became busy")
    expect(state).to_have_text("Interrupted", timeout=4000)
    expect(trial).to_contain_text("Worker became busy")
    expect(trial.locator("#trial-remaining")).to_be_empty()
    assert actions == ["stop", "reset", "pause", "resume", "queue", "cancel-trial", "queue"]
    miss_queue_reply = False
    queue.click()
    expect(state).to_have_text("Queued")
    job.update(state="completed", detail="Results saved")
    job["history"] = [
        dict(data["benchmark"], at=1726600000 - i, threads=4, hashes_per_second=526 - i)
        for i in range(7)
    ]
    job["history"].insert(
        0,
        dict(
            algorithm="zlib",
            mib_per_second=127.5,
            device="worker",
            threads=2,
            at=1726600100,
            elapsed_s=15,
            peak_cpu_c=43,
        ),
    )
    job["history"].insert(
        0,
        dict(
            algorithm="GPU copy",
            mib_per_second=2048.5,
            device="worker",
            threads=1,
            at=1726600200,
            elapsed_s=8,
            peak_gpu_c=41,
        ),
    )
    refresh.click()
    expect(state).to_have_text("Completed")
    expect(queue).to_be_enabled()
    history = page.locator("#trial-history")
    expect(history).to_be_visible()
    expect(history.locator("tbody tr")).to_have_count(5)
    gpu_result = history.locator("tbody tr").first
    expect(gpu_result).to_contain_text("2,048.5 MiB/s")
    expect(gpu_result).to_contain_text("GPU memory copy")
    expect(gpu_result).to_contain_text("41 °C")
    expect(gpu_result).to_contain_text("—")
    expect(history).to_contain_text("526 H/s")
    expect(history).to_contain_text("127.5 MiB/s")
    expect(history).to_contain_text("RandomX")
    expect(history).to_contain_text("Compression")
    expect(history).not_to_contain_text("520 H/s")
    expect(history).to_contain_text("Studio PC")
    expect(hours).to_have_value("12")
    assert page.locator("#workspace-view").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    assert history.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    expected_profile = "gpu-copy"
    profile.select_option("gpu-copy")
    expect(threads).to_be_disabled()
    expect(trial).to_contain_text("8 seconds")
    expect(queue).to_be_enabled()
    queue.click()
    expect(state).to_have_text("Queued")
    expect(profile).to_have_value("gpu-copy")
    stop.click()
    expect(result).to_be_visible()
    expect(queue).to_be_disabled()
    expect(cancel).to_be_hidden()
    reset.click()
    expect(queue).to_be_enabled()
    profile.select_option("compression")
    expect(threads).to_have_value("4")
    job["eligible"] = [second]
    refresh.click()
    expect(queue).to_be_disabled()
    expect(worker).to_have_value("")
    del data["trial"]
    refresh.click()
    expect(trial).to_be_hidden()
    expect(history).to_be_hidden()
    assert actions[-3:] == ["queue", "stop", "reset"] and len(actions) == 11

    data["devices"][1].update(label="<img src=x>", observed_at=time.time() - 120)
    data["devices"][0].update(telemetry={"gpus": [None, {}]})
    data["benchmark"] = None
    refresh.click()
    expect(cards).to_contain_text("Stale")
    expect(cards).to_contain_text("<img src=x>")
    expect(cards.locator("img")).to_have_count(0)
    expect(cards).not_to_contain_text("5.2 / 6 GiB")
    expect(page.locator("#compute-benchmark")).to_be_hidden()
    expect(estimate).to_be_hidden()
    assert all(v not in view.inner_text() for v in ("NaN", "undefined", "null"))
    fail = True
    refresh.click()
    expect(page.locator("#compute-warning")).to_be_visible()
    expect(stop).to_be_enabled()
    expect(cards).to_be_empty()
    fail = False
    data["devices"][1].update(state="expired", telemetry=None)
    page.get_by_role("button", name="Switch to light theme").click()
    refresh.click()
    expect(cards).to_contain_text("Expired")
    expect(cards).to_contain_text("Mining only")
    expect(page.locator("#compute-warning")).to_be_hidden()
    assert page.locator("#workspace-view").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    expect(cards.locator("button")).to_have_count(0)
    data["devices"].pop()
    data["trial"] = dict(state="idle", history=[], eligible=[])
    refresh.click()
    expect(view).to_contain_text("No workers added")
    expect(trial).to_contain_text("Add a worker PC")
    expect(queue).to_be_disabled()
    expect(page.locator("#trial-controls")).to_be_hidden()
    open_workspace(page, "home")
    expect(view).to_be_hidden()
    previous = len(reads)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.keyboard.press("Control+k")
    field = page.locator("#quick-dialog input")
    field.fill("mining")
    assert len(reads) == previous
    field.press("Enter")
    expect(view).to_be_visible()
    expect(stop).to_be_enabled()
    assert not errors, errors


def exercise_parallel(page, server):
    """Check independent progress, bounded scheduling and cancellation without live jobs."""
    data = snapshot()
    trial = data["trial"]
    first = trial["eligible"][0]
    first.update(dedicated=True, max_threads=12, recommended_threads=12)
    data["devices"][1]["dedicated"] = True
    second = dict(id="desk", label="Desk <svg>", profiles=["compression", "gpu-copy"])
    trial["eligible"].append(second)
    data["devices"].append(dict(data["devices"][1], **second))
    data.update(jobs=[], events=[], log_error=True)
    actions, errors = [], []
    disconnected = False

    def respond(route):
        request = route.request
        if not request.url.startswith(server.origin + "/"):
            errors.append("External request")
            return route.abort()
        if request.url != server.origin + "/api/compute":
            if request.method == "GET":
                return route.continue_()
            errors.append("Unexpected write")
            return route.abort()
        if request.method == "GET":
            if disconnected:
                return route.fulfill(status=503, json={"error": "Disconnected"})
            return route.fulfill(json=data)
        body = request.post_data_json
        actions.append(body)
        action = body["action"]
        if action == "schedule":
            assert set(body) == {
                "action",
                "device",
                "threads",
                "profile",
                "start_at",
                "end_at",
                "runs",
                "cooldown",
            }
            assert all(
                type(body[k]) is int for k in ("threads", "start_at", "end_at", "runs", "cooldown")
            )
            assert (
                body["device"] == "worker"
                and body["profile"] == "randomx"
                and body["threads"] == 10
            )
            assert abs(body["start_at"] - time.time() - 300) < 5
            assert body["end_at"] - body["start_at"] == 420
            assert body["runs"] == 3 and body["cooldown"] == 30
            job = dict(
                device="worker",
                profile="randomx",
                threads=body["threads"],
                state="scheduled",
                seconds_left=300,
                start_at=body["start_at"],
                end_at=body["end_at"],
                planned_runs=3,
                run_number=1,
                detail="Waiting for start",
            )
            data["jobs"].append(job)
            trial.update(job, eligible=[second])
        elif action == "queue":
            assert body == dict(action="queue", device="desk", profile="gpu-copy", threads=1)
            job = dict(
                device="desk",
                profile="gpu-copy",
                threads=1,
                state="queued",
                seconds_left=10,
                detail="Checking sensors",
            )
            data["jobs"].append(job)
            trial.update(job, eligible=[])
        elif action == "cancel-trial":
            assert body == dict(action=action, device="worker")
            job = data["jobs"][0]
            job.update(state="stopped", seconds_left=None, detail="Test stopped")
            trial.update(job, eligible=[first])
        elif action == "stop":
            assert body == {"action": "stop"}
            data["stopped"] = True
            job = data["jobs"][1]
            job.update(state="stopped", seconds_left=None, detail="Test stopped")
            trial.update(job, eligible=[first, second])
        else:
            errors.append("Unexpected action")
            return route.abort()
        event = {k: job[k] for k in ("state", "device", "profile", "threads")}
        data["events"].insert(0, dict(event, at=int(time.time())))
        return route.fulfill(json=data)

    page.set_default_timeout(5000)
    page.route("**/*", respond)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#home-content")).to_contain_text("Photo library")
    open_workspace(page, "compute")
    view = page.locator("#compute-view")
    worker = view.locator("#trial-device")
    profile = view.locator("#trial-profile")
    expect(view.locator("#compute-log-warning")).to_be_visible()
    data["log_error"] = False
    expect(worker).to_have_value("")
    worker.select_option("worker")
    profile.select_option("randomx")
    picker = view.locator("#trial-threads")
    expect(picker).to_have_value("12")
    expect(view.locator("#trial-guide")).to_contain_text("12 CPU threads")
    expect(picker.locator("option")).to_have_count(6)
    picker.select_option("10")
    first.update(max_threads=10, recommended_threads=8)
    view.locator("#compute-refresh").click()
    expect(picker).to_have_value("10")
    expect(picker.locator("option")).to_have_count(5)
    expect(view.locator("#trial-guide")).to_contain_text("8 CPU threads")
    expect(view.locator("#compute-devices")).to_contain_text("Mining only")
    schedule = view.locator("#trial-schedule")
    schedule.locator("summary").click()
    submit = schedule.get_by_role("button", name="Schedule test")
    window = schedule.locator("#schedule-window")
    delay = schedule.locator("#schedule-delay")
    gap = schedule.locator("#schedule-cooldown")
    expect(gap).to_be_disabled()
    schedule.locator("#schedule-runs").select_option("3")
    delay.fill("1440")
    expect(submit).to_be_disabled()
    expect(schedule).to_contain_text("worker key expires")
    delay.fill("0")
    window.fill("4")
    # Three GPU tests and two 60-second cooldowns fit exactly in four minutes.
    profile.select_option("gpu-copy")
    expect(submit).to_be_enabled()
    profile.select_option("compression")
    expect(picker.locator("option")).to_have_count(3)
    expect(picker).to_have_value("2")
    expect(submit).to_be_disabled()
    expect(schedule).to_contain_text("at least 5 minutes")
    profile.select_option("randomx")
    expect(picker).to_have_value("10")
    window.fill("10")
    for field, invalid, valid in (
        (delay, ["-1", "1441", "1.2"], "5"),
        (window, ["0", "61", "1.5"], "10"),
        (gap, ["29", "901", "30.1"], "30"),
    ):
        for value in invalid:
            field.fill(value)
            expect(submit).to_be_disabled()
        field.fill(valid)
        expect(submit).to_be_enabled()
    # 3 RandomX runs need 3 * (10 + 90 + 5) + 2 * 30 = 375 seconds.
    window.fill("6")
    expect(submit).to_be_disabled()
    expect(schedule).to_contain_text("at least 7 minutes")
    window.fill("7")
    expect(submit).to_be_enabled()
    assert not actions
    submit.click()
    jobs = view.locator("#compute-jobs")
    expect(jobs).to_contain_text("Scheduled")
    expect(jobs).to_contain_text("10 threads")
    expect(jobs).to_contain_text("Run 1 of 3")
    expect(view.locator("#compute-log-warning")).to_be_hidden()
    expect(worker).to_have_value("")
    expect(view.locator("#trial-queue")).to_be_disabled()
    expect(worker.locator('option[value="worker"]')).to_have_count(0)
    worker.select_option("desk")
    expect(profile).to_have_value("compression")
    profile.select_option("gpu-copy")
    view.locator("#trial-queue").click()
    expect(jobs.get_by_role("listitem")).to_have_count(2)
    expect(view.locator("#trial-state")).to_have_text("2 active · 0 free")
    expect(view.locator("#trial-controls")).to_be_hidden()
    expect(jobs).to_contain_text("Desk <svg>")
    expect(jobs.locator("svg")).to_have_count(0)
    stop_first = jobs.get_by_role("button", name="Stop test on Studio PC")
    stop_second = jobs.get_by_role("button", name="Stop test on Desk")
    stop_first.focus()
    data["jobs"][0].update(state="cooldown", seconds_left=23, run_number=2)
    data["jobs"][1].update(state="running", seconds_left=8)
    expect(jobs).to_contain_text("Cooldown", timeout=4500)
    expect(jobs).to_contain_text("Run 2 of 3")
    expect(stop_first).to_be_focused()
    disconnected = True
    view.locator("#compute-refresh").click()
    expect(jobs).to_contain_text("Unconfirmed")
    expect(stop_first).to_be_enabled()
    expect(stop_second).to_be_enabled()
    expect(view.locator("#trial-queue")).to_be_disabled()
    disconnected = False
    stop_first.click()
    expect(stop_first).to_be_hidden()
    expect(stop_second).to_be_enabled()
    expect(jobs).to_contain_text("Running")
    expect(view.locator("#trial-state")).to_have_text("1 active · 1 free")
    expect(worker).to_have_value("")
    events = view.locator("#compute-events")
    events.locator("summary").click()
    expect(events.locator("li")).to_have_count(3)
    expect(events.locator("li").first).to_contain_text("Stopped")
    expect(events.locator("svg")).to_have_count(0)
    assert view.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    view.locator("#compute-stop").click()
    expect(stop_second).to_be_hidden()
    expect(worker).to_be_disabled()
    expect(submit).to_be_disabled()
    assert [a["action"] for a in actions] == ["schedule", "queue", "cancel-trial", "stop"]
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
                for width, height in ((1366, 880), (390, 844), (320, 680)):
                    with browser.new_context(
                        viewport={"width": width, "height": height},
                        locale="en-US",
                        reduced_motion="reduce",
                    ) as context:
                        exercise(context.new_page(), server)
                        exercise_parallel(context.new_page(), server)
                assert not server.app.agent.ollama.received
            finally:
                server.shutdown()
                thread.join(2)
    print(
        "Verified parallel Compute workers, schedules, stop controls, and mock CPU and GPU jobs on desktop and mobile."
    )


if __name__ == "__main__":
    main()
