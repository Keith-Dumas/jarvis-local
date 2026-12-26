"""Check cold startup and delayed optional Compute panels against synthetic local data."""

import os
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import test_release
from playwright.sync_api import expect, sync_playwright

FILES = {f"/compute_{part}.js" for part in ("earnings", "gpu", "pool", "spare")}
GPU = "/compute_gpu.js"


def exercise(page, server, *, fail):
    errors, calls, pending = [], [], []
    assets = Counter()
    data = dict(
        devices=[],
        stopped=False,
        rates=[],
        gpu_prep=[dict(id="worker", state="offline")],
        trial=dict(eligible=[], state="idle", history=[]),
    )

    def intercept(route):
        request = route.request
        if not request.url.startswith(server.origin + "/") or request.method != "GET":
            errors.append("Unexpected origin or write")
            return route.abort()
        path = request.url[len(server.origin) :]
        if path in FILES:
            assets[path] += 1
            assert request.resource_type == "script"
            assert not request.headers.get("authorization")
            if path == GPU and assets[path] == 1:
                if fail:
                    return route.abort()
                pending.append(route)
                return
        if path.startswith("/api/compute"):
            calls.append(path)
            return route.fulfill(json=data)
        return route.continue_()

    page.set_default_timeout(5500)
    page.route("**/*", intercept)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(server.origin + "/#token=" + server.app.token)
    expect(page.locator("#shell")).to_be_visible()
    assert not assets and not calls and not errors, (assets, calls, errors)
    assert page.evaluate("""() => !window.computePool && !window.computeSpare
        && !window.computeGpu && !window.computeEarnings
        && typeof window.computeView.focusDevice==='function'
        && typeof computeView.activate==='function'""")

    def navigate(view):
        page.evaluate("view=>selectWorkspace(view)", view)
        expect(page.locator("#" + view + "-view")).to_be_visible()

    navigate("compute")
    refresh = page.locator("#compute-refresh")
    expect(refresh).to_be_enabled()
    expect(page.locator("#compute-stop")).to_be_enabled()
    issue = page.get_by_text("Some Compute panels could not load", exact=False)
    if fail:
        expect(issue).to_be_visible()
        assert calls == ["/api/compute"]
        refresh.click()
        expect(issue).to_have_count(0)
    else:
        expect(page.locator("#compute-earnings > *").first).to_be_attached()
        assert len(pending) == 1
        navigate("library")
        pending.pop().continue_()
        expect(page.locator("#compute-spare > *").first).to_be_attached()
        assert calls == ["/api/compute"]
        navigate("compute")
    expect(page.locator("#compute-gpu")).to_be_visible()
    expect(page.locator("#compute-earnings")).to_be_visible()
    navigate("library")
    navigate("compute")
    expect(refresh).to_be_enabled()
    assert assets == Counter({name: 2 if fail and name == GPU else 1 for name in FILES}), assets
    assert calls == ["/api/compute"] * 3, calls
    assert not errors, errors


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
        for width, height, fail in [(1366, 860, True), (320, 640, False)]:
            fixture = test_release.WebTests()
            fixture.setUp()
            try:
                with browser.new_context(
                    viewport=dict(width=width, height=height), service_workers="block"
                ) as context:
                    exercise(context.new_page(), fixture.server, fail=fail)
                    assert not fixture.provider.received
            finally:
                fixture.tearDown()
                fixture.doCleanups()
    print("Verified cold startup, delayed and failed panel loads, safe retries and navigation.")


if __name__ == "__main__":
    main()
