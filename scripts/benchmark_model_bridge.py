"""Model discovery and inference transport on two throwaway loopback servers."""

import http.client
import json
import statistics
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from jarvis import model_controls
from jarvis.agent import JarvisAgent
from jarvis.config import Settings
from jarvis.web import Handler, WebApp


class SyntheticOllama(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    vector = json.dumps([(i - 4) * 0.0000372 for i in range(768)], separators=(",", ":")).encode()
    line = b'{"message":{"content":"example "},"done":false}\n'
    lines = [line] * 128 + [b'{"done":true}\n']
    stream = b"".join(b"%x\r\n" % len(row) + row + b"\r\n" for row in lines) + b"0\r\n\r\n"

    def log_message(self, *args):
        pass

    def respond(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.tags += int(self.path == "/api/tags")
        self.respond(b'{"models":[{"name":"fixture"}]}')

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.sent = len(body)
        if self.path == "/api/embed":
            count = len(json.loads(body)["input"])
            self.respond(b'{"embeddings":[' + b",".join([self.vector] * count) + b"]}")
        elif self.path == "/api/chat":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(self.stream)
        else:
            self.send_error(404)


@contextmanager
def serve(server):
    with server:
        server.origin = f"http://127.0.0.1:{server.server_port}"
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(3)


def measure(action, count=50):
    times = []
    for _ in range(count):
        start = time.perf_counter()
        action()
        times.append(1000 * (time.perf_counter() - start))
    return round(statistics.median(times), 3)


def run(root, fixture):
    fixture.tags = 0
    settings = Settings(
        root,
        root / "work",
        root / "test.db",
        fixture.origin,
        "fixture",
        "unused",
        2,
        20,
        import_watch=False,
        import_inbox=root / "inbox",
    )
    agent = JarvisAgent.create(settings)
    app = WebApp(agent)
    web = HTTPServer(("127.0.0.1", 0), Handler)
    web.app = app

    def get(path, refresh=False):
        headers = {"Authorization": "Bearer " + app.token}
        if refresh:
            headers["Cache-Control"] = "no-cache"
        with closing(http.client.HTTPConnection("127.0.0.1", web.server_port, timeout=6)) as conn:
            conn.request("GET", "/api/" + path, headers=headers)
            with conn.getresponse() as reply:
                assert reply.status == 200 and "fixture" in json.load(reply)["models"]

    with (
        serve(web),
        patch.object(model_controls, "gpu_snapshot", wraps=model_controls.gpu_snapshot) as gpu,
    ):

        def views():
            get("status")
            get("model-settings")
            get("model-settings")

        def cold_views():
            get("model-settings", refresh=True)
            get("status")
            get("model-settings")

        cold = measure(cold_views, 7)
        probes = (fixture.tags, gpu.call_count)
        warm = measure(views, 10)
        print(
            json.dumps(
                dict(
                    refresh_then_two_views_ms=cold,
                    three_views_ms=warm,
                    inventory_calls_for_30_views=fixture.tags - probes[0],
                    gpu_calls_for_30_views=gpu.call_count - probes[1],
                )
            )
        )
    app.executor.shutdown()
    client = agent.ollama
    text = "Explain how this works 🙂 Bonjour, ça va? 你好! " * 400
    cancel = threading.Event()

    def chat():
        events = list(
            client.chat_stream("fixture", [{"role": "user", "content": text}], cancel=cancel)
        )
        assert len(events) == 129 and events[-1]["done"]

    try:
        print(
            json.dumps(
                dict(
                    ps_ms=measure(client.running_models, 100),
                    chat_ms=measure(chat),
                    chat_bytes=fixture.sent,
                )
            )
        )
        for n in (16, 4, 1):
            batch = [text[:300] + str(i % n) for i in range(16)]

            def embed():
                vectors = client.embed("fixture", batch)
                assert len(vectors) == 16 and all(len(v) == 768 for v in vectors)

            print(json.dumps(dict(unique=n, embed_ms=measure(embed), embed_bytes=fixture.sent)))
    finally:
        if hasattr(client, "close"):
            client.close()


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as temp,
        serve(ThreadingHTTPServer(("127.0.0.1", 0), SyntheticOllama)) as server,
    ):
        run(Path(temp), server)
