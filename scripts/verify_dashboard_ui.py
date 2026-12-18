"""Exercise the v0.7 overview and evidence workflow on a disposable library."""

import json
import re
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from verify_projects_ui import Provider

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.import_service import ImportService
from jarvis.profile import ProfileService, token
from jarvis.projects import ProjectService
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


class EvidenceProvider(Provider):
    mode = "grouped"

    def chat_stream(self, model, messages, tools=None, cancel=None):
        self.received.append(messages)
        labels = re.findall(r"\[(K[0-9a-f]{16})\]", messages[0]["content"])
        content = "Cedar: test backup recovery [" + labels[-1] + ", K0000000000000000]"
        if self.mode == "bare":
            content = "Cedar: test backup recovery according to " + labels[-1] + "."
        elif self.mode == "missing":
            content = "Cedar: test backup recovery."
        yield {"message": {"content": content}, "done": True}


def open_workspace(page, view):
    button = page.locator(f'#workspace-nav [data-view="{view}"]')
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def new_chat(page):
    button = page.locator("#new-chat")
    if not button.is_visible():
        page.locator("#menu").click()
    button.click()


def main():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        settings = Settings(
            root,
            root / "workspace",
            root / "db.sqlite3",
            "http://unused",
            "qwen3.5:4b",
            "test",
            4,
            20,
            import_watch=False,
        )
        settings.initialize()
        db, provider = Database(settings.database), EvidenceProvider()
        retriever = Retriever(db, provider, "test")
        agent = JarvisAgent(
            settings, db, provider, retriever, ToolExecutor(settings.workspace, db, retriever)
        )
        imports = ImportService(settings, db)
        path = root / "cedar.txt"
        path.write_text(
            "Cedar uses SQLite. Test backup recovery next. <img src=x onerror=alert(1)>"
        )
        batch = imports.import_path(path)
        record = imports.store.records(import_id=batch["id"])["records"][0]["id"]
        (settings.inbox / "waiting.txt").write_text("Waiting for explicit import")
        project = ProjectService(db).create("Cedar workspace")
        ProjectService(db).pin(project, record)
        ProjectService(db).item(
            project, "next_step", "Test backup recovery", record, "Test backup recovery"
        )
        ProfileService(db).update("preferred_editor", "Vim", token(None))
        imports.store.propose("preferred_editor", "Other", record, "Cedar")
        app = WebApp(agent, "synthetic-token-" * 3)
        server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1100})
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                page.locator("#shell").wait_for(state="visible")
                assert page.request.get(server.origin + "/api/dashboard").status == 403
                assert (
                    page.request.get(server.origin + "/api/project-brief?id=" + project).status
                    == 403
                )
                page.locator("#open-home").click()
                expect(page.locator("#home-content")).to_contain_text("waiting.txt")
                expect(page.locator("#home-content")).to_contain_text("names with conflicts")
                out = Path(__file__).resolve().parents[1] / "dist"
                out.mkdir(exist_ok=True)
                page.screenshot(path=str(out / "jarvis-home.png"))
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=str(out / "jarvis-home-mobile.png"))
                assert page.locator("#home-dialog").evaluate(
                    "(el)=>el.scrollWidth<=el.clientWidth+1"
                )
                page.get_by_role("button", name="Continue Cedar workspace", exact=True).click()
                expect(page.locator("#brief-dialog")).to_contain_text("Test backup recovery")
                assert not provider.received
                page.get_by_role("button", name="Start a scoped chat", exact=True).click()
                expect(page.locator("#prompt")).to_have_value(
                    "Show my project decisions and next steps"
                )
                # The default is deterministic reviewed-item readback. This suite
                # exercises generated-answer citation and historical evidence rules.
                page.locator("#prompt").fill(
                    "Help me continue this project. What should I do next?"
                )
                page.locator("#send").click()
                expect(page.locator("#messages")).to_contain_text(
                    "Cedar: test backup recovery", timeout=10000
                )
                expect(page.locator(".answer-evidence-button")).to_have_count(1)
                expect(page.locator("#messages .answer-evidence-summary")).to_contain_text(
                    "1 saved source referenced. 1 unknown source reference."
                )
                page.locator(".answer-evidence-button").click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "Personal memory snapshot"
                )
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("Vim")
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "Cited in this answer"
                )
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "Unverified citation"
                )
                assert page.locator("#answer-evidence-dialog img").count() == 0
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                fact = ProfileService(db).snapshot()["facts"][0]
                ProfileService(db).update("preferred_editor", "Emacs", fact["review_token"])
                # A summary reuses a citation label but carries a shorter excerpt.
                # The directly supplied source remains the explanation's primary snapshot.
                with db.connect() as c:
                    row = c.execute(
                        "SELECT id,sources FROM turns ORDER BY rowid DESC LIMIT 1"
                    ).fetchone()
                    sources = json.loads(row["sources"])
                    direct = next(
                        source for source in sources if source.get("title") == "cedar.txt"
                    )
                    sources.append(
                        {**direct, "text": direct["text"][:40], "available_via": "saved_summary"}
                    )
                    c.execute(
                        "UPDATE turns SET sources=? WHERE id=?", (json.dumps(sources), row["id"])
                    )
                cid = db.conversations()[0]["id"]
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("(id)=>openConversation(id)", cid)
                page.locator(".answer-evidence-button").click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text("Vim")
                expect(page.locator("#answer-evidence-dialog")).not_to_contain_text("Emacs")
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "<img src=x onerror=alert(1)>"
                )
                assert page.locator("#answer-evidence-dialog").evaluate(
                    "(el)=>el.scrollWidth<=el.clientWidth+1"
                )
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                provider.mode = "bare"
                page.locator("#prompt").fill("What is Cedar's next step? Cite the source.")
                page.locator("#send").click()
                expect(page.locator("#messages .answer-evidence-summary").last).to_contain_text(
                    "1 source ID referenced without brackets."
                )
                original = page.locator(
                    "#messages .message.assistant .message-body"
                ).last.inner_text()
                assert "[" not in original
                assert db.transcript(cid)["messages"][-1]["content"] == original
                page.locator("#messages .answer-evidence-button").last.click()
                expect(page.locator("#answer-evidence-dialog")).to_contain_text(
                    "Referenced without brackets"
                )
                page.locator("#answer-evidence-dialog").get_by_role(
                    "button", name="Close", exact=True
                ).click()
                provider.mode = "missing"
                page.locator("#prompt").fill("What is Cedar's next step?")
                page.locator("#send").click()
                expect(page.locator("#messages .answer-evidence-summary").last).to_have_text(
                    "No saved source references found in this answer."
                )
                page.reload()
                page.locator("#shell").wait_for(state="visible")
                page.evaluate("(id)=>openConversation(id)", cid)
                expect(page.locator("#messages .answer-evidence-summary")).to_have_count(3)
                expect(page.locator("#messages .answer-evidence-summary").nth(1)).to_contain_text(
                    "referenced without brackets"
                )
                expect(page.locator("#messages .answer-evidence-summary").last).to_have_text(
                    "No saved source references found in this answer."
                )
                cases = page.evaluate("""()=>{
                    const id='K1234567890abcdef', source={source_id:id,text:'Cedar'};
                    return ['Plain answer',id+' '+id,'['+id+', M0000000000000000]',
                        'prefix'+id,id+'0'].map(answer=>{
                        const r=answerEvidence({sources:[source,source]},answer);
                        return {count:r.sources.size,cited:r.cited.size,bare:r.bare.size,
                            unknown:r.unknown.length,summary:r.summary};
                    });
                }""")
                assert cases[0]["summary"] == "No saved source references found in this answer."
                assert cases[1]["count"] == 1 and cases[1]["bare"] == 1
                assert cases[2]["cited"] == 2 and cases[2]["unknown"] == 1
                assert cases[3]["bare"] == 0
                assert cases[4]["unknown"] == 1  # Never match a known ID by prefix.
                assert (
                    page.evaluate("()=>answerEvidence({sources:[]},'Plain answer').summary")
                    == "No source snapshots saved for this turn."
                )
                assert page.locator("#messages").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                page.screenshot(path=str(out / "jarvis-evidence-mobile.png"))
                page.set_viewport_size({"width": 1440, "height": 1100})
                page.screenshot(path=str(out / "jarvis-evidence-desktop.png"))
                browser.close()
            assert not errors, errors
            report = {
                "synthetic_data_only": True,
                "overview": True,
                "desktop_and_mobile": True,
                "project_brief_without_model": True,
                "scoped_chat": True,
                "per_answer_evidence": True,
                "historical_memory_snapshot": True,
                "direct_snapshot_preserved": True,
                "auth_guard": True,
                "source_escaping": True,
                "inline_evidence_status": True,
                "bare_reference_without_answer_rewrite": True,
                "missing_citations_visible_after_reload": True,
                "reference_boundaries_and_deduplication": True,
                "javascript_errors": errors,
            }
            (out / "dashboard-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
            print(json.dumps(report))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    main()
