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
    assert panel.locator("#agent-build-here svg").evaluate(
        "icon => uiIcon('projects',16).isEqualNode(icon)"
    )
    assert panel.locator("svg").evaluate_all(
        """icons => icons.every(icon => ['computers','agents','phone','up','pages','logo',
        'activity','clock','refresh','projects'].some(key => [16,17,19,20].some(size =>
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
    panel.locator("#agent-build-chat").click()
    expect(panel.locator("#agent-build-note")).to_contain_text("already has a draft")
    expect(draft).to_have_value("Chat must stay private")
    expect(task).to_have_value("Separate synthetic task")
    assert not actions
    run.click()
    stop = panel.get_by_role("button", name="Cancel task")
    expect(stop).to_be_visible()
    expect(panel.locator("#agent-build-chat")).to_be_disabled()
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
                recovered_empty=True,
                empty_attempt_tokens=120,
                tokens_per_second=18.5,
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
    expect(panel).to_contain_text("Recovered after an empty local answer (120 tokens)")
    expect(panel).to_contain_text("Retry used 18 / 1820 output tokens")
    expect(panel).to_contain_text("Retry 18.5 tokens/s")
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
            expect(panel.locator("#agent-tool-hint")).to_contain_text("create a file")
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


def exercise_laptop_lead(page, app, server):
    """Changing recipients edits a plan without sending anything or losing prior answers."""
    errors, sent = [], []
    remote = dict(
        REMOTE, label="Studio PC", revision="one", workspace_tools=["list_files", "read_file"]
    )
    phone = dict(PHONE, online=True, enabled=True, workspace_tools=[])
    data = dict(agents=[LOCAL, remote, phone], job=None, installed=True)

    def route(r):
        if r.request.method == "POST":
            assert r.request.url.endswith("/agents/run")
            body = r.request.post_data_json
            sent.append(body)
            style = body.get("lead_style")
            job = dict(
                id=f"{len(sent):032x}",
                mode=body["mode"],
                status="done",
                stage="Finished",
                requests=[],
                answer="Answer " + str(len(sent)),
                results=[
                    dict(agent=key, answer="Result")
                    for key in ["local", *body["agents"], "synthesis"]
                ],
            )
            if style:
                job.update(
                    assignments=dict.fromkeys(body["agents"], "Review"),
                    assignment_source="local_rules" if style == "fast" else "laptop",
                    laptop_check="used" if style == "thorough" else "skipped",
                )
            if style == "recheck":
                job["results"][1].update(
                    recheck="revised",
                    recheck_s=1.4,
                    recheck_generated_tokens=12,
                    recheck_tokens_per_second=15.0,
                    request_bytes=100,
                    response_bytes=200,
                    recheck_request_bytes=300,
                    recheck_response_bytes=400,
                )
                job["lead_checks"] = dict(
                    selected=2,
                    usable=1,
                    workspace=False,
                    proposals=0,
                    invalid_format=1,
                    matched_laptop=0,
                    disagreed=1,
                    final_matches_laptop=False,
                    final_matches_workers=1,
                    rechecked=1,
                    final_format="passed",
                )
            data["job"] = job
            r.fulfill(json=dict(id=job["id"]))
        elif "/job?" in r.request.url:
            r.fulfill(json=data["job"])
        else:
            r.fulfill(json=data)

    page.set_default_timeout(6000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.route("**/api/agents**", route)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "agents")
    panel = page.locator("#agent-panel")
    lead = panel.locator("#agent-lead")
    team = panel.locator("#agent-lead-team")
    style = team.locator("#agent-lead-style")
    steps = panel.locator(".agent-route")
    editor = panel.locator("#agent-prompt")
    run = panel.get_by_role("button", name="Run task")
    peer = team.locator('[data-worker="helper"]')
    mobile = team.locator('[data-worker="iphone"]')
    final = panel.locator(".agent-final")
    refresh = panel.locator("#refresh-agents")
    task = "Compare two ways to test a queue."
    expect(lead).to_be_visible()
    expect(team).to_be_hidden()
    expect(panel.locator("#agent-status")).to_have_text("3 of 3 ready")
    editor.fill(task)
    run.click()
    expect(final).to_have_text("Answer 1")
    assert sent == [dict(prompt=task, mode="solo", agents=[], allow_tools=False)]
    lead.click()
    expect(style).to_have_value("auto")
    deadline = panel.locator("#agent-deadline")
    deadline.select_option("60")
    expect(team).to_contain_text("focused on final review")
    deadline.select_option("900")
    expect(team).to_contain_text("Independent laptop check")
    expect(run).to_be_disabled()
    expect(peer).to_have_attribute("aria-pressed", "false")
    expect(steps).to_contain_text("Add a worker")
    expect(steps).to_contain_text("Laptop · Plan")
    peer.click()
    expect(panel.get_by_role("checkbox", name="Include Studio PC")).to_be_checked()
    actions = panel.get_by_role("checkbox", name="Allow agents")
    permissions = panel.locator("#agent-tool-hint")
    expect(permissions).to_contain_text("list files, read a file")
    expect(permissions).not_to_contain_text("create a file")
    expect(panel.locator("#agent-recipients")).to_have_text("Laptop + Studio PC")
    expect(steps).to_contain_text("Studio PC")
    save = panel.locator("#agent-save-team")
    use = panel.locator("#agent-use-team")
    saved = panel.locator("#agent-team-list")
    save.click()
    expect(saved).to_contain_text("Auto")
    style.select_option("fast")
    save.click()
    expect(saved).to_contain_text("Fast")
    assert page.evaluate("JSON.parse(localStorage.getItem('jarvis-teams-v1'))") == [
        ["lead", "fast", "900", ["pc@one"]],
        ["lead", "", "900", ["pc@one"]],
    ]
    style.select_option("thorough")
    panel.get_by_role("checkbox", name="Allow agents").check()
    saved.select_option("1")
    use.click()
    expect(style).to_have_value("auto")
    expect(panel.get_by_role("checkbox", name="Allow agents")).not_to_be_checked()
    saved.select_option("0")
    use.click()
    expect(style).to_have_value("fast")
    expect(editor).to_have_value(task)
    assert len(sent) == 1
    expect(team).to_contain_text("direct final review")
    run.click()
    expect(final).to_have_text("Answer 2")
    expect(panel.locator(".agent-flow h4")).to_contain_text("Local roles")
    assert sent[-1] == dict(
        prompt=task, mode="lead", agents=["helper"], lead_style="fast", allow_tools=False
    )
    # Leave the prompt alone. A different team needs a fresh route and fresh consent.
    panel.get_by_role("checkbox", name="Allow agents").check()
    mobile.click()
    expect(panel.get_by_role("checkbox", name="Allow agents")).not_to_be_checked()
    expect(panel.locator(".agent-flow h4")).to_have_text("Planned route")
    expect(steps).to_contain_text("iPhone")
    expect(final).to_have_text("Answer 2")
    assert len(sent) == 2
    style.select_option("thorough")
    expect(team).to_contain_text("Independent laptop check")
    for width, height in ((1366, 900), (390, 830), (320, 568)):
        page.set_viewport_size(dict(width=width, height=height))
        team.scroll_into_view_if_needed()
        for el in (panel, team, steps):
            assert el.evaluate("e=>e.scrollWidth<=e.clientWidth+1"), width
        if os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
            page.screenshot(
                path=Path(os.environ["JARVIS_FIXTURE_SCREENSHOTS"]) / f"lead-{width}.png"
            )
    run.click()
    expect(final).to_have_text("Answer 3")
    expect(panel.locator("#agent-stage")).to_contain_text("Independent laptop check used")
    assert sent[-1] == dict(
        prompt=task,
        mode="lead",
        agents=["helper", "iphone"],
        lead_style="thorough",
        allow_tools=False,
    )
    style.select_option("recheck")
    peer.click()
    expect(actions).to_be_disabled()
    expect(permissions).to_contain_text("text only")
    expect(team).to_contain_text("Select a PC")
    expect(run).to_be_disabled()
    peer.click()
    actions.check()
    expect(team).to_contain_text("Turn off workspace actions")
    expect(run).to_be_disabled()
    expect(style).to_be_enabled()
    actions.uncheck()
    deadline.select_option("60")
    expect(run).to_be_disabled()
    expect(team).to_contain_text("2 minutes or more")
    deadline.select_option("300")
    expect(run).to_be_enabled()
    expect(team).to_contain_text("check its own draft")
    deadline.select_option("14400")
    save.click()
    expect(saved).to_contain_text("Double-check")
    expect(saved).to_contain_text("4 hours")
    style.select_option("fast")
    deadline.select_option("900")
    use.click()
    expect(style).to_have_value("recheck")
    expect(deadline).to_have_value("14400")
    expect(actions).not_to_be_checked()
    run.click()
    expect(final).to_have_text("Answer 4")
    assert sent[-1]["deadline_s"] == 14400
    assert sent[-1]["lead_style"] == "recheck" and not sent[-1]["allow_tools"]
    expect(steps).to_contain_text("Revised own answer")
    expect(panel.locator("#agent-reports")).to_contain_text(
        "Revised own answer (1.4 s, 12 tokens, 15.0 tokens/s)"
    )
    expect(panel.locator("#agent-reports")).to_contain_text("1,000 bytes of task data total")
    checks = panel.locator("#agent-check-summary")
    expect(checks).to_contain_text("Usable worker replies 1 / 2")
    expect(checks).to_contain_text("Self-checks completed 1")
    expect(checks).to_contain_text("Wrong format 1")
    expect(checks).to_contain_text("Workers matching laptop draft 0 / 1")
    expect(checks).to_contain_text("Laptop changed its result")
    expect(panel.locator("#agent-reports")).to_contain_text("The independent answers differed")
    expect(checks).to_contain_text("Final format matched")
    review = panel.locator("#agent-build-review")
    review.click()
    preview = page.locator("#agent-builder")
    expect(preview).to_contain_text("your task and the laptop’s review")
    expect(preview).to_contain_text("You approve each save and command")
    expect(preview.locator(".build-task")).to_have_text(task)
    page.route("**/api/agents/build", lambda r: r.continue_())
    with (
        patch.dict(app.team.jobs, {False: dict(data["job"], _build_prompt=task)}),
        patch("jarvis.web.qwen4.assets", return_value=True),
        patch.object(app.agent, "ask", return_value="Synthetic review build") as ask,
    ):
        with page.expect_request("**/api/agents/build") as posted:
            preview.get_by_role("button", name="Start build").click()
        assert posted.value.post_data_json == dict(prompt=task, review_id=data["job"]["id"])
        expect(preview.locator("#agent-builder-log")).to_contain_text("Synthetic review build")
        assert ask.call_args.kwargs["build_review"] == "Answer 4"
    preview.get_by_role("button", name="Continue in Chat").click()
    expect(page.locator("#chat-view")).to_be_visible()
    page.wait_for_function(
        "id=>state.conversation===id && !state.transcriptLoading", arg=ask.call_args.args[1]
    )
    open_workspace(page, "agents")
    expect(editor).to_have_value(task)
    editor.fill("Different task")
    expect(review).to_be_hidden()
    editor.fill(task)
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    mobile.click()
    expect(steps).not_to_contain_text("iPhone")
    expect(final).to_have_text("Answer 4")
    remote["revision"] = "two"
    refresh.click()
    expect(peer).to_have_attribute("aria-pressed", "false")
    expect(run).to_be_disabled()
    data.update(agents=[dict(LOCAL, busy=True), dict(remote, busy=True)])
    refresh.click()
    expect(team).to_contain_text("Laptop busy")
    expect(team.get_by_role("button", name="Set up a PC")).to_be_hidden()
    expect(run).to_be_disabled()
    again = team.get_by_role("button", name="Check again")
    data.update(agents=[LOCAL, dict(remote, busy=True)])
    again.click()
    expect(team).to_contain_text("helpers are busy")
    data.update(agents=[LOCAL, remote, phone])
    again.click()
    expect(again).to_be_hidden()
    expect(peer).to_have_attribute("aria-pressed", "false")
    expect(run).to_be_disabled()
    expect(editor).to_have_value(task)
    data["remote_paused"] = True
    refresh.click()
    expect(team.get_by_role("button", name="Open Security")).to_be_visible()
    expect(peer).to_have_count(0)
    data.update(agents=[LOCAL], remote_paused=False)
    refresh.click()
    expect(team.get_by_role("button", name="Set up a PC")).to_be_visible()
    expect(team.get_by_role("button", name="Connect iPhone")).to_be_visible()
    expect(editor).to_have_value(task)
    expect(run).to_be_disabled()
    assert len(sent) == 4 and not errors, errors


def exercise_live_window(page, app, server):
    """Open, dock and follow up on one task without leaking a private draft."""
    errors, actions = [], []
    role = dict(agent="local", planning=True, answer="Implementation", elapsed_s=0.4)
    remote = dict(REMOTE, label="Studio PC", model="Code model")
    data = dict(agents=[LOCAL, remote], job=None, installed=True)
    job = dict(
        id="live1",
        mode="lead",
        laptop_check="running",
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
    expect(panel.locator("#agent-check-summary")).to_contain_text("Laptop drafting independently")
    expect(panel.locator(".agent-route")).to_contain_text("Independent draft")
    expect(panel.locator("#agent-status")).to_have_text("0 of 2 ready")
    live.click()
    expect(panel.locator('details[data-id="helper"][open]')).to_have_count(1)
    assert actions == [
        dict(prompt=task, mode="lead", agents=["helper"], allow_tools=False, lead_style="auto")
    ]
    page.keyboard.press("Escape")
    expect(window).not_to_be_visible()
    expect(editor).to_have_value(task)
    expect(panel.get_by_role("button", name="Cancel task")).to_be_visible()
    job.update(rechecking=["helper"], laptop_check="ready")
    data["job"] = dict(job)
    toggle.click()
    expect(live).to_contain_text("Checking own answer")
    expect(panel.locator("#agent-check-summary")).to_contain_text("Laptop draft ready")
    expect(panel.locator("#agent-check-summary")).to_contain_text("Studio PC")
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
    expect(panel.locator("#agent-build-chat")).to_be_disabled()
    expect(panel.locator("#agent-build-here")).to_be_disabled()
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
    report = "JARVIS Local 3.1.0 is this local Python application.\n[agents.py:450] Overall deadline 60 s."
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
    expect(p.locator("#agent-build-chat")).to_be_disabled()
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
    expect(p.locator("#agent-build-chat")).to_be_disabled()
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
    expect(p.locator("#agent-build-chat")).to_be_disabled()
    expect(p.locator("#agent-build-here")).to_be_disabled()
    expect(mode).to_have_value("solo")
    expect(p.locator("#agent-recipients")).to_have_text("Laptop only")
    assert "sample.py" not in editor.input_value()
    assert len(sent) == 1 and not errors, errors
    page.set_viewport_size(dict(width=1280, height=800))


def exercise_build_chat(page, app, server):
    """Handoff is a fresh, unsent personal draft, even from the live window."""
    errors, posts = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    page.set_default_timeout(5000)
    data = dict(agents=[LOCAL], installed=False, job=None)
    page.route("**/api/agents**", lambda r: r.fulfill(json=data))
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    page.evaluate("newConversation({id:'other',name:'Another project'})")
    page.evaluate("state.conversation = 'old-chat'")
    panel = page.locator("#agent-panel")
    task = panel.locator("#agent-prompt")
    build = panel.get_by_role("button", name="Build in Chat")
    chat = page.locator("#prompt")
    page.locator("#open-agents").click()
    expect(build).to_be_disabled()
    panel.get_by_role("button", name="Try an example").click()
    expect(build).to_be_disabled()
    task.fill("")
    page.evaluate("state.readOnlyTools=true")
    task.fill("Create a small game")
    build.click()
    expect(panel.locator("#agent-build-note")).to_contain_text("read-only")
    expect(chat).to_have_value("")
    page.evaluate("state.readOnlyTools=false")
    task.fill("x" * chat.evaluate("el=>el.maxLength"))
    build.click()
    expect(panel.locator("#agent-build-note")).to_contain_text("Chat limit")
    expect(chat).to_have_value("")
    request = "Create a small Rust game.\n" + UNSAFE
    task.fill(request)
    page.evaluate("state.transcriptLoading=true")
    build.click()
    expect(panel.locator("#agent-build-note")).to_contain_text("Finish the current")
    assert page.evaluate("state.project.id==='other' && state.conversation==='old-chat'")
    page.evaluate("state.transcriptLoading=false")
    build.focus()
    build.press("Enter")
    expect(chat).to_have_value("/build " + request)
    expect(chat).to_be_focused()
    expect(page.locator("#notice")).to_contain_text(str(app.agent.settings.workspace))
    expect(page.locator("#notice")).to_contain_text("approval")
    assert page.evaluate("!state.project && !state.conversation && !state.transcript")
    chat.fill("")
    page.locator("#open-agents").click()
    expect(task).to_have_value(request)
    panel.locator("#agent-window-toggle").click()
    page.set_viewport_size(dict(width=320, height=640))
    task.fill("/build Write a script")
    expect(build).to_be_visible()
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+2")
    build.click()
    expect(page.locator("#agent-window")).to_be_hidden()
    expect(chat).to_be_focused()
    expect(chat).to_have_value("/build Write a script")
    assert not posts and not errors, (posts, errors)


def exercise_build_here(page, app, server):
    """Real build route, job stream, approval broker and cancel with a synthetic Qwen."""
    errors, sent, decisions = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request",
        lambda req: sent.append(req.post_data_json) if req.url.endswith("/agents/build") else None,
    )
    page.set_default_timeout(6000)
    page.route("**/api/agents", lambda r: r.fulfill(json=dict(agents=[LOCAL], job=None)))
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "chat")
    draft = page.locator("#prompt")
    draft.fill("Private chat draft")
    page.locator("#open-agents").click()
    panel = page.locator("#agent-panel")
    editor = panel.locator("#agent-prompt")
    task = "Write a short Python script."
    editor.fill(task)
    args = dict(path="hello.py", content="print('hello')\n# " + UNSAFE + "\n")

    def synthetic(prompt, conversation, approve, *, on_event, model, cancel, build_review):
        assert prompt == "/build " + task and build_review == ""
        on_event(dict(type="tool", name="write_file", arguments=args))
        outcome = json.loads(app.agent.tools.execute("write_file", args, approve, cancel=cancel))
        if cancel.is_set():
            raise Cancelled("Build cancelled")
        decisions.append(outcome["ok"])
        on_event(dict(type="tool_result", name="write_file", result=outcome))
        on_event(dict(type="delta", text="Synthetic response"))
        return "Synthetic response"

    with (
        patch("jarvis.web.qwen4.assets", return_value=True),
        patch.object(app.agent, "ask", side_effect=synthetic),
    ):
        for number, choice in enumerate(("Deny", "Allow this action", "Stop build"), 1):
            if number == 2:
                page.set_viewport_size(dict(width=320, height=640))
                panel.locator("#agent-window-toggle").click()
            panel.locator("#agent-build-here").click()
            dialog = page.locator("#agent-builder")
            expect(dialog).to_be_visible()
            expect(dialog).to_contain_text(str(app.agent.settings.workspace))
            assert len(sent) == number - 1
            dialog.get_by_role("button", name="Start build").click()
            expect(dialog.locator("#approval")).to_be_visible()
            expect(dialog.locator("#approval-name")).to_have_text("write_file")
            review = dialog.locator("#write-review")
            expect(review.locator("strong")).to_have_text("New file")
            review.locator("summary").click()
            raw = dialog.locator("#approval-arguments")
            expect(raw).to_be_visible()
            assert json.loads(raw.text_content()) == args
            assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+2")
            expect(dialog.locator("img")).to_have_count(0)
            assert sent == [dict(prompt=task)] * number
            page.keyboard.press("Escape")
            expect(dialog).to_be_visible()
            dialog.get_by_role("button", name=choice, exact=True).click()
            expect(dialog.get_by_role("button", name="Close")).to_be_visible()
            if number < 3:
                expect(dialog.locator("#agent-builder-log")).to_contain_text("Synthetic response")
                row = dialog.locator("#agent-builder-log details")
                expect(row).to_have_count(1)
                allowed = choice == "Allow this action"
                expect(row.locator("summary")).to_have_text(
                    "Saved hello.py" if allowed else "write_file declined or expired"
                )
                assert dialog.get_by_role("button", name="My builds").is_visible() == allowed
                row.locator("summary").click()
                expect(row.locator("pre")).to_have_count(2)
                assert json.loads(row.locator("pre").first.inner_text()) == args
                assert json.loads(row.locator("pre").last.inner_text())["ok"] == allowed
                expect(dialog.locator("img")).to_have_count(0)
                target = app.agent.settings.workspace / args["path"]
                if allowed:
                    assert target.read_text() == args["content"]
                    target.unlink()
                else:
                    assert not target.exists()
                dialog.get_by_role("button", name="Continue in Chat").click()
                expect(dialog).to_contain_text("already has a draft")
            else:
                expect(dialog.locator("#agent-builder-stage")).to_contain_text("cancelled")
            dialog.get_by_role("button", name="Close").click()
            expect(page.locator("#chat-view #approval")).to_be_hidden()
            expect(draft).to_have_value("Private chat draft")
            expect(editor).to_have_value(task)
        assert decisions == [False, True]
    assert not errors, errors


def exercise_extended_deadline(page, app, server):
    """A long task can be retried, recovered and stopped without resending a draft."""
    errors, actions = [], []
    info = dict(agents=[LOCAL], job=None)

    def route(r):
        path = r.request.url.split("/api/agents")[-1]
        if r.request.method == "GET":
            r.fulfill(json=info["job"] if path.startswith("/job?") else info)
            return
        body = r.request.post_data_json
        actions.append((path, body))
        if path == "/run":
            if len(actions) == 1:
                r.fulfill(status=409, json={"error": "Synthetic busy device"})
                return
            info["job"] = dict(
                id="long",
                mode="solo",
                status="running",
                stage="Writing",
                results=[],
                requests=[],
                deadline_s=body["deadline_s"],
                remaining_s=14338,
            )
        else:
            assert path == "/cancel"
            info["job"].update(status="cancelled", stage="", elapsed_s=3661.8)
        r.fulfill(json={"id": "long"})

    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/agents**", route)
    page.route("**/api/runtime", lambda r: r.fulfill(json=RUNTIME))
    page.goto(server.origin + "/#token=" + app.token)
    open_workspace(page, "agents")
    panel = page.locator("#agent-panel")
    editor = panel.locator("#agent-prompt")
    limit = panel.locator("#agent-deadline")
    note = panel.locator("#agent-deadline-note")
    timer = panel.locator(".agent-elapsed")
    expect(limit).to_have_value("900")
    choices = limit.locator("option").evaluate_all("options=>options.map(x=>Number(x.value))")
    assert choices == [60, 120, 300, 900, 1800, 3600, 7200, 14400]
    for hours in (1, 2, 4):
        limit.select_option(str(hours * 3600))
        expect(note).to_contain_text(f"Up to {hours} hour")
        expect(note).to_contain_text("Build here and approvals")
        expect(note.locator("button")).to_be_hidden()
    editor.fill("Write a sample test")
    run = panel.get_by_role("button", name="Run task")
    run.click()
    expect(panel).to_contain_text("Synthetic busy device")
    expect(limit).to_have_value("14400")
    run.click()
    expect(timer).to_have_text("3h 58m 58s left")
    assert actions[0] == actions[1] and actions[1][1]["deadline_s"] == 14400
    page.set_viewport_size(dict(width=320, height=568))
    page.reload()
    open_workspace(page, "agents")
    expect(timer).to_have_text("3h 58m 58s left")
    expect(limit).to_have_value("14400")
    expect(limit).to_be_disabled()
    expect(editor).to_have_value("")
    panel.locator("#agent-window-toggle").click()
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    panel.get_by_role("button", name="Cancel task").click()
    expect(timer).to_have_text("1h 1m 2s")
    panel.locator(".agent-new").click()
    expect(limit).to_have_value("900")
    assert len(actions) == 3 and actions[-1] == ("/cancel", {"id": "long"})
    assert not errors, errors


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
                        exercise_extended_deadline,
                        exercise_build_chat,
                        exercise,
                        exercise_laptop_lead,
                        exercise_live_window,
                        exercise_diagnostics,
                        exercise_job_recovery,
                        exercise_workflow,
                        exercise_build_here,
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
