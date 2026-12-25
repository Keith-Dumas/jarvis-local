"""Focused contrast, text enlargement and reduced-motion checks on fake data.

These are explicit browser observations, not a WCAG conformance certification.
Text enlargement doubles each computed font size and line height after loading
a view. It stresses fixed-pixel layouts without claiming native browser zoom.
"""

import json
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from verify_operations_ui import Provider
from verify_projects_ui import open_section, open_workspace

from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.database import Database
from jarvis.model_tiers import TIERS
from jarvis.retrieval import Retriever
from jarvis.tools import ToolExecutor
from jarvis.web import LocalServer, WebApp


def luminance(hex_color):
    channels = [int(hex_color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    ]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def main():
    output = Path(__file__).resolve().parents[1] / "dist"
    output.mkdir(exist_ok=True)
    report = {
        "synthetic_data_only": True,
        "real_library_access": False,
        "model_inference": False,
        "certifies_wcag_conformance": False,
        "text_enlargement_method": "Computed font sizes and line heights doubled; native browser text-zoom behavior not certified",
        "contrast_method": "WCAG relative-luminance formula applied to observed opaque CSS palette tokens; disabled states and all transient overlays not certified",
        "contrast": [],
        "text_enlargement": [],
        "reduced_motion": [],
        "keyboard_focus": [],
        "enlarged_recovery_controls": [],
        "javascript_errors": [],
    }
    with tempfile.TemporaryDirectory(
        prefix="synthetic-accessibility-long-path-fixture-"
    ) as directory:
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
        app = WebApp(agent, "synthetic-accessibility-token-" * 3)
        memory = {
            "state": "observed",
            "total_gib": 31.2,
            "available_gib": 20.0,
            "total_bytes": int(31.2 * 1024**3),
            "available_bytes": 20 * 1024**3,
        }
        with patch.object(app.background, "start", return_value=None):
            server = LocalServer(("127.0.0.1", 0), app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                patch("jarvis.model_controls.memory_snapshot", return_value=memory),
                patch(
                    "jarvis.runtime.gpu_snapshot",
                    return_value={
                        "state": "unavailable",
                        "devices": [],
                        "error": "Synthetic offline GPU observation",
                    },
                ),
                sync_playwright() as playwright,
            ):
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(
                    viewport={"width": 1440, "height": 1000}, reduced_motion="reduce"
                )
                page.on("pageerror", lambda error: report["javascript_errors"].append(str(error)))
                page.goto(server.origin + "/#token=" + app.token)
                expect(page.locator("#shell")).to_be_visible()
                page.wait_for_function("()=>workspaceReady")
                for theme in ("dark", "light"):
                    if page.locator("html").get_attribute("data-theme") != theme:
                        page.locator("#theme-toggle").click()
                    tokens = page.evaluate(
                        """()=>{const css=getComputedStyle(document.documentElement);return Object.fromEntries(['bg','panel','card','text','muted','accent','accent-ink','accent-hover','attention','error','info','selected','input-line'].map(key=>[key,css.getPropertyValue('--'+key).trim()]));}"""
                    )
                    pairs = [
                        (foreground, background, 4.5)
                        for foreground in ("text", "muted", "accent", "attention", "error", "info")
                        for background in ("bg", "panel", "card")
                    ]
                    pairs.extend(
                        [
                            ("accent", "selected", 4.5),
                            ("accent-ink", "accent", 4.5),
                            ("accent-ink", "accent-hover", 4.5),
                        ]
                    )
                    # Inputs use --bg for their own fill. Do not pretend every
                    # abstract token pair is an observed component state.
                    pairs.append(("input-line", "bg", 3.0))
                    pairs.extend(
                        ("accent", background, 3.0) for background in ("bg", "panel", "card")
                    )
                    for foreground, background, minimum in pairs:
                        darker, lighter = sorted(
                            (luminance(tokens[foreground]), luminance(tokens[background]))
                        )
                        ratio = (lighter + 0.05) / (darker + 0.05)
                        report["contrast"].append(
                            {
                                "theme": theme,
                                "foreground": foreground,
                                "background": background,
                                "ratio": round(ratio, 3),
                                "minimum": minimum,
                                "passed": ratio >= minimum,
                            }
                        )
                        assert ratio >= minimum, report["contrast"][-1]

                    page.set_viewport_size({"width": 1440, "height": 1000})
                    open_workspace(page, "settings")
                    open_section(page, "settings", "runtime")
                    expect(page.locator("#runtime-notice")).to_contain_text("Observed")
                    page.locator("#settings-tab-runtime").focus()
                    page.keyboard.press("ArrowRight")
                    expect(page.locator("#settings-tab-models")).to_be_focused()
                    focus = page.locator("#settings-tab-models").evaluate(
                        "el=>{const css=getComputedStyle(el);return {style:css.outlineStyle,width:css.outlineWidth,color:css.outlineColor,focusVisible:el.matches(':focus-visible')};}"
                    )
                    assert (
                        focus["focusVisible"]
                        and focus["style"] == "solid"
                        and float(focus["width"].removesuffix("px")) >= 2
                    )
                    report["keyboard_focus"].append({"theme": theme, **focus})
                    motion = page.locator("#settings-tab-models").evaluate(
                        "el=>{const css=getComputedStyle(el);return {transition:css.transitionDuration,animation:css.animationName,scroll:css.scrollBehavior,media:matchMedia('(prefers-reduced-motion:reduce)').matches};}"
                    )
                    assert motion == {
                        "transition": "0s",
                        "animation": "none",
                        "scroll": "auto",
                        "media": True,
                    }, motion
                    report["reduced_motion"].append({"theme": theme, **motion})
                    for width in (1440, 390):
                        page.set_viewport_size({"width": width, "height": 1000})
                        for view in (
                            "home",
                            "chat",
                            "library",
                            "projects",
                            "memory",
                            "activity",
                            "settings",
                        ):
                            open_workspace(page, view)
                            if view == "settings":
                                open_section(page, "settings", "recovery")
                                expect(page.locator("#recovery-notice")).to_contain_text(
                                    "Backup plan checked"
                                )
                            page.wait_for_timeout(30)
                            page.evaluate(
                                """()=>{window.enlargementStyles=Array.from(document.querySelectorAll('body,body *')).map(el=>({el,font:el.style.fontSize,line:el.style.lineHeight,computedFont:getComputedStyle(el).fontSize,computedLine:getComputedStyle(el).lineHeight}));for(const item of window.enlargementStyles){item.el.style.fontSize=(parseFloat(item.computedFont)*2)+'px';if(item.computedLine.endsWith('px'))item.el.style.lineHeight=(parseFloat(item.computedLine)*2)+'px';}}"""
                            )
                            dimensions = page.evaluate(
                                "()=>({width:innerWidth,page:document.documentElement.scrollWidth,workspace:document.querySelector('#workspace-view').scrollWidth,workspaceWidth:document.querySelector('#workspace-view').clientWidth})"
                            )
                            overflow = page.evaluate(
                                """()=>Array.from(document.querySelectorAll('#workspace-view *')).filter(el=>el.checkVisibility()&&el.getBoundingClientRect().right>innerWidth+1).slice(0,8).map(el=>({tag:el.tagName,id:el.id,className:el.className,right:el.getBoundingClientRect().right,text:el.textContent.slice(0,80)}))"""
                            )
                            report["text_enlargement"].append(
                                {
                                    "theme": theme,
                                    "width": width,
                                    "view": view,
                                    "dimensions": dimensions,
                                    "overflow_observations": overflow,
                                    "no_page_overflow": dimensions["page"] <= width + 1,
                                    "no_workspace_overflow": dimensions["workspace"]
                                    <= dimensions["workspaceWidth"] + 1,
                                }
                            )
                            if width == 390 and view == "settings":
                                page.screenshot(
                                    path=str(
                                        output / f"jarvis-recovery-text-enlargement-{theme}.png"
                                    )
                                )
                                page.locator("#refresh-backup-plan").focus()
                                page.keyboard.press("Tab")
                                expect(page.locator("#start-backup")).to_be_focused()
                                expect(page.locator("#start-backup")).to_be_in_viewport()
                                report["enlarged_recovery_controls"].append(
                                    {"theme": theme, "start_reachable_with_keyboard": True}
                                )
                                page.locator("#settings-files").evaluate(
                                    "el=>el.scrollIntoView({block:'start'})"
                                )
                                page.screenshot(
                                    path=str(
                                        output
                                        / f"jarvis-settings-paths-text-enlargement-{theme}.png"
                                    )
                                )
                            assert dimensions["page"] <= width + 1, report["text_enlargement"][-1]
                            assert dimensions["workspace"] <= dimensions["workspaceWidth"] + 1, (
                                report["text_enlargement"][-1]
                            )
                            page.evaluate(
                                "()=>{for(const item of window.enlargementStyles){item.el.style.fontSize=item.font;item.el.style.lineHeight=item.line;}delete window.enlargementStyles;}"
                            )
                assert not provider.calls
                assert not report["javascript_errors"], report["javascript_errors"]
                report["passed"] = True
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
            (output / "accessibility-browser-verification.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
