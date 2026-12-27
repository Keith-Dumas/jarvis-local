"""Offline Linux smoke test of a fresh wheel, CLI and authenticated web app.

Run with a development Python containing pip, setuptools and the project dependencies.
The test reuses those three dependencies only. No model, browser or service manager
is needed. The fixture server and the JARVIS subprocess use ephemeral loopback ports.
"""

import http.client
import json
import os
import re
import runpy
import select
import signal
import subprocess
import sys
import tempfile
import threading
import tomllib
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = "127.0.0.1"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def install(tmp, run):
    # Build away from all existing egg-info, wheels, generated assets and runtime files.
    source = tmp / "source"
    installer = runpy.run_path(str(ROOT / "install.py"))
    installer["_stage"](ROOT, source)
    pip = [sys.executable, "-I", "-B", "-m", "pip"]
    run(*pip, "wheel", "--no-index", "--no-deps", "--no-build-isolation", source)
    (wheel,) = tmp.glob("jarvis_local-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        notices = [n for n in archive.namelist() if n.endswith("/LICENSE")]
        check(
            len(notices) == 1 and archive.read(notices[0]) == (ROOT / "LICENSE").read_bytes(),
            "Missing or incorrect license in the application wheel",
        )
        shared = [
            n.split(".data/data/share/", 1)[1]
            for n in archive.namelist()
            if ".data/data/share/" in n
        ]
        expected = ["jarvis-local/compute/" + name for name in installer["COMPUTE_HELPERS"]]
        expected.extend("jarvis/deploy/" + name for name in installer["PC_HELPERS"])
        check(sorted(shared) == sorted(expected), "Unexpected wheel deployment files")
    env = tmp / "env"
    run(sys.executable, "-I", "-B", "-m", "venv", "--without-pip", env)
    python = env / "bin/python"
    site = Path(run(python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))").strip())
    check(site.resolve().is_relative_to(env), "Unexpected virtual environment location")
    # Expose only the three already installed dependencies. A shared site-packages
    # or PYTHONPATH could silently substitute an existing editable JARVIS installation.
    for name, folders in (
        ("pypdf", ("pypdf",)),
        ("ijson", ("ijson", "ijson.libs")),
        ("Pillow", ("PIL", "pillow.libs")),
    ):
        dist = distribution(name)
        info = next(p.parent.name for p in dist.files if p.name == "METADATA" and len(p.parts) == 2)
        for folder in (*folders, info):
            path = Path(dist.locate_file(folder))
            if path.is_dir():
                (site / folder).symlink_to(path, target_is_directory=True)
    run(*pip, "--python", python, "install", "--no-compile", "--no-index", wheel)
    run(*pip, "--python", python, "check")
    run(python, "-c", "import PIL.Image, ijson, pypdf, jarvis")
    directory = Path(
        run(
            python,
            "-I",
            "-c",
            "from jarvis.compute_spare import helper_directory; print(helper_directory())",
        ).strip()
    )
    check(directory.resolve().is_relative_to(env), "Compute helpers resolved outside the wheel")
    for name in installer["COMPUTE_HELPERS"]:
        check(
            (directory / name).read_bytes() == (ROOT / "deploy/compute" / name).read_bytes(),
            "Missing or incorrect Compute helper",
        )
    helpers = installer["PC_HELPERS"]
    paths = json.loads(
        run(
            python,
            "-I",
            "-c",
            "import json, sys; from jarvis.quick_pc import asset_path; "
            "print(json.dumps([str(asset_path(name)) for name in sys.argv[1:]]))",
            *helpers,
        )
    )
    for name, path in zip(helpers, paths, strict=True):
        check(
            Path(path) == env / "share/jarvis/deploy" / name
            and Path(path).read_bytes() == (ROOT / "deploy" / name).read_bytes(),
            "Missing or incorrect PC setup helper",
        )
    # Load the bundled validator without connecting to a PC or running code.
    probe = run(
        python,
        "-I",
        "-B",
        "-c",
        "import os; from jarvis import build_remote as checker; "
        "os.environ.pop('JARVIS_BUILD_CHECK', None); print(checker.enabled()); "
        "os.environ['JARVIS_BUILD_CHECK']='1'; print(checker.enabled()); "
        "print(checker._client().__file__); print(checker._client().protocol.__file__)",
    )
    base = env / "share/jarvis/deploy/build_check"
    check(
        probe.splitlines() == ["False", "True", str(base / "client.py"), str(base / "worker.py")],
        "Optional remote check did not load the installed helper pair",
    )
    return env / "bin/jarvis"


@contextmanager
def serve(jarvis, options):
    # Never print or persist the second stdout line, which is the private launch link.
    with subprocess.Popen(
        [jarvis, "serve", "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **options,
    ) as process:
        try:
            check(select.select([process.stdout], [], [], 20)[0], "Startup timed out")
            line = process.stdout.readline()
            port = re.search(rb"web interface: http://127\.0\.0\.1:(\d+)\s*$", line)
            check(port, "Local web startup failed")
            token = Path(options["env"]["HOME"]) / ".local/share/jarvis/web-token"
            check(token.stat().st_mode & 0o077 == 0, "Invalid web token permissions")
            key = token.read_text().strip()

            def get(path, authenticated=True):
                headers = {"Authorization": "Bearer " + key} if authenticated else {}
                connection = http.client.HTTPConnection(LOCAL, int(port[1]), timeout=10)
                try:
                    connection.request("GET", path, headers=headers)
                    reply = connection.getresponse()
                    status = 403 if path.startswith("/api/") and not authenticated else 200
                    check(reply.status == status, f"Unexpected response from {path}")
                    data = reply.read()
                    check(key.encode() not in data, "Unexpected credential in response")
                    return json.loads(data) if path.startswith("/api/") else data
                finally:
                    connection.close()

            yield get
        finally:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        check(process.returncode == 0, "Web server did not exit cleanly")


class FixtureModel(BaseHTTPRequestHandler):
    """Only the loopback API surface exercised by the test. No inference."""

    def log_message(self, *args):
        pass

    def send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode() + b"\n")

    def do_GET(self):
        if self.path == "/api/tags":
            self.send({"models": [{"name": "qwen3.5:4b"}]})
        elif self.path == "/api/ps":
            self.send({"models": []})
        else:
            self.send_error(404)

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if self.path != "/api/chat" or not 0 < size <= 250000:
            return self.send_error(404)
        body = json.loads(self.rfile.read(size))
        if body.get("model") != "qwen3.5:4b" or not body.get("stream"):
            return self.send_error(400)
        self.send(
            {"message": {"role": "assistant", "content": "Fixture response 732."}, "done": True}
        )


def verify(tmp, provider):
    home = tmp / "home"
    home.mkdir(mode=0o700)
    # A new environment also removes inherited JARVIS paths, proxies and model settings.
    options = dict(
        cwd=tmp,
        stdin=subprocess.DEVNULL,
        env={
            "HOME": str(home),
            "PATH": os.defpath,
            "TMPDIR": str(tmp),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_NO_INDEX": "1",
            "JARVIS_IMPORT_WATCH": "0",
            "JARVIS_OLLAMA_URL": f"http://{LOCAL}:{provider.server_port}",
        },
    )

    def run(*args, expected=0):
        result = subprocess.run(args, **options, capture_output=True, timeout=90, text=True)
        check(
            result.returncode == expected,
            f"{Path(args[0]).name} {args[1]} failed: {result.stderr[-800:]}",
        )
        return result.stdout

    jarvis = install(tmp, run)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    check(run(jarvis, "--version").strip() == version, "CLI version mismatch")
    run(jarvis, "init")
    check((home / ".local/share/jarvis/jarvis.sqlite3").is_file(), "Missing empty database")
    # The provider port stays reserved but is not listening during offline checks.
    check("unavailable" in run(jarvis, "doctor", expected=1), "Unexpected provider")
    with serve(jarvis, options) as get:
        get("/api/status", False)
        status = get("/api/status")
        check(status["version"] == version and not status["models"], "Wrong install or model")
        check(
            status["ollama_error"] and Path(status["inbox"]) == home / "JarvisInbox", "Wrong inbox"
        )
        check(Path(status["workspace"]) == home / "JarvisWorkspace", "Wrong workspace")
        for path in (
            "/",
            "/style.css",
            "/app.js",
            "/operations.js",
            "/build_shelf.js",
            "/build_shelf.css",
            "/build_verify.js",
            "/build_verify.css",
            "/task_notebook.js",
            "/task_notebook.css",
            "/write_review.js",
            "/write_review.css",
            "/computers.js",
            "/pc_setup.css",
            "/pc_setup.js",
            "/compute.js",
            "/compute_pool.js",
            "/compute_spare.js",
            "/protection.js",
            "/protection.css",
            "/protection_devices.js",
            "/protection_devices.css",
            "/defense.js",
            "/defense.css",
            "/security_drills.js",
            "/security_drills.css",
            "/customize.js",
            "/customize.css",
            "/security_entry.css",
        ):
            check(get(path, False), "Missing web asset")
        check(
            get("/api/agents/inventory") == {"limit": 8, "pcs": [], "issues": []},
            "Unexpected PC registrations on new installation",
        )
        get("/api/pc-setup", False)
        setup = get("/api/pc-setup")
        check(
            set(setup["roles"]) == {"ai", "docs", "compute"} and setup["paired"] == [],
            "Unexpected PC setup options on new installation",
        )
        check(get("/api/task-notebook")["items"] == [], "Unexpected saved tasks")
        check(get("/api/builds")["builds"] == [], "Unexpected workspace builds")
        get("/api/defense", False)
        check(get("/api/defense/archive") == {"reports": []}, "Unexpected archived reports")
        get("/api/compute", False)
        hub = get("/api/compute")
        check(
            not hub["spare"]["enabled"]
            and not hub["jobs"]
            and all(device["kind"] == "host" for device in hub["devices"]),
            "Unexpected Compute access on a new installation",
        )
        sample = home / "JarvisInbox" / "sample.txt"
        sample.write_text("The sample garden contains silvermaple flowers.\n")
        run(jarvis, "inbox", "scan")
        run(jarvis, "inbox", "scan")
        check(get("/api/dashboard")["imports"] == {"complete": 1}, "Import or deduplication failed")
        check(
            "silvermaple flowers" in run(jarvis, "search", "silvermaple", "--text-only"),
            "Search failed",
        )
        provider.server_activate()
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        try:
            check(get("/api/status")["models"] == ["qwen3.5:4b"], "Mock model discovery failed")
            answer = run(jarvis, "ask", "Say hello.", "--model", "qwen3.5:4b", "--no-stream")
            check("Fixture response 732." in answer, "Mock chat failed")
        finally:
            provider.shutdown()
            thread.join()
    return dict(
        version=version,
        install="fresh wheel",
        dependencies="local",
        web="authenticated",
        imports=1,
        scans=2,
        search="text",
        chat="mock",
        real_models=0,
        compute="helpers present, no jobs or workers",
    )


if __name__ == "__main__":
    # Non-interactive shells can start background jobs with SIGINT ignored.
    # Give the test server normal Ctrl+C handling when it inherits our signals.
    if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    with (
        tempfile.TemporaryDirectory(prefix="jarvis-check-") as directory,
        ThreadingHTTPServer((LOCAL, 0), FixtureModel, bind_and_activate=False) as server,
    ):
        server.server_bind()
        report = verify(Path(directory).resolve(), server)
    print(json.dumps(report))
