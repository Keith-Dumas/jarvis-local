"""Compare full, compressed and revalidated interface bodies without any personal data."""

import http.client
import json
import re
import statistics
import threading
import time
from http.server import HTTPServer
from types import SimpleNamespace

from jarvis.web import Handler


def main():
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
            paths = ["/", *re.findall(r'(?:src|href)="(/[a-z._-]+\.(?:js|css))"', html)]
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
