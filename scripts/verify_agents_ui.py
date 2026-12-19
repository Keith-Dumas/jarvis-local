"""Check independent worker health and the private agents form with synthetic data."""

import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_operations_ui import Provider
from verify_projects_ui import open_workspace

from jarvis import agent_nodes
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.retrieval import Retriever
from jarvis.streaming import Cancelled
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp

RUNTIME = {
    "observed_at": "2026-01-01T12:00:00+00:00",
    "memory": {"state": "observed", "total_gib": 45.8, "available_gib": 30},
    "gpu": {"state": "observed", "devices": []},
    "runners": {"state": "observed", "items": []},
    "service": {"active_chat": False, "worker_running": False},
    "health": {},
    "limits": {"readiness_wait_seconds": 25},
}

LOCAL = dict(
    id="laptop", kind="local", label="JARVIS", enabled=True, online=True, busy=False, model="Qwen 4"
)
REMOTE = dict(
    id="helper",
    kind="ssh",
    label="Worker1 <svg>",
    enabled=True,
    online=True,
    busy=False,
    model="Code model",
    capabilities=["coding", "review"],
    expires_at="2027-01-01T00:00:00Z",
)
PHONE = dict(
    id="iphone",
    kind="phone",
    label="iPhone · HTTPS",
    enabled=False,
    online=False,
    busy=False,
    model="Phone model",
    expires_at="2027-01-01T00:00:00Z",
)
UNSAFE = '<img src="x" onerror=alert(1)>'


def check_agent_icons(panel):
    """Only the fixed, locally defined interface icons may render as vectors."""
    expect(panel.locator("img")).to_have_count(0)
    assert panel.locator("svg").evaluate_all(
        """icons => icons.every(icon => ['computers','agents','phone','up','pages','logo',
        'activity','clock','refresh'].some(key => [16,17,19,20].some(size =>
        uiIcon(key,size).isEqualNode(icon))))"""
    )


