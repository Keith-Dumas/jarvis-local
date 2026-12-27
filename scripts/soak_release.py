"""Finite persistent browser/server soak using only a disposable synthetic library.

The two-hour release acceptance uses --seconds 7200. Short runs are development
smoke checks and are labelled as such, never as the full acceptance result.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_shell_ui import Provider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def local_sockets_only(event, args):
    """Keep the standalone synthetic run on loopback, including DNS."""
    if event not in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        return
    address = args[0] if event == "socket.getaddrinfo" else args[1]
    if event != "socket.getaddrinfo" and not isinstance(address, tuple):
        return  # local Unix socket
    host = address[0] if isinstance(address, tuple) else address
    if host not in (None, "localhost", "::1", "127.0.0.1"):
        raise PermissionError("External network access is disabled in the synthetic soak")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=7200)
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--report", type=Path, default=Path("dist/v100-soak.json"))
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O to keep assertions active.")
    if args.seconds < 1 or not 1 <= args.interval <= 60:
        parser.error("seconds must be positive; interval must be 1–60 seconds")
    source_root = Path(__file__).resolve().parents[1]

    def source_hashes():
        return {
            str(path.relative_to(source_root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((source_root / "src/jarvis").rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        }

    report = {
        "synthetic_data_only": True,
        "real_library_access": False,
        "real_model_access": False,
        "target_seconds": args.seconds,
        "interval_seconds": args.interval,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "source_sha256_at_start": source_hashes(),
        "cycles": [],
        "restarts": 0,
        "javascript_errors": [],
        "passed": False,
        "full_two_hour_acceptance": False,
    }
    args.report.parent.mkdir(exist_ok=True, parents=True)

    def save():
        temporary = args.report.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, indent=2) + "\n")
        temporary.replace(args.report)

    with tempfile.TemporaryDirectory(prefix="jarvis-soak-") as directory:
        root = Path(directory)
        settings = Settings(
            root,
            root / "workspace",
            root / "jarvis.sqlite3",
            "http://unused",
            "qwen3.5:4b",
            "synthetic",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        provider = Provider()
        db = Database(settings.database)
        retriever = Retriever(db, provider, "synthetic")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        imports = ImportService(settings, db)
        source = root / "cedar.txt"
        quote = "Cedar uses SQLite. Review evidence before saving personal facts."
        source.write_text(quote)
        batch = imports.import_path(source)
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        imports.store.propose("projects.cedar", "Review Cedar evidence", record, quote)
        db.upsert_memory("preferred_editor", "Vim", "synthetic_soak")
        app, server, thread = None, None, None

        def start(port=0):
            nonlocal app, server, thread
            app = WebApp(agent, "synthetic-finite-soak-token-" * 3)
            server = LocalServer(("127.0.0.1", port), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

        def stop():
            if server:
                server.shutdown()
                server.server_close()
                thread.join(5)
                assert not thread.is_alive(), "Server ownership did not stop"

        stage = "start"
        began = time.monotonic()
        start()
        rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        baseline_threads = threading.active_count()
        try:
            with (
                patch(
                    "jarvis.runtime.gpu_snapshot",
                    return_value={"state": "unavailable", "devices": []},
                ),
                sync_playwright() as playwright,
            ):
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(10000)
                page.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(server.origin + "/")
                        else route.abort()
                    ),
                )
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                expect(page.locator("#shell")).to_be_visible()
                page.wait_for_function("()=>workspaceReady")

                def navigate(view):
                    target = page.locator(f'#workspace-nav button[data-view="{view}"]')
                    if not target.is_visible():
                        page.locator("#workspace-more").click()
                    target.click()
                    expect(page.locator("#view-label")).to_have_text(view.title())

                def idle():
                    expect(page.locator("#send")).to_be_enabled()
                    deadline = time.monotonic() + 5
                    while app.active and time.monotonic() < deadline:
                        page.wait_for_timeout(10)
                    assert app.active is None, "Chat owner did not release"
                    assert not app.approvals.pending, "Approval owner did not release"

                number = 0
                while True:
                    number += 1
                    cycle_start = time.monotonic()
                    stage = f"cycle_{number}"
                    navigate("memory")
                    page.locator("#memory-tab-approved").click()
                    draft = f"Unsubmitted synthetic review draft {number}"
                    page.locator("#memory-key").fill("preferences.soak_draft")
                    page.locator("#memory-value").fill(draft)
                    navigate("chat")
                    # Cycle labels are present on every receipt. Keep them out of
                    # the query so they cannot crowd SQLite out of the top five.
                    page.locator("#prompt").fill(
                        f"Tell me about Cedar SQLite notes (request {number})"
                    )
                    expect(page.locator("#chat-web-preview")).to_be_hidden()
                    page.locator("#send").click()
                    idle()
                    answer = page.locator(".answer-evidence-button").last
                    expect(answer).to_be_visible()
                    answer.click()
                    expect(page.locator("#answer-evidence-dialog")).to_contain_text("cedar.txt")
                    expect(page.locator("#answer-evidence-dialog")).to_contain_text(quote)
                    page.locator("#answer-evidence-dialog").get_by_role(
                        "button", name="Close", exact=True
                    ).click()

                    # Attempt navigation during generation: the current contract
                    # keeps Chat visible so Stop/approval cannot lose their owner.
                    page.locator("#prompt").fill("Synthetic slow response")
                    page.locator("#send").click()
                    expect(page.locator("#stop")).to_be_visible()
                    page.locator('#workspace-nav button[data-view="activity"]').click()
                    expect(page.locator("#view-label")).to_have_text("Chat")
                    expect(page.locator("#notice")).to_contain_text("Finish or stop")
                    page.locator("#stop").click()
                    idle()
                    navigate("memory")
                    page.locator("#memory-tab-approved").click()
                    expect(page.locator("#memory-value")).to_have_value(draft)
                    navigate("chat")
                    with db.connect() as connection:
                        assert (
                            connection.execute(
                                "SELECT count(*) FROM turns WHERE status='running'"
                            ).fetchone()[0]
                            == 0
                        )

                    if number % 3 == 0:
                        file = root / f"cycle-{number}.txt"
                        file.write_text(
                            f"Synthetic imported receipt cycle {number}. Cedar retains source evidence."
                        )
                        imported = imports.import_path(file)
                        assert imported["status"] == "complete"
                        ident = app.background.enqueue("verify", {})
                        deadline = time.monotonic() + 15
                        while time.monotonic() < deadline:
                            job = next(j for j in app.background.list() if j["id"] == ident)
                            if job["status"] in {"complete", "error", "cancelled"}:
                                break
                            page.wait_for_timeout(20)
                        assert job["status"] == "complete", (
                            "Synthetic verification job did not complete"
                        )

                    if number == 1:
                        page.locator("#prompt").fill("Write the synthetic shell note")
                        page.locator("#send").click()
                        expect(page.locator("#approval")).to_be_visible()
                        page.locator('#workspace-nav button[data-view="activity"]').click()
                        expect(page.locator("#view-label")).to_have_text("Chat")
                        expect(page.locator("#approval")).to_be_visible()
                        page.locator("#deny").click()
                        idle()
                        assert not (settings.workspace / "shell-approved.txt").exists()

                    if number % 6 == 0:
                        ident = app.background.enqueue("backup", {"mode": "library"})
                        deadline = time.monotonic() + 15
                        while time.monotonic() < deadline:
                            job = next(j for j in app.background.list() if j["id"] == ident)
                            if job["status"] in {"complete", "error", "cancelled"}:
                                break
                            page.wait_for_timeout(20)
                        assert job["status"] == "complete", "Synthetic backup did not complete"
                        assert job["progress"]["verified"] is True

                    navigate("settings")
                    page.locator("#settings-tab-runtime").click()
                    expect(page.locator("#runtime-notice")).to_contain_text("Observed")
                    navigate("memory")
                    page.locator("#memory-tab-approved").click()
                    expect(page.locator("#memory-value")).to_have_value(draft)
                    assert len(db.list_memories()) == 1
                    assert imports.store.proposals()[0]["status"] == "pending"
                    if number % 15 == 0:
                        port = server.server_port
                        stop()
                        start(port)
                        page.reload()
                        page.wait_for_function("()=>workspaceReady")
                        report["restarts"] += 1
                    assert not report["javascript_errors"], report["javascript_errors"]
                    assert threading.active_count() <= baseline_threads + 25, (
                        "Unbounded thread growth"
                    )
                    elapsed = time.monotonic() - began
                    report["cycles"].append(
                        {
                            "number": number,
                            "elapsed_seconds": round(elapsed, 2),
                            "duration_seconds": round(time.monotonic() - cycle_start, 2),
                            "passed": True,
                            "threads": threading.active_count(),
                            "provider_calls": len(provider.calls),
                        }
                    )
                    report["elapsed_seconds"] = round(elapsed, 2)
                    save()
                    print(
                        json.dumps(
                            {"cycle": number, "elapsed_seconds": round(elapsed), "passed": True}
                        ),
                        flush=True,
                    )
                    if elapsed >= args.seconds:
                        break
                    remaining = min(
                        args.interval - (time.monotonic() - cycle_start), args.seconds - elapsed
                    )
                    if remaining > 0:
                        page.wait_for_timeout(remaining * 1000)
                with db.connect() as connection:
                    assert connection.execute("PRAGMA quick_check").fetchall()[0][0] == "ok"
                    assert not connection.execute("PRAGMA foreign_key_check").fetchall()
                    report["turns"] = connection.execute("SELECT count(*) FROM turns").fetchone()[0]
                    report["conversations"] = connection.execute(
                        "SELECT count(*) FROM conversations"
                    ).fetchone()[0]
                    report["jobs"] = connection.execute(
                        "SELECT count(*) FROM background_jobs"
                    ).fetchone()[0]
                stage = "browser shutdown"
                browser.close()
            stage = "server shutdown"
            stop()
            stage = "source integrity"
            report["source_sha256_at_finish"] = source_hashes()
            report["source_unchanged"] = (
                report["source_sha256_at_start"] == report["source_sha256_at_finish"]
            )
            if not report["source_unchanged"]:
                raise RuntimeError("Source changed during this run. Repeat on a stable checkout.")
            report["elapsed_seconds"] = round(elapsed, 2)
            report["max_rss_kib_before"] = rss_before
            report["max_rss_kib_after"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            report["passed"] = True
            report["full_two_hour_acceptance"] = elapsed >= 7200
        except BaseException as exc:
            report["failed_stage"] = stage
            report["error"] = str(exc)
            report["elapsed_seconds"] = round(time.monotonic() - began, 2)
            if stage != "server shutdown" and thread and thread.is_alive():
                stop()
            raise
        finally:
            report["finished_utc"] = datetime.now(timezone.utc).isoformat()
            save()


if __name__ == "__main__":
    sys.addaudithook(local_sockets_only)
    main()
