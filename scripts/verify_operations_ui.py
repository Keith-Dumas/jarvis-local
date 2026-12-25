"""Runtime, models, recovery and job controls on a disposable offline library."""

import copy
import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import open_section, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.model_controls import save_policy
from jarvis.model_tiers import TIERS
from jarvis.operations import RecoveryService
from jarvis.retrieval import Retriever
from jarvis.streaming import Cancelled
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp

GIB = 1024**3
UNSAFE = '<img src=x onerror=alert("unsafe")>'


class Provider:
    def __init__(self):
        self.calls = []

    def models(self):
        return [profile["model"] for profile in TIERS.values()]

    def running_models(self, timeout=1):
        return []

    def embed(self, *_args):
        raise AssertionError("No indexing is authorized by a UI observation")

    def chat_stream(self, *_args, **_kwargs):
        self.calls.append("unexpected")
        raise AssertionError("This browser check must not run inference")


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "real_library_access": False,
        "model_inference": False,
        "checks": {},
        "reflow": [],
        "javascript_errors": [],
    }
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            TIERS["fast"]["model"],
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), Provider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        app = WebApp(agent, "synthetic-operations-token-" * 3)
        queued = app.background.enqueue("memory", {"query": "Cedar " + UNSAFE})
        interrupted = app.background.enqueue("embed", {"filters": {"platform": "github"}})
        with db.connect() as c:
            c.execute(
                "UPDATE background_jobs SET status='paused',error=?,progress=? WHERE id=?",
                (
                    "Interrupted by shutdown; resume when ready",
                    json.dumps({"completed": 7}),
                    interrupted,
                ),
            )
        memory = {
            "state": "observed",
            "total_gib": 31.2,
            "available_gib": 20.0,
            "total_bytes": int(31.2 * GIB),
            "available_bytes": 20 * GIB,
        }
        runtime = {
            "observed_at": "2026-10-23T12:00:00+00:00",
            "hardware_baseline": {"ram_gb": 32, "vram_gb": 6, "gpu_vendor": "NVIDIA"},
            "iphone_usb": {"state": "observed", "links_mbps": [10000]},
            "memory": memory,
            "gpu": {
                "state": "observed",
                "devices": [
                    {
                        "name": "Synthetic RTX " + UNSAFE,
                        "total_vram_bytes": 6 * GIB,
                        "used_vram_bytes": GIB,
                    }
                ],
            },
            "runners": {
                "state": "observed",
                "items": [
                    {
                        "name": "Synthetic loaded " + UNSAFE,
                        "size_bytes": 12 * GIB,
                        "size_vram_bytes": 5 * GIB,
                        "context_tokens": 4096,
                        "expires_at": "Synthetic expiry",
                    }
                ],
            },
            "service": {"active_chat": False, "worker_running": False, "waiting": None},
            "health": {"warnings": [], "storage": [{"label": "Data", "free_bytes": 100 * GIB}]},
            "limits": {"readiness_wait_seconds": 25},
        }
        # Queue/control testing intentionally leaves the worker stopped. Nothing
        # can run between rendering a fixture job and clicking its control.
        with patch.object(app.background, "start", return_value=None):
            server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        page = None
        try:
            with (
                patch("jarvis.model_controls.memory_snapshot", return_value=memory),
                sync_playwright() as playwright,
            ):
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                page.route("**/api/runtime", lambda route: route.fulfill(json=runtime))
                page.goto(server.origin + "/#token=" + app.token)
                expect(page.locator("#shell")).to_be_visible()
                large = dict(
                    name="jarvis-qwen4-abliterated:latest",
                    context_tokens=262144,
                    idle_seconds_left=176,
                    same_chat_only=True,
                )
                page.route(
                    "**/api/model-state",
                    lambda route: route.fulfill(json=dict(idle=large, default_model=large["name"])),
                )
                runtime["idle_qwen4"] = large
                open_workspace(page, "chat")
                page.locator("#prompt").fill("Unsent synthetic chat draft")
                expect(page.locator("#model-power-status")).to_contain_text("same chat only")
                expect(page.locator("#model-power-status")).to_contain_text("176 s left")
                expect(page.locator("#model-power")).to_have_text("Unload")
                page.unroute("**/api/model-state")
                open_workspace(page, "settings")
                expect(page.locator("#runtime-content")).to_contain_text("31.2 GiB")
                expect(page.locator("#runtime-content")).to_contain_text("32 GB RAM")
                expect(page.locator("#runtime-content")).to_contain_text("Connected · 10 Gbps")
                expect(page.locator("#runtime-content")).to_contain_text(
                    "Run a model in Settings → iPhone"
                )
                expect(page.locator("#runtime-content")).to_contain_text("6 GB NVIDIA VRAM")
                expect(page.locator("#runtime-runners")).to_contain_text(UNSAFE)
                expect(page.locator("#runtime-runners")).to_contain_text("same chat only")
                runtime.pop("idle_qwen4")
                report["checks"]["large_chat_lease_visible"] = True
                assert page.locator("#runtime-content img").count() == 0
                assert page.locator("dialog#models-dialog").count() == 0
                assert not provider.calls
                report["checks"]["observed_resources_not_installed_or_loading_claims"] = True

                # An older resource response must not replace a more recent one.
                page.unroute("**/api/runtime")
                held = []
                newer = copy.deepcopy(runtime)
                newer["gpu"]["devices"][0]["name"] = "NEWEST RESOURCE CHECK"

                def runtime_race(route):
                    if not held:
                        held.append(route)
                    else:
                        route.fulfill(json=newer)

                page.route("**/api/runtime", runtime_race)
                page.locator("#refresh-runtime").click()
                page.wait_for_function(
                    "document.querySelector('#runtime-notice').textContent.includes('Checking')"
                )
                page.locator("#refresh-runtime").click()
                expect(page.locator("#runtime-content")).to_contain_text("NEWEST RESOURCE CHECK")
                held[0].fulfill(json=runtime)
                expect(page.locator("#runtime-content")).to_contain_text("NEWEST RESOURCE CHECK")
                page.unroute("**/api/runtime")
                unavailable = copy.deepcopy(runtime)
                unavailable["gpu"] = {
                    "state": "unavailable",
                    "devices": [],
                    "error": "Synthetic GPU unavailable " + UNSAFE,
                }
                unavailable["runners"] = {
                    "state": "unavailable",
                    "items": [],
                    "error": "Synthetic runner unavailable",
                }
                page.route("**/api/runtime", lambda route: route.fulfill(json=unavailable))
                page.locator("#refresh-runtime").click()
                expect(page.locator("#runtime-content")).to_contain_text(
                    "GPU observation unavailable"
                )
                expect(page.locator("#runtime-runners")).to_contain_text(
                    "Runner status unavailable"
                )
                expect(page.locator("#runtime-runners")).not_to_contain_text("Synthetic loaded")
                page.unroute("**/api/runtime")
                page.route(
                    "**/api/runtime",
                    lambda route: route.fulfill(
                        status=503, json={"error": "Synthetic offline status"}
                    ),
                )
                page.locator("#refresh-runtime").click()
                expect(page.locator("#runtime-notice")).to_contain_text(
                    "Earlier observations may be stale"
                )
                report["checks"]["runtime_stale_responses_unknown_and_offline"] = True

                open_section(page, "settings", "models")
                expect(page.locator("#model-policy")).to_have_value("classic")
                page.locator("#model-policy").select_option("balanced")
                page.locator("#refresh-model-controls").click()
                expect(page.locator("#model-policy")).to_have_value("balanced")
                open_workspace(page, "home")
                open_workspace(page, "settings")
                expect(page.locator("#model-policy")).to_have_value("balanced")
                save_policy(db, "fast")
                page.locator("#refresh-model-controls").click()
                expect(page.locator("#model-preference-result")).to_contain_text(
                    "changed elsewhere"
                )
                expect(page.locator("#model-policy")).to_have_value("balanced")
                page.get_by_role("button", name="Cancel policy edits", exact=True).click()
                expect(page.locator("#model-policy")).to_have_value("fast")
                page.locator("#model-policy").select_option("classic")
                page.get_by_role("button", name="Save default", exact=True).click()
                expect(page.locator("#model-preference-result")).to_contain_text("Saved")
                expect(
                    page.get_by_role("button", name="Use Heavy for this chat", exact=True)
                ).to_be_disabled()
                expect(page.locator("#model-profiles")).to_contain_text(
                    "exceeds the observed physical RAM"
                )

                # Failed policy writes keep the chosen value editable for retry.
                def fail_policy_save(route):
                    if route.request.method == "POST":
                        route.fulfill(status=503, json={"error": "Synthetic policy save failure"})
                    else:
                        route.continue_()

                page.route("**/api/model-settings", fail_policy_save)
                page.locator("#model-policy").select_option("balanced")
                page.get_by_role("button", name="Save default", exact=True).click()
                expect(page.locator("#model-preference-result")).to_contain_text(
                    "Synthetic policy save failure"
                )
                expect(page.locator("#model-policy")).to_have_value("balanced")
                expect(page.locator("#model-policy")).to_be_enabled()
                page.unroute("**/api/model-settings")
                page.get_by_role("button", name="Cancel policy edits", exact=True).click()
                expect(page.locator("#model-policy")).to_have_value("classic")
                report["checks"]["failed_model_policy_save_retains_editable_draft"] = True

                # A GET started before an explicit save cannot undo that save.
                previous_policy = page.request.get(
                    server.origin + "/api/model-settings",
                    headers={"Authorization": "Bearer " + app.token},
                ).json()
                held_policy = []

                def hold_older_policy(route):
                    if route.request.method == "GET" and not held_policy:
                        held_policy.append(route)
                    else:
                        route.continue_()

                page.route("**/api/model-settings", hold_older_policy)
                page.locator("#refresh-model-controls").click()
                expect(page.locator("#model-controls-notice")).to_contain_text("Checking")
                assert len(held_policy) == 1
                page.locator("#model-policy").select_option("balanced")
                page.get_by_role("button", name="Save default", exact=True).click()
                expect(page.locator("#model-preference-result")).to_contain_text("Saved")
                expect(page.locator("#model-controls-notice")).to_contain_text(
                    "Availability checked"
                )
                held_policy[0].fulfill(json=previous_policy)
                expect(page.locator("#model-policy")).to_have_value("balanced")
                expect(page.locator("#model option").first).to_have_text("Auto · Balanced")
                page.unroute("**/api/model-settings")
                page.locator("#model-policy").select_option("classic")
                page.get_by_role("button", name="Save default", exact=True).click()
                expect(page.locator("#model-preference-result")).to_contain_text("Saved")
                report["checks"]["older_model_status_cannot_undo_saved_policy"] = True

                page.get_by_role("button", name="Use Fast for this chat", exact=True).click()
                expect(page.locator("#view-label")).to_have_text("Chat")
                expect(page.locator("#prompt")).to_have_value("Unsent synthetic chat draft")
                expect(page.locator("#model")).to_have_value(TIERS["fast"]["model"])
                assert not provider.calls
                report["checks"][
                    "canonical_models_draft_refresh_navigation_cancel_and_manual_selection"
                ] = True

                open_workspace(page, "settings")
                open_section(page, "settings", "recovery")
                expect(page.locator("#backup-plan")).to_contain_text("Database checkpoint")
                expect(page.locator("#backup-plan")).to_contain_text("Original import files")
                page.locator("#backup-mode").select_option("library")
                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#backup-mode")).to_have_value("library")
                expect(page.locator("#backup-plan")).to_contain_text(
                    "retained original import files"
                )
                with db.connect() as c:
                    assert (
                        c.execute(
                            "SELECT count(*) FROM background_jobs WHERE kind='backup'"
                        ).fetchone()[0]
                        == 0
                    )
                page.locator("#start-backup").click()
                expect(page.locator("#recovery-jobs")).to_contain_text("Backup · queued")
                with db.connect() as c:
                    rows = c.execute(
                        "SELECT id,scope FROM background_jobs WHERE kind='backup'"
                    ).fetchall()
                assert len(rows) == 1 and json.loads(rows[0]["scope"]) == {"mode": "library"}
                backup_id = rows[0]["id"]
                backup_card = page.locator(f'#recovery-jobs [data-job-id="{backup_id}"]')
                backup_card.get_by_role("button", name="cancel", exact=True).click()
                expect(page.locator("#recovery-jobs")).to_contain_text("Backup · cancelled")
                assert not (root / "backups").exists()
                expect(page.locator("#recovery-restore")).to_contain_text("new, unused directory")
                report["checks"][
                    "backup_plan_explicit_start_mode_preservation_cancel_no_restore_ui"
                ] = True

                # A failed plan refresh disables starting from an old estimate.
                page.route(
                    "**/api/recovery/state",
                    lambda route: route.fulfill(
                        status=503, json={"error": "Synthetic backup storage unavailable"}
                    ),
                )
                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#recovery-notice")).to_contain_text("could not be refreshed")
                expect(page.locator("#start-backup")).to_be_disabled()
                expect(page.locator("#backup-mode")).to_have_value("library")
                page.unroute("**/api/recovery/state")
                report["checks"]["failed_plan_disables_start_preserves_selection"] = True

                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#start-backup")).to_be_enabled()
                previous_plan = page.request.get(
                    server.origin + "/api/recovery/state",
                    headers={"Authorization": "Bearer " + app.token},
                ).json()
                newer_plan = copy.deepcopy(previous_plan)
                newer_plan["backup_root"] = "Synthetic newest backup destination"
                held_plan = []

                def recovery_race(route):
                    if not held_plan:
                        held_plan.append(route)
                    else:
                        route.fulfill(json=newer_plan)

                page.route("**/api/recovery/state", recovery_race)
                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#recovery-notice")).to_contain_text("Checking")
                assert len(held_plan) == 1
                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#backup-plan")).to_contain_text(newer_plan["backup_root"])
                held_plan[0].fulfill(json=previous_plan)
                expect(page.locator("#backup-plan")).to_contain_text(newer_plan["backup_root"])
                expect(page.locator("#backup-mode")).to_have_value("library")
                page.unroute("**/api/recovery/state")
                report["checks"]["older_recovery_status_cannot_replace_newer_plan"] = True

                page.route(
                    "**/api/recovery/backup",
                    lambda route: route.fulfill(
                        status=503, json={"error": "Synthetic backup queue failure"}
                    ),
                )
                page.locator("#start-backup").click()
                expect(page.locator("#recovery-notice")).to_contain_text(
                    "Synthetic backup queue failure"
                )
                expect(page.locator("#backup-mode")).to_have_value("library")
                expect(page.locator("#start-backup")).to_be_enabled()
                page.unroute("**/api/recovery/backup")
                with db.connect() as c:
                    assert (
                        c.execute(
                            "SELECT count(*) FROM background_jobs WHERE kind='backup'"
                        ).fetchone()[0]
                        == 1
                    )
                # Read-only history distinguishes completed and incomplete copies.
                complete = root / "backups" / ("database-" + "a" * 32)
                completed_job = {
                    "id": "a" * 32,
                    "scope": {"mode": "database"},
                    "options": {"cooldown": 1},
                    "progress": {},
                }
                RecoveryService(settings, db).execute(
                    completed_job,
                    threading.Event(),
                    lambda **changes: completed_job["progress"].update(changes),
                )
                assert (complete / "manifest.json").is_file()
                (root / "backups" / (".partial-library-" + "b" * 32)).mkdir()
                page.locator("#refresh-backup-plan").click()
                expect(page.locator("#recovery-history")).to_contain_text("Verified when created")
                expect(page.locator("#recovery-history")).to_contain_text("Unverified copy")
                assert page.locator("#recovery-history button").count() == 0
                assert page.locator("#recovery-restore button").count() == 0
                report["checks"]["failed_backup_start_and_verified_vs_incomplete_history"] = True

                open_workspace(page, "activity")
                expect(page.locator("#background-jobs")).to_contain_text("Interrupted by shutdown")
                expect(page.locator("#background-jobs")).to_contain_text(UNSAFE)
                assert page.locator("#background-jobs img").count() == 0
                page.locator("#job-kind-filter").select_option("embed")
                expect(page.locator("#background-jobs [data-job-id]")).to_have_count(1)
                card = page.locator(f'#background-jobs [data-job-id="{interrupted}"]')
                card.get_by_role("button", name="resume", exact=True).click()
                expect(card).to_contain_text("queued")
                card.get_by_role("button", name="pause", exact=True).click()
                expect(card).to_contain_text("paused")
                page.locator("#job-status-filter").select_option("finished")
                expect(page.locator("#background-jobs")).to_contain_text("No returned jobs match")
                page.locator("#job-kind-filter").select_option("backup")
                expect(page.locator("#background-jobs [data-job-id]")).to_have_count(1)
                assert page.locator("#background-jobs button").count() == 0
                page.locator("#job-status-filter").select_option("active")
                page.locator("#job-kind-filter").select_option("memory")
                page.get_by_role("button", name="Refresh jobs", exact=True).click()
                expect(page.locator("#job-kind-filter")).to_have_value("memory")
                expect(page.locator("#background-jobs")).to_contain_text(queued)
                report["checks"]["bounded_scoped_jobs_valid_controls_interruption_and_filters"] = (
                    True
                )

                # Emit a real event stream but stop before context, turns or inference.
                waiting_started = threading.Event()

                def wait_until_cancel(_provider, cancel, emit, **_selection):
                    emit(
                        {
                            "type": "waiting",
                            "phase": "model_readiness",
                            "state": "waiting",
                            "reason": "Synthetic runner RAM allocation is still present",
                            "elapsed_seconds": 0,
                            "timeout_seconds": 25,
                            "requested_model": TIERS["fast"]["model"],
                        }
                    )
                    waiting_started.set()
                    if not cancel.wait(10):
                        raise AssertionError("Browser did not stop the waiting request")
                    raise Cancelled("Turn cancelled while waiting for model resources")

                open_workspace(page, "chat")
                page.locator("#prompt").fill("Synthetic readiness cancellation")
                with patch("jarvis.agent.choose_route", side_effect=wait_until_cancel):
                    page.locator("#send").click()
                    expect(page.locator("#notice")).to_contain_text("Waiting for model resources")
                    assert waiting_started.is_set()
                    expect(page.locator("#stop")).to_be_visible()
                    expect(page.locator("#approval")).not_to_be_visible()
                    page.locator("#stop").click()
                    expect(page.locator("#send")).to_be_enabled()
                    expect(page.locator("#prompt")).to_have_value(
                        "Synthetic readiness cancellation"
                    )
                with db.connect() as c:
                    assert c.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
                    assert c.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
                assert not provider.calls
                report["checks"]["waiting_stop_before_turn_restores_prompt_without_inference"] = (
                    True
                )

                # Each inline Settings section remains keyboard reachable and reflows.
                page.unroute("**/api/runtime")
                page.route("**/api/runtime", lambda route: route.fulfill(json=runtime))
                open_workspace(page, "settings")
                for theme in ("dark", "light"):
                    if page.locator("html").get_attribute("data-theme") != theme:
                        page.locator("#theme-toggle").click()
                    expect(page.locator("html")).to_have_attribute("data-theme", theme)
                    for width, height in [(1440, 1000), (900, 1000), (390, 844), (320, 740)]:
                        page.set_viewport_size({"width": width, "height": height})
                        for section in ("runtime", "models", "recovery"):
                            open_section(page, "settings", section)
                            expect(page.locator(f"#settings-section-{section}")).to_be_visible()
                            assert page.locator("#workspace-view").evaluate(
                                "el=>el.scrollWidth<=el.clientWidth+1"
                            )
                            assert page.locator("body").evaluate("el=>el.scrollWidth<=innerWidth+1")
                            report["reflow"].append(
                                {
                                    "theme": theme,
                                    "width": width,
                                    "section": section,
                                    "no_horizontal_overflow": True,
                                }
                            )
                        page.locator("#settings-tab-runtime").focus()
                        page.keyboard.press("ArrowRight")
                        expect(page.locator("#settings-tab-models")).to_be_focused()
                        expect(page.locator("#settings-tab-models")).to_have_attribute(
                            "aria-selected", "true"
                        )
                        page.keyboard.press("End")
                        expect(page.locator("#settings-tab-recovery")).to_be_focused()
                    page.set_viewport_size({"width": 1440, "height": 1000})
                    open_section(page, "settings", "runtime")
                    expect(page.locator("#runtime-content")).to_contain_text("System RAM")
                    expect(page.locator("#runtime-notice")).to_contain_text("Observed")
                    page.screenshot(path=str(output / f"jarvis-runtime-{theme}.png"))
                    page.set_viewport_size({"width": 390, "height": 844})
                    open_section(page, "settings", "recovery")
                    expect(page.locator("#recovery-notice")).to_contain_text("Backup plan checked")
                    page.screenshot(path=str(output / f"jarvis-recovery-mobile-{theme}.png"))
                report["checks"]["keyboard_tabs_four_widths_both_themes"] = True
                browser.close()
            assert not report["javascript_errors"], report["javascript_errors"]
            (output / "operations-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        except BaseException:
            if page is not None:
                try:
                    page.screenshot(path=str(output / "operations-browser-failure.png"))
                except Exception:
                    pass
            raise
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