def exercise(page, app, server):
    errors, held, actions, reads = [], [], [], []
    laptop = LOCAL.copy()
    remote = REMOTE.copy()
    phone = PHONE.copy()
    data = dict(
        agents=[laptop],
        download=dict(bytes=2**30, total=4 * 2**30, active=True),
        installed=False,
        job=None,
    )
    job = dict(id="job1", status="running", stage="Checking", results=[], requests=[])
    reject = False
    offline = False

    def route_agents(route):
        request = route.request
        assert request.headers.get("authorization") == "Bearer " + app.token
        path = request.url.split("/api/agents")[-1]
        if request.method == "GET":
            reads.append(path)
            if len(reads) == 1:
                held.append(route)
                return
            if not path:
                if offline:
                    route.fulfill(status=503, json={"error": "Synthetic offline"})
                    return
                route.fulfill(json=data)
                return
            assert path == "/job?id=" + job["id"]
            route.fulfill(json=job)
            return
        assert request.method == "POST"
        body = request.post_data_json
        actions.append((path, body))
        if reject:
            route.fulfill(status=409, json={"error": "Synthetic rejection"})
            return
        if path == "/run":
            data["job"] = dict(job)
            route.fulfill(json={"id": job["id"]})
            return
        if path == "/configure":
            assert body["agent"] == phone["id"]
            phone.update(enabled=body["enabled"], online=body["enabled"])
        elif path == "/decision":
            assert body["id"] == job["id"]
            item = next(entry for entry in job["requests"] if entry["id"] == body["request_id"])
            item["status"] = "done" if body["approve"] else "denied"
            if body["approve"]:
                item["result"] = {"ok": True, "result": "Private workspace result " + UNSAFE}
        elif path == "/cancel":
            assert body["id"] == job["id"]
            job.update(status="cancelled", stage="")
            data["job"] = dict(job)
        else:
            raise AssertionError(path)
        route.fulfill(json={"ok": True})

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.clock.install()
    page.route("**/api/agents**", route_agents)
    page.route("**/api/runtime", lambda route: route.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    expect(page.locator("#shell")).to_be_visible()
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    draft.fill("Chat must stay private")
    assert not reads
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    task = panel.locator("#agent-prompt")
    mode = panel.locator("#agent-mode")
    run = panel.get_by_role("button", name="Run task")
    refresh = page.locator("#refresh-agents")
    expect(task).to_have_value("")
    expect(task).to_be_focused()
    expect(mode).to_have_value("solo")
    expect(run).to_be_disabled()
    refresh.click()
    expect(panel).to_contain_text("No remote agents registered")
    expect(panel).to_contain_text("25%")
    held[0].fulfill(json=dict(data, agents=[laptop, remote]))
    expect(panel).not_to_contain_text(remote["label"])
    task.fill("Separate synthetic task")
    expect(run).to_be_enabled()
    assert not actions
    run.click()
    stop = panel.get_by_role("button", name="Cancel task")
    expect(stop).to_be_visible()
    expect(panel).to_contain_text("Checking")
    assert actions == [
        (
            "/run",
            {
                "prompt": "Separate synthetic task",
                "agents": [],
                "mode": "solo",
                "allow_tools": False,
            },
        )
    ]
    stop.click()
    expect(panel).to_contain_text("Cancelled")
    assert actions[-1] == ("/cancel", {"id": "job1"})

    data.update(agents=[laptop, remote, phone], download=None, installed=True)
    refresh.click()
    expect(panel).to_contain_text(remote["label"])
    expect(panel).to_contain_text("Expires")
    expect(panel).to_contain_text("coding · review")
    expect(page.locator('#workspace-nav [data-view="agents"]')).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator("#agent-status")).to_have_text("2 of 3 ready")
    # A healthy peer can drop while the user writes. Do not send to its
    # replacement, silently switch to local, or discard the task.
    pick = panel.locator('.agent-picks [data-device="helper"]')
    pick.click()
    remote.update(online=False, reason="Lost link")
    page.clock.fast_forward(16500)
    expect(panel).to_contain_text("Lost link")
    expect(run).to_be_disabled()
    expect(task).to_have_value("Separate synthetic task")
    remote.update(online=True, reason="")
    page.clock.fast_forward(16500)
    expect(pick).to_be_visible()
    expect(run).to_be_disabled()
    pick.click()
    expect(run).to_be_enabled()
    remote.update(revision="key-rotated")
    refresh.click()
    expect(run).to_be_disabled()
    laptop.update(online=False)
    refresh.click()
    expect(panel).to_contain_text("Model needed")
    expect(panel.locator('.agent-picks [data-device="local"]')).to_be_disabled()
    pick.click()
    expect(run).to_be_enabled()
    laptop.update(online=True)
    refresh.click()
    expect(panel).not_to_contain_text("Model needed")
    panel.locator('.agent-picks [data-device="local"]').click()
    expect(panel).to_contain_text("benchmarking only")
    check_agent_icons(panel)
    mode.select_option("review")
    expect(run).to_be_disabled()
    worker = panel.get_by_role("checkbox", name="Include " + remote["label"])
    worker.check()
    expect(run).to_be_enabled()
    tools = panel.get_by_role("checkbox", name="Allow agents")
    tools.check()
    expect(panel).to_contain_text("laptop’s draft")
    assert len(actions) == 2
    task.fill("Review this code")
    remote.update(online=False, reason="Disconnected " + UNSAFE)
    refresh.click()
    expect(worker).to_have_count(0)
    expect(run).to_be_disabled()
    expect(panel).to_contain_text(remote["reason"])
    remote.update(online=True, reason=None)
    refresh.click()
    expect(worker).not_to_be_checked()
    worker.check()
    # A reconnect must never inherit approval to propose actions.
    expect(tools).not_to_be_checked()
    tools.check()
    reject = True
    run.click()
    expect(panel).to_contain_text("Synthetic rejection")
    expect(task).to_have_value("Review this code")
    reject = False
    job.update(id="job2", status="running", stage="Drafting")
    run.click()
    expect(panel).to_contain_text("Drafting")
    assert actions[-1] == (
        "/run",
        dict(prompt="Review this code", agents=["helper"], mode="review", allow_tools=True),
    )
    expect(tools).not_to_be_checked()
    payload = "A" * 2500 + UNSAFE + "\u202e END"
    job.update(
        requests=[
            dict(
                id="new",
                agent="helper",
                name="write_file",
                arguments={"path": "sample.txt", "content": payload},
                status="pending",
                expires_in=120,
            ),
            dict(
                id="read",
                agent="helper",
                name="read_file",
                arguments={"path": "existing.txt"},
                status="pending",
                expires_in=120,
            ),
        ]
    )
    page.clock.fast_forward(2200)
    expect(panel).to_contain_text("sample.txt")
    expect(panel.get_by_role("button", name="Approve once")).to_have_count(0)
    job.update(
        status="done",
        stage="",
        answer="Reviewed " + UNSAFE,
        results=[
            dict(
                agent="helper",
                answer="Alternative " + UNSAFE,
                elapsed_s=3.7,
                tokens_per_second=11.8,
            )
        ],
    )
    data["job"] = dict(job)
    page.clock.fast_forward(2200)
    expect(panel).to_contain_text("Reviewed " + UNSAFE)
    expect(panel).to_contain_text("11.8 tokens/s")
    expect(panel.locator("#agent-requests")).to_contain_text(r"\u202e END")
    check_agent_icons(panel)
    expect(run).to_be_disabled()
    first = panel.get_by_role("button", name="Approve once").first
    first.focus()
    page.clock.fast_forward(2200)
    expect(first).to_be_focused()
    for width in (1280, 900, 390, 320):
        page.set_viewport_size({"width": width, "height": 790})
        for box in (panel, page.locator("#workspace-view")):
            assert box.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), width
    first.click()
    expect(panel).to_contain_text("Private workspace result")
    assert actions[-1] == ("/decision", dict(id="job2", request_id="new", approve=True))
    panel.get_by_role("button", name="Deny").click()
    expect(panel).to_contain_text("denied")
    check_agent_icons(panel)
    assert actions[-1] == ("/decision", dict(id="job2", request_id="read", approve=False))
    expect(run).to_be_enabled()
    panel.get_by_role("button", name="Enable iPhone · HTTPS").click()
    mobile = panel.get_by_role("checkbox", name="Include iPhone · HTTPS")
    expect(mobile).not_to_be_checked()
    assert actions[-1] == ("/configure", dict(agent="iphone", enabled=True))
    mode.select_option("parallel")
    mobile.check()
    task.fill("Solve these independently")
    job.update(id="job3", status="running", stage="Comparing", requests=[], answer="", results=[])
    run.click()
    expect(panel).to_contain_text("Comparing")
    assert actions[-1] == (
        "/run",
        dict(
            prompt="Solve these independently",
            agents=["helper", "iphone"],
            mode="parallel",
            allow_tools=False,
        ),
    )
    open_workspace(page, "chat")
    expect(draft).to_have_value("Chat must stay private")
    expect(page.locator("#model option[value='jarvis-coder-next:latest']")).to_have_count(0)
    count = len(reads)
    page.clock.fast_forward(17000)
    assert len(reads) == count and not errors, errors
    job.update(
        status="done",
        answer="Final result",
        results=[
            dict(
                agent="local",
                answer="Local draft",
                first_text_s=0.235,
                generated_tokens=18,
                token_limit=1820,
            ),
            dict(
                agent="helper",
                answer="Different solution",
                generated_tokens=25,
                token_limit=780,
                request_bytes=50,
                response_bytes=70,
            ),
            dict(agent="synthesis", answer="Final result", generated_tokens=75, token_limit=3720),
        ],
    )
    data["job"] = dict(job)
    page.locator("#open-agents").click()
    expect(panel).to_contain_text("Final result")
    expect(panel).to_contain_text("The replies differ")
    expect(panel).to_contain_text("First text 0.23 s")
    for counts in ["18 / 1820", "25 / 780", "75 / 3720"]:
        expect(panel).to_contain_text(counts + " output tokens")
    expect(panel).to_contain_text("120 bytes of task data")
    expect(task).to_have_value("Solve these independently")
    expect(refresh).to_have_attribute("title", re.compile("never resends"))
    count = len(actions)
    offline = True
    refresh.click()
    expect(panel).to_contain_text("Synthetic offline")
    expect(run).to_be_disabled()
    offline = False
    data["job"] = None
    refresh.click()
    expect(panel).to_contain_text("No tasks were resent")
    expect(panel).not_to_contain_text("Final result")
    expect(run).to_be_enabled()
    expect(task).to_have_value("Solve these independently")
    assert len(actions) == count

    mode.select_option("review")
    task.fill("x" * 5001)
    expect(run).to_be_disabled()
    expect(task).to_have_attribute("aria-invalid", "true")
    expect(panel).to_contain_text("Shorten the task")
    expect(task).to_have_value("x" * 5001)
    mode.select_option("delegate")
    expect(mobile).not_to_be_checked()
    expect(worker).not_to_be_checked()
    mobile.check()
    expect(worker).to_be_disabled()
    expect(panel.locator("#agent-token-hint")).to_have_text("iPhone keeps its own token limit.")
    expect(run).to_be_enabled()
    expect(panel).to_contain_text("Only iPhone · HTTPS")
    task.fill("x" * 11001)
    expect(run).to_be_disabled()
    task.fill("Just the phone")
    job.update(id="job4", status="done", stage="Specialist complete", elapsed_s=1.9)
    run.click()
    expect(panel.locator("#agent-stage")).to_contain_text("Specialist complete")
    expect(panel.locator(".agent-elapsed")).to_have_text("1.9 s")
    assert actions[-1] == (
        "/run",
        dict(prompt="Just the phone", agents=["iphone"], mode="delegate", allow_tools=False),
    )
    phone.update(expires_at=None, enabled=False, online=False)
    refresh.click()
    expect(panel).to_contain_text("Setup needed")
    expect(panel.get_by_role("button", name="Enable iPhone · HTTPS")).to_have_count(0)
    expect(run).to_be_disabled()
    assert not errors, errors


