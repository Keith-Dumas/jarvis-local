"""Synthetic offline browser test of fixed exercises, peer selection and alert freshness."""

import csv
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_workspace
from verify_protection_ui import _HOST, _LINK, _SIGNALS, events
from verify_quick_find_ui import fixture

from jarvis import (
    agents,
    defense_evidence,
    defense_link,
    defense_network,
    defense_posture,
    defense_signals,
    security_drills,
)
from jarvis.web import LocalServer


def exercise(browser, width):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        blocks = threading.Event()
        asked = []

        @contextmanager
        def coordinator(app, key, cancel):
            def solve(prompt, **options):
                if blocks.is_set():
                    cancel.wait(15)
                    if cancel.is_set():
                        raise agents.Cancelled("Fixture cancellation")
                if options.get("planning"):
                    return dict(answer="RV")
                return dict(answer='["D","B","A","C","D","A","B","C"]', recovered_empty=True)

            yield solve

        def worker(name, prompt, *args, **kwargs):
            asked.append(name)
            return dict(answer="ABCDBACB")

        peers = [
            dict(
                id=name,
                revision=chr(97 + i) * 64,
                label=f"Test {i + 1} <b>",
                expires_at=9999999999,
                enabled=True,
                kind="ssh",
                state="enabled",
                online=True,
                busy=False,
                capabilities=["reasoning", "review"],
            )
            for i, name in enumerate(["alder", "beech"])
        ]
        with (
            patch.dict(os.environ, {"HOME": folder, "JARVIS_QWEN4_HOME": str(root / "models")}),
            patch.object(defense_signals, "collect", return_value=_SIGNALS),
            patch.object(
                defense_network, "status", return_value=dict(enabled=True, permitted=True)
            ),
            patch.object(defense_network, "set_enabled") as switch,
            patch.object(defense_link.Link, "sample", return_value=_LINK),
            patch.object(defense_evidence, "collect", return_value=events()),
            patch.object(defense_posture, "collect", return_value=_HOST) as health,
            LocalServer(("127.0.0.1", 0), fixture(root)) as server,
            patch.object(agents.qwen4, "assets", return_value=True),
            patch.object(agents, "coordinator", coordinator),
            patch.object(server.app.team.inventory, "snapshot", return_value=dict(pcs=peers)),
            patch.object(server.app.team.registry, "describe", return_value=peers),
            patch.object(server.app.team.registry, "ask", side_effect=worker),
            patch.object(agents.phone_agent, "ask") as phone,
            browser.new_context(viewport={"width": width, "height": 940}) as context,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                page = context.new_page()
                page.set_default_timeout(8000)
                get = page.locator
                outside = []
                errors = []
                starts = []
                dropped = []

                def restrict(route):
                    r = route.request
                    if not r.url.startswith(server.origin + "/"):
                        outside.append(1)
                        return route.abort()
                    if r.url.endswith("/api/defense/drills/start"):
                        starts.append(r.post_data_json)
                    if r.url.endswith("/api/defense/drills/result") and not dropped:
                        dropped.append(1)
                        return route.abort()
                    return route.continue_()

                page.route("**/*", restrict)
                page.on("pageerror", lambda error: errors.append(str(error)))

                def layout(label):
                    for selector in ("body", "#security-view", "#sec-panel", "#sec-drills-pane"):
                        assert get(selector).evaluate("e=>e.scrollWidth<=e.clientWidth+2"), (
                            width,
                            selector,
                        )
                    if screenshots := os.getenv("JARVIS_FIXTURE_SCREENSHOTS"):
                        page.screenshot(path=Path(screenshots) / f"drills-{width}-{label}.png")

                page.goto(server.origin + "/#token=" + server.app.token)
                expect(get("#home-content")).to_contain_text("Photo library")
                open_workspace(page, "security")
                expect(get("#guard-headline")).to_contain_text("SSH failure followed")
                get("#guard-watch").click()
                expect(get("#guard-status")).to_contain_text("6 unread")
                get("#guard-details").click()
                expect(get("#guard-history li")).to_have_count(6)
                get("#guard-category").select_option("access")
                expect(get("#guard-history li")).to_have_count(2)
                expect(get("#guard-seen")).to_be_disabled()
                get("#guard-category").select_option("system")
                expect(get("#guard-history li")).to_have_count(4)
                get("#guard-category").select_option("unread")
                expect(get("#guard-seen")).to_be_enabled()
                get("#guard-seen").click()
                expect(get("#guard-history")).to_contain_text("No alerts match")
                # A failed refresh must clear stale indicators and disable export.
                health.side_effect = OSError("simulated loss")
                guard = server.app.protection
                with guard.lock:
                    guard.at = None
                page.evaluate("window.jarvisProtection.refresh()")
                expect(get("#guard-export")).to_be_disabled()
                expect(get("#guard-origins article")).to_have_count(0)
                expect(get("#guard-alerts-ask")).to_be_disabled()
                expect(get("#guard-coverage")).to_contain_text("unavailable")
                health.side_effect = None
                with guard.lock:
                    guard.at = None
                page.evaluate("window.jarvisProtection.refresh()")
                expect(get("#guard-export")).to_be_enabled()
                get("#sec-drills").click()
                expect(get("#drill-case")).to_have_value("B1")
                expect(get("#drill-questions li")).to_have_count(8)
                layout("choose")
                get("#drill-mode").select_option("manual")
                expect(get("#drill-run")).to_be_disabled()
                for code, label in [
                    ("R1", "Stop and notify"),
                    ("R2", "Accountability"),
                    ("B2", "isolate the affected device"),
                    ("B1", "Routine observation"),
                ]:
                    get("#drill-case").select_option(code)
                    expect(get("#drill-questions button span").first).not_to_be_empty()
                    expect(get("#drill-questions li").first).to_contain_text(label)
                    assert all(get("#drill-questions button span").all_text_contents())
                    layout(code)
                for n, letter in enumerate("DBCCDABC"):
                    get("#drill-questions li").nth(n).get_by_role(
                        "button", name=re.compile("^" + letter + r"\b")
                    ).click()
                get("#drill-grade").click()
                expect(get("#drill-result")).to_contain_text("7/8")
                expect(get("#drill-result")).to_contain_text("1 high-consequence")
                expect(get("#drill-questions .drill-flag")).to_have_count(1)
                expect(get("#drill-run")).to_have_text("Try again")
                get("#drill-run").click()
                expect(get("#drill-run")).to_be_disabled()
                expect(get("#drill-result")).to_be_hidden()
                expect(get("#drill-questions [aria-pressed=true]")).to_have_count(0)
                assert not starts and not asked
                get("#drill-mode").select_option("lead")
                expect(get("#drill-run")).to_be_disabled()
                expect(get("#drill-pcs b")).to_have_count(0)
                for peer in get("#drill-pcs input").all():
                    peer.check()
                get("#drill-run").click()
                expect(get("#drill-result")).to_contain_text("8/8")
                expect(get("#drill-result")).to_contain_text("recovered")
                expect(get("#drill-result")).to_contain_text("1 corrected")
                expect(get(".drill-change")).to_have_count(1)
                expect(get("#drill-against option")).to_have_count(1)
                assert dropped == [1]
                expect(get(".drill-breakdown>div")).to_have_count(4)
                assert sorted(asked) == ["alder", "beech"] and len(starts) == 1
                assert set(starts[0]) == {"mode", "case", "pcs"}
                expect(get("#drill-history button")).to_have_count(2)
                layout("lead")
                get("#drill-history button").nth(1).click()
                expect(get("#drill-result")).to_contain_text("7/8")
                expect(get("#drill-result")).to_contain_text("1 new miss")
                get("#drill-run").click()
                expect(get("#drill-result")).to_be_hidden()
                get("#drill-mode").select_option("delegate")
                peers_ui = get("#drill-pcs input")
                peers_ui.first.check()
                peers_ui.last.check()
                expect(peers_ui.first).not_to_be_checked()
                get("#drill-run").click()
                expect(get("#drill-history button")).to_have_count(3)
                assert asked[-1] == "beech" and len(asked) == 3
                get("#drill-mode").select_option("parallel")
                peers_ui.first.check()
                get("#drill-run").click()
                expect(get("#drill-history button")).to_have_count(4)
                expect(get("#drill-result")).to_contain_text("8/8")
                assert len(asked) == 4
                expect(get("#drill-totals>div")).to_have_count(4)
                get("#drill-against").select_option(index=1)
                expect(get("#drill-result")).to_contain_text("All eight answers match")
                get("#drill-against").select_option(index=2)
                expect(get("#drill-result")).to_contain_text("1 corrected")
                with page.expect_download() as download:
                    get("#drill-save").click()
                with download.value.path().open() as file:
                    raw = file.read()
                    rows = list(csv.DictReader(raw.splitlines()))
                assert [row["mode"] for row in rows] == ["manual", "lead", "delegate", "parallel"]
                assert rows[0]["correct_out_of_8"] == "7" and rows[0]["flagged"] == "1"
                for private in ("Test", "<b>", "alder", "beech", "DBCCDABC", "a" * 64):
                    assert private not in raw
                layout("scores")
                # A registration reused under the same name cannot be selected by an old result.
                peers[0]["revision"] = "e" * 64
                peers[0]["label"] = "New device"
                get("#drill-refresh").click()
                expect(get("#drill-pcs")).to_contain_text("New device")
                get("#drill-history button").first.click()
                expect(peers_ui.first).not_to_be_checked()
                expect(get("#drill-result")).not_to_contain_text("New device")
                expect(get("#drill-run")).to_be_disabled()
                get("#drill-mode").select_option("manual")
                get("#drill-questions li").first.get_by_role(
                    "button", name=re.compile(r"^D\b")
                ).click()
                get("#drill-refresh").click()
                expect(get("#drill-refresh")).to_be_enabled()
                expect(get("#drill-questions [aria-pressed=true]")).to_have_count(1)
                get("#drill-mode").select_option("solo")
                blocks.set()
                page.evaluate(
                    "document.querySelector('#drill-run').click();document.querySelector('#drill-run').click()"
                )
                expect(get("#drill-stop")).to_be_visible()
                open_workspace(page, "chat")
                expect(get("#model-power-status")).to_contain_text("Laptop in use")
                expect(get("#model-power")).to_be_disabled()
                open_workspace(page, "security")
                get("#sec-device").click()
                get("#drill-active").click()
                expect(get("#drill-stop")).to_be_focused()
                get("#drill-stop").click()
                expect(get("#drill-result")).to_contain_text("Stopped")
                open_workspace(page, "chat")
                expect(get("#model-power-status")).not_to_contain_text("Laptop in use")
                expect(get("#model-power")).to_be_enabled()
                open_workspace(page, "security")
                get("#sec-drills").click()
                assert len(starts) == 4
                blocks.clear()
                get("#drill-forget").click()
                expect(get("#drill-history button")).to_have_count(0)
                expect(get("#drill-against")).to_have_count(0)
                expect(get("#drill-totals>div")).to_have_count(0)
                if width == 1360:
                    get("#drill-mode").select_option("manual")
                    for n in range(25):
                        case = security_drills.CASES[n % 4]
                        get("#drill-case").select_option(case.code)
                        page.evaluate(
                            """key=>{
                              document.querySelectorAll('#drill-questions li').forEach((li,i)=>{
                                li.querySelectorAll('button')['ABCD'.indexOf(key[i])].click();
                              });
                              document.querySelector('#drill-grade').click();
                            }""",
                            case.key(),
                        )
                    expect(get("#drill-totals>div")).to_have_count(1)
                    expect(get("#drill-totals")).to_contain_text("32/32")
                    expect(get("#drill-history button")).to_have_count(24)
                    expect(get("#drill-against option")).to_have_count(5)
                    get("#drill-forget").click()
                    get("#drill-mode").select_option("solo")
                    get("#drill-case").select_option("B1")
                get("#drill-run").click()
                expect(get("#drill-result")).to_contain_text("8/8")
                page.reload()
                expect(get("#home-content")).to_contain_text("Photo library")
                open_workspace(page, "security")
                get("#sec-drills").click()
                expect(get("#drill-result")).to_contain_text("8/8")
                assert len(starts) == 5
                assert not outside and not errors, (outside, errors)
                switch.assert_not_called()
                phone.assert_not_called()
            finally:
                server.shutdown()
                thread.join(3)


if __name__ == "__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch() as browser:
            for width in (1360, 768, 390, 320):
                exercise(browser, width)
                print("Verified synthetic security exercises and stale samples", width, flush=True)
