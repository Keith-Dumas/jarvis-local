"""Run real Chromium journeys against an isolated snapshot of this Linux checkout."""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import runpy
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = ("tests/browser_*.py", "scripts/verify_*_ui.py")
DEFAULTS = (
    "tests/browser_new_chat.py",
    "tests/browser_chat_races.py",
    "tests/browser_chat_delete.py",
    "scripts/verify_chat_paging_ui.py",
)
SKIP = re.compile(r"^\s*(?:skip(?:ped|ping)?\b|\d+ skipped\b)|\bskipped=[1-9]", re.I | re.M)
# Execute each script as __main__, including its own Playwright setup and teardown.
# Some suites are silent on success. Require normal completion, even on exit(0).
FINISHED = b"JARVIS_BROWSER_FINISHED"
LAUNCH = "import runpy; runpy.run_path('scripts/verify_browser.py')['launch']()"


def local_only(event, args):
    """Guard fixture Python networking. Chromium still needs its own route guards."""
    if event == "subprocess.Popen":
        # Isolated JARVIS web helpers start new Python interpreters without audit hooks.
        argv = args[1]
        if isinstance(argv, (list, tuple)) and any(
            str(a).endswith(("/jarvis/web_search.py", "/jarvis/page_read.py")) for a in argv
        ):
            raise PermissionError("Use a synthetic web search or page reader")
        return
    if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
        if args[0].family == socket.AF_UNIX or args[1] is None:
            return
        host = args[1][0]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        host = args[0]
    elif event == "socket.getnameinfo":
        host = args[0][0]
    else:
        return
    if host is None or os.fsdecode(host).lower() in ("localhost", "localhost."):
        return
    try:
        address = ipaddress.ip_address(os.fsdecode(host))
    except ValueError:
        pass
    else:
        if (getattr(address, "ipv4_mapped", None) or address).is_loopback:
            return
    raise PermissionError("Browser test server tried to contact a non-loopback address")


def launch():
    sys.addaudithook(local_only)
    import jarvis

    if not __debug__ or Path(jarvis.__file__).resolve() != Path("src/jarvis/__init__.py").resolve():
        raise RuntimeError("Wrong JARVIS source or optimized Python")
    sys.argv.pop(0)
    sys.path.insert(0, str(Path(sys.argv[0]).resolve().parent))
    runpy.run_path(sys.argv[0], run_name="__main__")
    if "playwright.sync_api" not in sys.modules:
        raise RuntimeError("Suite did not use Playwright")
    print(FINISHED.decode(), flush=True)


def discover(root):
    return sorted(p.relative_to(root).as_posix() for glob in PATTERNS for p in root.glob(glob))


def stage(root, target):
    # Use the installer's exact allowlist for source, web assets and PC helpers.
    # No existing dist, databases, credentials, models or virtual environments.
    runpy.run_path(str(root / "install.py"))["_stage"](root, target)
    for pattern in (
        "tests/*.py",
        "tests/fixtures/*.sql",
        PATTERNS[1],
        "install.py",
        "scripts/verify_browser.py",
        "scripts/showcase.py",
        "scripts/showcase_architecture.py",
        "deploy/build_check/client.py",
        "deploy/build_check/worker.py",
    ):
        for path in root.glob(pattern):
            if path.resolve() != path or not path.is_file():
                raise ValueError("Expected regular test files in this checkout")
            dest = target / path.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
    (target / "dist").mkdir()
    return {
        p.relative_to(target): hashlib.sha256(p.read_bytes()).digest()
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }


def environment(root, home, suite):
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    env = {
        "HOME": str(home),
        "TMPDIR": str(home),
        "LANG": "C.UTF-8",
        "PATH": os.defpath,
        "PYTHONPATH": str(root / "src"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
            "PLAYWRIGHT_BROWSERS_PATH", str(cache / "ms-playwright")
        ),
    }
    if suite == "scripts/verify_ocr_ui.py":
        env["JARVIS_OCR_RUNTIME"] = os.environ.get(
            "JARVIS_OCR_RUNTIME", str(Path.home() / ".local/share/jarvis/ocr-runtime")
        )
    return env


def run_suite(root, suite, timeout):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=root.parent) as home:
        with subprocess.Popen(
            [sys.executable, "-B", "-s", "-c", LAUNCH, suite],
            cwd=root,
            env=environment(root, home, suite),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as child:
            try:
                output, _ = child.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                # Stop the Playwright driver and browser as well as the Python script.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                output, _ = child.communicate()
                status = "timeout"
            else:
                if child.returncode or not output.rstrip().endswith(FINISHED):
                    status = "failed"
                elif SKIP.search(output.decode(errors="replace")):
                    status = "skipped"
                elif b"Traceback (most recent call last):" in output:
                    status = "failed"
                else:
                    status = "passed"
    if status != "passed":
        print(suite, output[-3000:].decode(errors="replace"), file=sys.stderr, flush=True)
    return {
        "suite": suite,
        "status": status,
        "returncode": child.returncode,
        "seconds": round(time.monotonic() - start, 2),
    }


def save(path, report):
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
            json.dump(report, temp, indent=2)
            temp.write("\n")
        os.replace(temp.name, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--all", action="store_true", help="Discover all browser suites")
    select.add_argument("--suite", action="append", help="Relative suite path (repeatable)")
    parser.add_argument("--jobs", type=int, default=1, choices=range(1, 5))
    parser.add_argument("--timeout", type=int, default=240, help="Seconds per suite")
    parser.add_argument("--report", type=Path, help="Write JSON results, without browser logs")
    args = parser.parse_args(argv)
    if not __debug__:
        parser.error("Python optimizations disable test assertions. Run without -O.")
    if args.timeout < 1:
        parser.error("Timeout must be positive")
    available = discover(ROOT)
    suites = available if args.all else args.suite or DEFAULTS
    required = DEFAULTS if args.all else suites
    if not suites or set(required) - set(available) or len(set(suites)) != len(suites):
        parser.error("Missing or repeated browser suite. Use paths relative to the project.")
    report = {
        "passed": False,
        "scope": "all" if args.all else "selected",
        "discovered": len(available),
        "selected": len(suites),
        "results": [],
    }
    save(args.report, report)
    with tempfile.TemporaryDirectory(prefix="jarvis-browser-") as scratch:
        project = Path(scratch) / "checkout"
        hashes = stage(ROOT, project)
        if discover(project) != available:
            parser.error("Browser suite list changed while staging")
        digest = hashlib.sha256()
        for path, value in hashes.items():
            digest.update(path.as_posix().encode() + b"\0" + value)
        report["snapshot_sha256"] = digest.hexdigest()
        with ThreadPoolExecutor(max_workers=args.jobs) as workers:
            futures = [workers.submit(run_suite, project, suite, args.timeout) for suite in suites]
            for future in as_completed(futures):
                result = future.result()
                report["results"].append(result)
                print(result["status"], result["suite"], result["seconds"], flush=True)
                save(args.report, report)
        report["source_unchanged"] = discover(ROOT) == available and all(
            (base / name).is_file() and hashlib.sha256((base / name).read_bytes()).digest() == value
            for name, value in hashes.items()
            for base in (ROOT, project)
        )
    count = sum(r["status"] == "passed" for r in report["results"])
    report["passed"] = count == len(suites) and report["source_unchanged"]
    save(args.report, report)
    print(f"{count}/{len(suites)} browser suites passed ({len(available)} discovered)")
    if not report["source_unchanged"]:
        print("Source changed during the run. Retest the final checkout.", file=sys.stderr)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