def exercise_workflow(page, app, server):
    """Drive real local routes, permissions, tool execution and audit with synthetic peers."""
    registry = app.team.registry
    registry.root.mkdir(mode=0o700, exist_ok=True)
    original = dict(
        id="helper",
        label="Test worker",
        target="test@192.168.0.1",
        profile="nine",
        expires=int(time.time()) + 3600,
        enabled=False,
    )
    agent_nodes.save(registry.root, original)
    (registry.root / "helper.key").touch(mode=0o600)
    workspace = app.agent.settings.workspace
    content = "Synthetic text for local approval only.\n"
    started = threading.Event()
    offline = threading.Event()
    tasks, errors = [], []

    @contextmanager
    def coordinator(*_):
        yield lambda task, **budget: dict(answer="Local answer for " + task, tokens_per_second=5)

    def exchange(root, item, request, cancel, timeout):
        assert root == registry.root and item == dict(original, enabled=True)
        if offline.is_set():
            raise OSError("Simulated disconnect")
        if request["type"] == "health":
            return (
                dict(
                    version=1,
                    expires=item["expires"],
                    profile=item["profile"],
                    model=agent_nodes.PROFILES[item["profile"]],
                    capabilities=["coding"],
                ),
                1,
                1,
            )
        task = request["prompt"].split("\nTask:\n")[-1]
        tasks.append(task)
        if task == "Auto example":
            assert request["prompt"] == task
            return dict(answer="Synthetic solution", tokens_per_second=10), 1, 1
        if task == "Wait":
            started.set()
            assert cancel.wait(10), "Cancellation never reached the worker"
            raise Cancelled("Stopped")
        if task == "Disconnect":
            offline.set()
            raise OSError("Simulated disconnect")
        args = dict(path=task, content=content)
        answer = json.dumps(dict(request=dict(name="write_file", arguments=args)))
        return dict(answer=answer, tokens_per_second=10), 1, 1

    page.set_default_timeout(6000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/runtime", lambda route: route.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill("Synthetic private chat draft")
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    pick = panel.locator('.agent-picks [data-device="helper"]')
    task = panel.locator("#agent-prompt")
    run = panel.get_by_role("button", name="Run task")
    request = panel.locator("#agent-requests")
    stage = panel.locator("#agent-stage")
    worker = panel.locator(".agent-device").filter(has_text=original["label"])

    with (
        patch("jarvis.agent_nodes.exchange", exchange),
        patch("jarvis.agents.coordinator", coordinator),
        patch("jarvis.agents.qwen4.assets", return_value=True),
    ):
        worker.get_by_role("button", name="Enable Test worker").click()
        expect(pick).to_be_visible()
        panel.locator("#agent-mode").select_option("auto")
        task.fill("Auto example")
        who = panel.locator("#agent-recipients")
        expect(who).to_have_text("Laptop only")
        expect(panel.locator("#agent-tool-hint")).to_be_hidden()
        worker.get_by_role("checkbox", name="Include Test worker").check()
        expect(who).to_have_text("Laptop only")
        panel.locator("#agent-objective").select_option("speed")
        expect(who).to_have_text("Only Test worker")
        task.fill("x" * 6001)
        expect(who).to_have_text("Laptop only")
        task.fill("Auto example")
        panel.locator("#agent-category").select_option("review")
        expect(who).to_have_text("Laptop only")
        panel.locator("#agent-category").select_option("coding")
        expect(who).to_have_text("Only Test worker")
        assert not tasks
        run.click()
        expect(panel.locator("#agent-reports")).to_contain_text("Synthetic solution")
        panel.locator("#agent-rating").get_by_role("button", name="Needs work").click()
        expect(who).to_have_text("Laptop only")
        assert tasks == ["Auto example"]
        pick.click()
        for filename, decision, status in (
            ("denied.txt", "Deny", "denied"),
            ("approved.txt", "Approve once", "done"),
        ):
            target = workspace / filename
            task.fill(filename)
            tools = panel.get_by_role("checkbox", name="Allow agents")
            expect(tools).not_to_be_checked()
            tools.check()
            expect(panel.locator("#agent-token-hint")).to_contain_text("fixed token limit")
            run.click()
            expect(request).to_contain_text(filename)
            expect(request).to_contain_text(content.strip())
            expect(run).to_be_disabled()
            assert not target.exists()
            request.get_by_role("button", name=decision).click()
            expect(request.locator(".agent-request-status")).to_have_text(status)
            expect(request.get_by_role("button")).to_have_count(0)
            if status == "done":
                assert target.read_text() == content
                assert target.stat().st_mode & 0o777 == 0o600
            else:
                assert not target.exists()

        task.fill("Wait")
        run.click()
        expect(stage).to_contain_text("Waiting for the specialist")
        expect(panel.locator(".agent-participants li")).to_contain_text("Test worker")
        expect(panel.locator(".agent-participants li")).to_contain_text("Working")
        assert started.wait(2)
        panel.get_by_role("button", name="Cancel task").click()
        expect(stage).to_contain_text("Cancelled")
        expect(request).to_be_empty()

        panel.locator("#agent-mode").select_option("parallel")
        task.fill("Disconnect")
        run.click()
        expect(stage).to_contain_text("Laptop answer · no completed peer answer")
        expect(panel.locator("#agent-reports")).to_contain_text("Local answer for Disconnect")
        expect(panel.locator("#agent-reports")).to_contain_text("Worker offline")
        expect(worker).to_contain_text("Offline")
        expect(pick).to_have_count(0)
        expect(run).to_be_disabled()

        # Roll back the temporary opt-in. A disconnected worker cannot receive retries.
        worker.get_by_role("button", name="Disable Test worker").click()
        expect(worker).to_contain_text("Disabled")
        assert registry.registrations() == [original]
        panel.locator('.agent-picks [data-device="local"]').click()
        task.fill("Solo")
        run.click()
        expect(panel.locator("#agent-reports")).to_contain_text("Local answer for Solo")
        assert tasks == ["Auto example", "denied.txt", "approved.txt", "Wait", "Disconnect"]
        fresh = panel.locator(".agent-new")
        task.fill("Unsent local changes")
        expect(fresh).to_be_hidden()
        task.fill("Solo")
        fresh.click()
        expect(task).to_have_value("")
        expect(task).to_be_focused()
        expect(panel.locator(".agent-activity")).to_be_hidden()
        panel.locator(".agent-starters button").first.click()
        expect(task).to_have_value(
            "Review the code below for correctness. Point out the highest-impact issue and suggest a small test.\n\n"
        )
        expect(panel.locator("#agent-mode")).to_have_value("solo")

    open_workspace(page, "activity")
    page.locator("#activity-tab-audit").click()
    audit = page.locator("#audit")
    rows = audit.locator(".card").filter(has_text="agent_request")
    expect(rows).to_have_count(5)
    for index, status in enumerate(("done", "approved", "pending", "denied", "pending")):
        row = rows.nth(index)
        row.locator("summary").click()
        expect(row.locator("pre")).to_contain_text(f'"result_preview": "{status}"')
    expect(audit.locator("h3").filter(has_text="write_file · completed")).to_have_count(1)
    expect(audit).not_to_contain_text(content.strip())
    assert not errors, errors


def exercise_live_window(page, app, server):
    """Open, dock and follow up on one task without leaking a private draft."""
    errors, actions = [], []
    role = dict(agent="local", planning=True, answer="Implementation", elapsed_s=0.4)
    remote = dict(REMOTE, label="Studio PC", model="Code model")
    data = dict(agents=[LOCAL, remote], job=None, installed=True)
    job = dict(
        id="live1",
        status="running",
        stage="Selected agents working",
        assignments={"helper": "Implementation"},
        assignment_source="laptop",
        participants=[dict(agent="local", phase="finished"), dict(agent="helper", phase="working")],
        results=[role],
        requests=[],
    )

    def route(r):
        if r.request.method == "POST":
            actions.append(r.request.post_data_json)
            data["job"] = dict(job)
            r.fulfill(json=dict(id=job["id"]))
        elif "/job?" in r.request.url:
            r.fulfill(json=job)
        else:
            r.fulfill(json=data)

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(6000)
    page.route("**/api/agents**", route)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill("Never send this chat draft")
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    window = page.locator("#agent-window")
    toggle = page.locator("#agent-window-toggle")
    editor = panel.locator("#agent-prompt")
    task = "Review pagination. Explain how to avoid duplicate rows."
    editor.fill(task)
    toggle.click()
    expect(window).to_be_visible()
    expect(editor).to_have_value(task)
    expect(panel).to_have_count(1)
    expect(panel.locator("#agent-status")).to_have_text("2 of 2 ready")
    panel.locator("#agent-lead").click()
    expect(panel.locator("#agent-mode")).to_have_value("lead")
    pick = panel.locator('.agent-picks [data-device="helper"]')
    pick.click()
    expect(panel.locator("#agent-recipients")).to_have_text("Laptop + Studio PC")
    assert actions == []
    panel.get_by_role("button", name="Run task").click()
    live = panel.locator(".agent-step").filter(has_text="Studio PC")
    expect(live).to_have_attribute("data-phase", "working")
    expect(live).to_contain_text("Implementation")
    expect(panel.locator("#agent-status")).to_have_text("0 of 2 ready")
    live.click()
    expect(panel.locator('details[data-id="helper"][open]')).to_have_count(1)
    assert actions == [dict(prompt=task, mode="lead", agents=["helper"], allow_tools=False)]
    page.keyboard.press("Escape")
    expect(window).not_to_be_visible()
    expect(editor).to_have_value(task)
    expect(panel.get_by_role("button", name="Cancel task")).to_be_visible()
    toggle.click()
    final = "Use an ordered pair for the cursor."
    suggestion = "Try a compound cursor. " + UNSAFE + "\n" + "cursor\n" * 520 + "End."
    job.update(
        status="done",
        stage="Laptop reviewed the team’s work",
        answer=final,
        results=[
            role,
            dict(
                agent="helper",
                answer=suggestion,
                elapsed_s=1.7,
                generated_tokens=1280,
                token_limit=8178,
            ),
            dict(agent="synthesis", answer=final, elapsed_s=2.3),
        ],
    )
    data["job"] = dict(job)
    page.locator("#refresh-agents").click()
    expect(panel.locator(".agent-final")).to_have_text(final)
    live.click()
    opened = panel.locator("#agent-reports details[open]")
    expect(opened).to_contain_text(suggestion)
    check_agent_icons(panel)
    for width, height in ((320, 568), (375, 680), (768, 880), (1440, 900)):
        page.set_viewport_size(dict(width=width, height=height))
        live.click()
        # Worker answers may be many screens tall. Land on their heading and budget.
        summary = opened.locator("summary")
        expect(summary).to_be_in_viewport(ratio=0.95)
        expect(summary).to_be_focused()
        expect(summary).to_contain_text("1280 / 8178 output tokens")
        assert window.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
        assert panel.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
        summary.click()
        # A new route can reuse the same worker IDs. Never open the old answer.
        editor.fill("New task")
        live.click()
        expect(panel.locator('details[data-id="helper"] summary')).to_be_focused()
        expect(opened).to_have_count(0)
        panel.locator(".agent-step").filter(has_text="Laptop · Plan").click()
        expect(editor).to_be_focused()
        editor.fill(task)
    live.click()
    opened.get_by_role("button", name="Ask about this reply").click()
    expect(panel.locator("#agent-mode")).to_have_value("solo")
    assert suggestion in editor.input_value() and task in editor.input_value()
    run = panel.get_by_role("button", name="Run task")
    expect(run).to_be_disabled()
    editor.press("Home")
    page.keyboard.insert_text("Which cursor should I use?")
    expect(run).to_be_enabled()
    assert "Never send" not in editor.input_value()
    expect(panel.locator("input[type=checkbox]").first).not_to_be_checked()
    assert len(actions) == 1
    toggle.click()
    expect(window).not_to_be_visible()
    expect(panel).to_be_visible()
    assert suggestion in editor.input_value()
    # A browser counts UTF-16 units, while the server accepts Unicode code points.
    exact = "🧪" * 11994 + "TARGET"
    editor.fill(exact)
    assert editor.input_value() == exact
    expect(editor).to_have_attribute("aria-invalid", "false")
    expect(run).to_be_enabled()
    editor.fill("🧪" * 12001)
    expect(editor).to_have_attribute("aria-invalid", "true")
    expect(run).to_be_disabled()
    editor.press("Control+Enter")
    assert len(actions) == 1 and not errors, errors


def exercise_diagnostics(page, app, server):
    """The original timeout, evidence preview, legacy fallback and recovery with no real peers."""
    errors, sent, inspections = [], [], []
    remote = dict(REMOTE, label="Lab PC", model="Test code model")
    phone = dict(PHONE, online=True, enabled=True)
    info = dict(agents=[LOCAL, remote, phone], installed=True, job=None)
    report = "JARVIS Local 2.5.0 is this local Python application.\n[agents.py:450] Overall deadline 60 s."
    legacy = False
    replies = [
        dict(agent="local", answer="Local comment", elapsed_s=12.345),
        dict(agent="helper", answer="Unverified 215 ms claim " + UNSAFE, elapsed_s=20.432),
        dict(agent="iphone", answer="Phone comment", elapsed_s=32.127),
    ]
    job = dict(
        id="timeout",
        results=replies,
        deadline_s=60,
        elapsed_s=60.17,
        stage="Time limit reached",
        timeout_phase="synthesis",
        status="cancelled",
        answer="",
        error="No task was replayed.",
        requests=[],
    )

    def route(r):
        path = r.request.url.split("/api/agents")[-1]
        if path == "/inspection":
            inspections.append(path)
            if legacy:
                r.fulfill(status=400, json=dict(error="Unknown route"))
            else:
                r.fulfill(json=dict(report=report))
        elif r.request.method == "POST":
            assert path == "/run"
            sent.append(r.request.post_data_json)
            info["job"] = dict(job)
            r.fulfill(json=dict(id=job["id"]))
        elif path.startswith("/job?"):
            r.fulfill(json=job)
        else:
            r.fulfill(json=info)

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(5000)
    page.route("**/api/agents**", route)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    page.locator("#prompt").fill("Never send my private draft")
    page.locator("#open-agents").click()
    p = page.locator("#agent-panel")
    editor = p.locator("#agent-prompt")
    mode = p.locator("#agent-mode")
    limit = p.locator("#agent-deadline")
    note = p.locator("#agent-deadline-note")
    run = p.locator("button[type=submit]").first
    expect(p.locator("#agent-status")).to_have_text("3 of 3 ready")
    token_hint = p.locator("#agent-token-hint")
    expect(token_hint).to_be_visible()
    expect(token_hint).to_contain_text("adapt to time left, model context and measured speed")
    expect(limit).to_have_attribute("aria-describedby", "agent-token-hint")
    mode.select_option("parallel")
    for peer in ["helper", "iphone"]:
        p.locator(f'.agent-picks [data-device="{peer}"]').click()
    limit.select_option("60")
    expect(token_hint).to_contain_text("iPhone keeps its own limit")
    expect(limit).to_have_attribute("aria-describedby", "agent-token-hint agent-deadline-note")
    expect(note).to_be_visible()
    note.get_by_role("button", name="Use 5 minutes").click()
    expect(limit).to_have_value("300")
    expect(note).to_be_hidden()
    limit.select_option("60")
    editor.fill("Check JARVIS for errors in this sample job")
    expect(run).to_have_text("Preview report")
    editor.press("Control+Enter")
    expect(editor).to_have_value(re.compile(r".*JARVIS Local evidence.*", re.S))
    assert not sent and len(inspections) == 1
    assert report in editor.input_value() and "Never send" not in editor.input_value()
    expect(run).to_have_text("Run task")
    expect(limit).to_have_value("60")
    run.click()
    expect(p.locator("#agent-resume")).to_be_visible()
    expect(p.locator("#agent-reports")).to_contain_text("3 completed replies")
    expect(p.locator("#agent-reports")).to_contain_text("the final laptop review")
    expect(p.locator(".agent-step").filter(has_text="Laptop · Final")).to_contain_text("Timed out")
    expect(p.locator("#agent-reports details")).to_have_count(3)
    assert sent == [
        dict(
            prompt=editor.input_value(),
            mode="parallel",
            agents=["helper", "iphone"],
            allow_tools=False,
            deadline_s=60,
        )
    ]
    p.locator("#agent-window-toggle").click()
    page.set_viewport_size(dict(width=360, height=805))
    expect(p.locator("#agent-resume")).to_be_visible()
    assert p.evaluate("el=>el.scrollWidth <= el.clientWidth+2")
    p.locator("#agent-resume").click()
    expect(mode).to_have_value("solo")
    expect(p).to_contain_text("recalculates the laptop token limit")
    expect(limit).to_have_value("300")
    expect(p.locator("#agent-recipients")).to_have_text("Laptop only")
    expect(p.locator("#agent-roster input:checked")).to_have_count(0)
    text = editor.input_value()
    assert all(row["answer"] in text for row in replies)
    assert "Never send" not in text
    assert len(sent) == 1
    check_agent_icons(p)
    editor.fill("")
    legacy = True
    p.locator("#agent-inspect").click()
    expect(editor).to_have_value(re.compile(r".*Recorded|.*32\.1 s.*", re.S))
    body = editor.input_value()
    assert "60.2 s" in body and "Unverified 215 ms" not in body and "Lab PC" not in body
    assert len(inspections) == 2 and len(sent) == 1
    page.keyboard.press("Escape")
    editor.fill("Review these lines.")
    mode.select_option("parallel")
    p.locator('.agent-picks [data-device="helper"]').click()
    selector = p.locator("#agent-code-file")
    for name, content in [
        (".env", b"secret"),
        ("photo.jpg", b"skip"),
        ("binary.py", b"x\x00y"),
        ("key.txt", b"password=syntheticSecret"),
        ("large.txt", b"x" * 12001),
    ]:
        selector.set_input_files(dict(name=name, mimeType="text/plain", buffer=content))
        expect(editor).to_be_enabled()
        expect(editor).to_have_value("Review these lines.")
        assert not editor.input_value().endswith(content.decode())
    selector.set_input_files(
        dict(name="sample.py", mimeType="text/plain", buffer=b"def first(items): return items[0]")
    )
    expect(editor).to_have_value(re.compile(r".*def first.*", re.S))
    expect(mode).to_have_value("solo")
    expect(p.locator("#agent-recipients")).to_have_text("Laptop only")
    assert "sample.py" not in editor.input_value()
    assert len(sent) == 1 and not errors, errors
    page.set_viewport_size(dict(width=1280, height=800))


def exercise_job_recovery(page, app, server):
    """An immediate wait reply and a stale job must not create a busy retry loop."""
    errors, sent, reads, retries = [], [], [], []
    info = dict(agents=[LOCAL], can_wait=True, can_skip_results=True, installed=True, job=None)
    job = dict(id="synthetic", status="running", stage="Checking", requests=[])
    draft = "Keep this local task in the editor after a server restart."

    def route(r):
        path = r.request.url.split("/api/agents")[-1]
        if r.request.method == "POST":
            sent.append((path, r.request.post_data_json))
            r.fulfill(json=dict(id=job["id"]))
        elif path.startswith("/job?"):
            reads.append((path, time.monotonic()))
            if len(reads) == 1:
                # Another tab owns the sole waiter, so this GET returns immediately.
                r.fulfill(json=dict(job, results=[dict(agent="local", answer="Saved draft")]))
            elif len(reads) == 2:
                r.fulfill(json=dict(job, stage="Reviewing", results_unchanged=True))
            else:
                r.fulfill(status=400, json=dict(error="Unknown or superseded agent task"))
        elif len(reads) >= 3:
            retries.append(time.monotonic())
            if len(retries) == 1:
                r.fulfill(status=503, json=dict(error="Temporarily unavailable"))
            else:
                r.fulfill(json=info)
        else:
            r.fulfill(json=info)

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/agents**", route)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    editor = panel.locator("#agent-prompt")
    editor.fill(draft)
    run = panel.locator("button[type=submit]").first
    run.click()
    expect(panel.locator("#agent-stage")).to_contain_text("Reviewing")
    expect(panel.locator("#agent-reports")).to_contain_text("Saved draft")
    expect(panel).to_contain_text("No tasks were resent", timeout=14000)
    expect(editor).to_have_value(draft)
    expect(editor).to_be_enabled()
    expect(run).to_be_visible()
    expect(run).to_be_enabled()
    assert len(sent) == 1 and sent[0][0] == "/run" and sent[0][1]["prompt"] == draft
    assert len(reads) == 3 and all("&wait=1" in path for path, _ in reads), reads
    assert "&known=" not in reads[0][0] and all("&known=1" in path for path, _ in reads[1:])
    assert all(b[1] - a[1] >= 0.8 for a, b in zip(reads, reads[1:])), reads
    assert len(retries) == 2 and retries[0] - reads[2][1] >= 1.4, retries
    assert retries[1] - retries[0] >= 2.8, retries
    assert not errors, errors


def main():
    with (
        tempfile.TemporaryDirectory() as temp,
        patch.dict(
            os.environ,
            {"JARVIS_QWEN4_HOME": temp + "/qwen", "JARVIS_MODEL_LAB_HOME": temp + "/lab"},
        ),
        patch("jarvis.agent_nodes.exchange", side_effect=AssertionError("Unexpected worker I/O")),
    ):
        root = Path(temp)
        settings = Settings(
            root,
            root / "work",
            root / "data.sqlite3",
            "http://unused",
            "test",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        app = WebApp(
            JarvisAgent(
                settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
            ),
            "synthetic-worker-token-" * 3,
        )
        with patch.object(app.background, "start"), patch.object(app.learning, "start"):
            server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                try:
                    for check in (
                        exercise,
                        exercise_live_window,
                        exercise_diagnostics,
                        exercise_job_recovery,
                        exercise_workflow,
                    ):
                        page = browser.new_page()
                        check(page, app, server)
                        page.close()
                    assert not provider.calls
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
    print(
        "Verified synthetic agents in Chromium with real local approvals, denial, tool audit, "
        "cancellation, bounded job recovery, offline fallback, registration rollback, "
        "privacy and mobile layout."
    )


if __name__ == "__main__":
    main()
