"""Compare full, compressed and revalidated interface bodies without any personal data."""

import argparse
import http.client
import json
import re
import statistics
import threading
import time
from contextlib import nullcontext
from http.server import HTTPServer, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.web import Handler


def browser_comparison(runs=15):
    """Alternate repeat visits with and without revision URLs on identical UI files."""
    from playwright.sync_api import sync_playwright

    from jarvis import web

    class StaticOnly(Handler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path != "/" and path[1:] not in web._ASSETS:
                self._headers(404, length=0)
                return
            self.server.requests += 1
            super().do_GET()

    modes = ["revalidate", "versioned"]
    samples = {mode: [] for mode in modes}
    counts = {mode: [] for mode in modes}
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), StaticOnly) as server,
        sync_playwright() as pw,
        pw.chromium.launch() as browser,
    ):
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.app = SimpleNamespace()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        errors = []
        try:
            pages = {mode: browser.new_page() for mode in modes}
            for page in pages.values():
                page.on("pageerror", lambda error: errors.append(str(error)))
            for i in range(runs + 1):
                for mode in modes[:: 1 if i % 2 else -1]:
                    page = pages[mode]
                    page.goto("about:blank")
                    server.requests = 0
                    switch = (
                        patch.object(web, "_launch_versions", lambda *_: ())
                        if mode == "revalidate"
                        else nullcontext()
                    )
                    with switch:
                        start = time.perf_counter()
                        page.goto(server.origin + "/")
                        elapsed = (time.perf_counter() - start) * 1000
                    assert page.locator("#login").is_visible() and not errors, errors
                    if i:
                        samples[mode].append(elapsed)
                        counts[mode].append(server.requests)
        finally:
            server.shutdown()
            thread.join(3)
    return {
        mode: {
            "warm_visits": runs,
            "median_load_ms": round(statistics.median(samples[mode]), 2),
            "median_static_requests": statistics.median(counts[mode]),
        }
        for mode in modes
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Compare warm Chromium visits to the local login screen using Playwright.",
    )
    if parser.parse_args().browser:
        print(json.dumps(browser_comparison()))
        return

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.app = SimpleNamespace(agent=SimpleNamespace(database=None))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def fetch(path, encoding, tag=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                headers = {"Accept-Encoding": encoding}
                if tag:
                    headers["If-None-Match"] = tag
                client.request("GET", path, headers=headers)
                response = client.getresponse()
                if response.status not in {200, 304}:
                    raise ValueError("Unexpected response")
                return response.read(), response.getheader("ETag"), response.status
            finally:
                client.close()

        try:
            html = fetch("/", "identity")[0].decode()
            paths = [
                "/",
                *re.findall(r'(?:src|href)="(/[a-z._-]+\.(?:js|css)(?:\?v=[a-f0-9]{64})?)"', html),
            ]
            assert len(paths) >= 20
            tags = {}
            report = {"requests": len(paths)}
            for mode in ("identity", "gzip", "revalidated"):
                times = []
                for _ in range(11):
                    start = time.perf_counter()
                    total = hits = 0
                    for path in paths:
                        body, tag, status = fetch(
                            path,
                            "identity" if mode == "identity" else "gzip",
                            tags.get(path) if mode == "revalidated" else None,
                        )
                        total += len(body)
                        hits += status == 304
                        if mode == "gzip":
                            tags[path] = tag
                    times.append(1000 * (time.perf_counter() - start))
                report[mode] = {
                    "bytes": total,
                    "unchanged": hits,
                    "median_ms": round(statistics.median(times[1:]), 2),
                }
            print(json.dumps(report))
        finally:
            server.shutdown()
            thread.join(3)


if __name__ == "__main__":
    main()
