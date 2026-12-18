"""Measure Home startup in Chromium with a disposable library, no model and no peers."""

import argparse
import json
import os
import statistics
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from showcase import demo_server

STATIC = Path(__file__).resolve().parents[1] / "src/jarvis/static"


def measure(browser, server, static):
    page = browser.new_page(service_workers="block")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Performance.enable")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    assets = {"/" + p.name: p for p in static.iterdir() if p.suffix in {".js", ".css", ".svg"}}
    assets["/"] = static / "index.html"

    def serve(route):
        path = urlsplit(route.request.url).path
        if not route.request.url.startswith(server.origin + "/"):
            route.abort()
        elif path in assets:
            route.fulfill(path=assets[path])
        elif path.startswith("/api/"):
            route.continue_()
        else:
            route.abort()

    page.route("**/*", serve)
    page.add_init_script(
        "sessionStorage.setItem('jarvis-token'," + json.dumps(server.app.token) + ");"
        """new MutationObserver((_, observer) => {
          if (!document.querySelector('#home-content .home-metrics')) return;
          observer.disconnect();
          requestAnimationFrame(() => { window.homeAt = performance.now(); });
        }).observe(document,{childList:true, subtree:true});"""
    )
    page.goto(server.origin)
    page.wait_for_function("()=>window.homeAt>0", timeout=10000)
    cdp.send("HeapProfiler.collectGarbage")
    metrics = {r["name"]: r["value"] for r in cdp.send("Performance.getMetrics")["metrics"]}
    result = page.evaluate("""() => {
      const requests = performance.getEntriesByType('resource').filter(
        r => new URL(r.name).pathname.startsWith('/api/'));
      return {
        home_ms: homeAt,
        requests: requests.map(r=>new URL(r.name).pathname).sort(),
        decoded_bytes: requests.reduce((n,r)=>n+r.decodedBodySize,0),
        elements: document.querySelectorAll('*').length
      };
    }""")
    result["used_js_heap"] = metrics["JSHeapUsedSize"]
    result["listeners"] = metrics["JSEventListeners"]
    # One history page with 40 answers, each referencing ten distinct
    # excerpts. Measure evidence processing with the source inspector closed.
    result["citations_ms"] = page.evaluate("""() => {
      const sources=Array.from({length:400},(_,i)=>({
        source_id:'K'+i.toString(16).padStart(16,'0'),
        text:'Fictional excerpt. '.repeat(64),title:'Trail '+i
      }));
      const start=performance.now();
      for(let i=0;i<sources.length;i+=10){
        const page=sources.slice(i,i+10);
        const evidence=answerEvidence({sources:page},'See ['+page[0].source_id+']');
        if(evidence.knownCited.length!==1||evidence.available.length!==9)
          throw Error('Saved source counts changed');
      }
      showSources(sources);
      void document.body.offsetWidth;
      return performance.now()-start;
    }""")
    page.close()
    assert not errors, errors
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-static", type=Path)
    parser.add_argument("--facts", type=int, default=500)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1 or not 2 <= args.facts <= 1000:
        parser.error("Use at least one run and 2–1,000 facts.")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        root = Path(tmp)
        browser = p.chromium.launch()
        with (
            patch.dict(os.environ, {"HOME": tmp, "PATH": os.defpath}, clear=True),
            demo_server(root) as server,
        ):
            with server.app.agent.database.connect() as c:
                c.executemany(
                    "INSERT INTO memories(key,value,source,created_at,updated_at) "
                    "VALUES (?,?,'synthetic','','')",
                    ((f"note.{n}", "Fictional route note. " * 10) for n in range(2, args.facts)),
                )
            versions = {"current": STATIC}
            if args.baseline_static:
                versions["baseline"] = args.baseline_static
            samples = {name: [] for name in versions}
            for n in range(args.runs + 1):
                for name in reversed(versions) if n % 2 else versions:
                    sample = measure(browser, server, versions[name])
                    if n:  # Warm both versions before comparing.
                        samples[name].append(sample)
        browser.close()
    print(
        json.dumps(
            {
                "facts": args.facts,
                "runs": args.runs,
                "medians": {
                    name: {
                        k: rows[0][k]
                        if k == "requests"
                        else statistics.median(row[k] for row in rows)
                        for k in rows[0]
                    }
                    for name, rows in samples.items()
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
