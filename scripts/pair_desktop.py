import builtins
import contextlib
import hashlib
import io
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "vendor"))

from jarvis import compute_nodes, quick_ai, quick_docs, quick_pc  # noqa: E402

ENTRIES = {
    "compute": "quick_pc.py",
    "docs": "quick_docs.py",
    "ai": "quick_ai.py",
}

_MAX_ZIP_BYTES = 8 * 1024 * 1024
_MAX_ENTRIES = 128
_MAX_INVITE_JSON = 16 * 1024
_HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")
_ROLE_NAMES = {"ai": "Run an AI model", "compute": "Test a PC", "docs": "Check documents"}
_LOCAL_FILES = {
    "Local llama-server path: ": ("Choose your trusted llama-server executable", None),
    "Local model GGUF path (first file if split): ": ("Choose the first model file", "*.gguf"),
    "Local second GGUF path (IQ4_NL): ": ("Choose the second model file", "*.gguf"),
    "Verified horizon.jinja path: ": ("Choose your verified template", "*.jinja"),
}


def read_invite(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError("Not a regular file.")
    if path.stat().st_size > _MAX_ZIP_BYTES:
        raise ValueError("ZIP file exceeds 8 MiB limit.")
    if not zipfile.is_zipfile(path):
        raise ValueError("Not a valid ZIP file.")
    with zipfile.ZipFile(path, "r") as zf:
        names = [info.orig_filename for info in zf.infolist()]
        if len(names) > _MAX_ENTRIES:
            raise ValueError("Too many entries in ZIP.")
        if len(names) != len(set(names)):
            raise ValueError("Duplicate member names in ZIP.")
        for name in names:
            if "\x00" in name:
                raise ValueError("Member name contains NUL byte.")
            if name.startswith("/"):
                raise ValueError("Absolute member path: " + name)
            if "\\" in name:
                raise ValueError("Backslash in member path: " + name)
            parts = Path(name).parts
            if ".." in parts:
                raise ValueError("Traversal in member path: " + name)
        if "invite.json" not in names:
            raise ValueError("Missing invite.json in ZIP.")
        info = zf.getinfo("invite.json")
        if info.file_size > _MAX_INVITE_JSON:
            raise ValueError("invite.json exceeds 16 KiB limit.")
        raw = zf.read("invite.json")
    try:
        data = quick_pc._json(raw)
    except ValueError:
        raise ValueError("invite.json must be one JSON object with unique fields.") from None
    kind = data.get("kind")
    if not isinstance(kind, str):
        raise ValueError("invite.json 'kind' must be a string.")
    if kind not in ENTRIES:
        raise ValueError("Unknown kind: " + kind)
    return kind, raw


@contextlib.contextmanager
def prepare(kind, raw, dest):
    """Use only this local package's code. No executable member of the ZIP is copied."""
    if kind == "compute":
        file_map = {
            "quick_pc.py": "deploy/quick_pc.py",
            "START_HERE.md": "deploy/QUICK_PC.md",
            "enroll.py": "deploy/compute/enroll.py",
            "worker.py": "deploy/compute/worker.py",
            "compute_metrics.py": "src/jarvis/compute_metrics.py",
        }
    elif kind == "docs":
        file_map = {f: "deploy/" + f.removeprefix("deploy/") for f in quick_docs._FILES}
        file_map.update(
            {
                "_identity.py": "deploy/quick_pc.py",
                "enroll.py": "deploy/compute/enroll.py",
                "src/jarvis/document_audit.py": "src/jarvis/document_audit.py",
            }
        )
    elif kind == "ai":
        file_map = {f: "deploy/" + s for f, s in quick_ai._ASSETS.items()}
    else:
        raise ValueError("Unknown kind: " + kind)
    staged = {}
    try:
        for filename, source_rel in {**file_map, "invite.json": None}.items():
            path = dest / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.resolve() != path:
                raise ValueError("Check your home folder.")
            data = (ROOT / source_rel).read_bytes() if source_rel else raw
            with path.open("xb") as stream:
                stream.write(data)
                stream.flush()
                staged[path] = os.fstat(stream.fileno())
        yield
    finally:
        # Leave only the receipt for the user. Preserve any unexpected, replaced or edited file.
        for path, before in staged.items():
            with contextlib.suppress(OSError, RuntimeError):
                after = path.lstat()
                if (
                    path.resolve() == path
                    and os.path.samestat(before, after)
                    and before.st_ctime_ns == after.st_ctime_ns
                ):
                    path.unlink()
        folders = {p for f in staged for p in f.parents if p == dest or dest in p.parents}
        for directory in sorted(folders | {dest}, key=lambda p: -len(p.parts)):
            with contextlib.suppress(OSError, RuntimeError):
                if directory.resolve() == directory:
                    directory.rmdir()


def zen(*args):
    r = subprocess.run(["/usr/bin/zenity", *args], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def _ssh_problem():
    """Inspect the local helper only. Never send probes or change service or firewall settings."""
    if not _HOST_KEY.is_file() and not Path("/usr/sbin/sshd").is_file():
        return (
            "OpenSSH Server is missing. Ask the PC owner to install openssh-server "
            "from Ubuntu's software catalog. Installing it can enable remote login. "
            "Use a trusted private network and keep your router settings unchanged."
        )
    if not _HOST_KEY.is_file():
        return "Ask the PC owner to check the OpenSSH Server installation and ED25519 host key."
    try:
        result = subprocess.run(
            ["/usr/bin/ss", "-H", "-ltn", "sport = :22"],
            capture_output=True,
            timeout=4,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        # A custom server may be running. The normal host key and connection checks still apply.
        return None
    if not result.returncode and not result.stdout.strip():
        return (
            "This PC is not listening on port 22. Ask its owner to check Settings → System "
            "→ Secure Shell (SSH). Only allow remote login on a trusted private network. "
            "JARVIS leaves that decision to you."
        )
    return None


def _prompt(prompt, output):
    if prompt in _LOCAL_FILES:
        title, pattern = _LOCAL_FILES[prompt]
        args = ["--file-selection", "--title=" + title]
        if pattern:
            args.extend(["--file-filter=Matching files|" + pattern, "--file-filter=All files|*"])
        return zen(*args)
    if prompt == "Number > ":
        choices = re.findall(r"^  ([0-9]+)\. ([0-9.]+)$", output, re.MULTILINE)
        if choices:
            return zen(
                "--list",
                "--title=Choose this PC’s address",
                "--text=Choose the address on the same private network as your main computer.",
                "--column=Number",
                "--column=Private IPv4 address",
                "--hide-column=1",
                "--print-column=1",
                *(value for choice in choices for value in choice),
            )
    return zen(
        "--entry",
        "--no-markup",
        "--width=690",
        "--title=Verify this PC",
        "--text=" + output + "\n" + prompt,
    )


@contextlib.contextmanager
def _install_progress():
    # The trusted installer controls rollback. Closing a status window must never kill it.
    process = subprocess.Popen(
        [
            "/usr/bin/zenity",
            "--progress",
            "--pulsate",
            "--auto-close",
            "--no-cancel",
            "--title=Setting up the AI helper",
            "--text=Verifying and copying the model, then checking its first startup. "
            "This may take several minutes.",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait()


def _resume(folder, raw, kind):
    """Only reveal a still-live, unchanged receipt. Never run files from a recovered folder."""
    compute_nodes.private(folder, True)
    invite = quick_pc._json(raw)
    receipt = quick_pc._json(quick_pc._private_file(folder / "jarvis-pair.json"))
    if (
        invite["accept_until"] <= time.time()
        or any(receipt[k] != invite[k] for k in ("v", "name", "kind", "nonce"))
        or set(receipt) != {"v", "name", "kind", "nonce", "target", "host_key", "token"}
        or not re.fullmatch("[0-9a-f]{64}", receipt["token"])
        or (kind == "ai") != (receipt["token"] == "0" * 64)
    ):
        raise ValueError
    # Check the installed permission too. Removal does not erase a receipt the owner kept.
    root = Path.home() / ".local/share"
    grant = (
        root
        / {
            "ai": "jarvis-agent/quick-ai.json",
            "docs": "jarvis-utilities/permit.json",
            "compute": "jarvis-compute/permit.json",
        }[kind]
    )
    if grant.resolve() != grant:
        raise ValueError
    permit = quick_pc._json(quick_pc._private_file(grant))
    if kind == "ai":
        if permit != invite:
            raise ValueError
    elif permit["token"] != receipt["token"] or permit["expires"] != invite["expires"]:
        raise ValueError
    address = compute_nodes.check_target(receipt["target"]).split("@")[1]
    identity = runpy.run_path(str(ROOT / "deploy/quick_pc.py"))["local_identity"]
    if identity(address) != (receipt["target"], receipt["host_key"]):
        raise ValueError
    return receipt


def _show_receipt(folder, receipt):
    # Keep the verification key visible after the folder opens. Do not echo the receipt or token.
    key = quick_pc.fingerprint(receipt["host_key"])
    check = (
        "In Add PC on your main computer, choose jarvis-pair.json. Confirm only if the "
        "address and Other PC key match.\n\n" + receipt["target"] + "\n" + key
    )
    if (
        zen(
            "--question",
            "--no-markup",
            "--width=690",
            "--title=Pairing file ready",
            "--ok-label=Open folder",
            "--cancel-label=Done",
            "--text=Bring only jarvis-pair.json back to the main PC privately. "
            "Keep the original ZIP to remove this helper later.\n\n"
            + check
            + "\n\nFolder\n"
            + str(folder),
        )
        is None
    ):
        return
    try:
        subprocess.run(
            ["/usr/bin/xdg-open", folder.as_uri()],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        check = "Open this folder in Files.\n" + str(folder) + "\n\n" + check
    zen("--info", "--width=620", "--title=Verify the helper key", "--no-markup", "--text=" + check)


def run(folder, kind, remove):
    script = str(folder / ENTRIES[kind])
    argv = [script] if not remove else [script, "--remove"]
    buf = io.StringIO()
    old_input, old_argv = builtins.input, sys.argv
    sys.argv = argv
    try:
        with (
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
            contextlib.ExitStack() as stack,
        ):

            def _input(prompt=""):
                text = _prompt(prompt, buf.getvalue())
                approval = re.match(r"Type (INSTALL|ALLOW|REMOVE) ", prompt)
                if text is None or (approval and text != approval[1]):
                    raise SystemExit("Setup cancelled.")
                if approval and text == "INSTALL":
                    stack.enter_context(_install_progress())
                return text

            builtins.input = _input
            runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        if e.code == "Setup cancelled.":
            return
        if e.code:
            zen(
                "--error",
                "--width=690",
                "--title=Verify this PC",
                "--no-markup",
                "--text="
                + buf.getvalue().strip()
                + "\n\n"
                + (e.code if isinstance(e.code, str) else "Setup cancelled."),
            )
            return
    finally:
        builtins.input, sys.argv = old_input, old_argv
    out = buf.getvalue()
    if not remove and (folder / "jarvis-pair.json").is_file():
        return True
    if out:
        zen("--info", "--width=690", "--title=Verify this PC", "--no-markup", "--text=" + out)


def main():
    if os.getuid() == 0:
        sys.exit("Do not run as root.")
    os.umask(0o077)
    remove = False
    if len(sys.argv) == 2 and sys.argv[1] == "--remove":
        remove = True
    elif len(sys.argv) != 1:
        sys.exit("Usage: pair_desktop.py [--remove]")
    zip_path = zen(
        "--file-selection",
        "--width=690",
        "--title=Select trusted kit ZIP",
        "--file-filter=ZIP files (*.zip)|*.zip",
    )
    if not zip_path:
        sys.exit()
    try:
        kind, raw = read_invite(zip_path)
        deadline = quick_pc._json(raw)["accept_until"]
        if type(deadline) is not int:
            raise ValueError
    except Exception:
        zen(
            "--error",
            "--width=690",
            "--title=Verify this PC",
            "--no-markup",
            "--text=Choose a JARVIS setup ZIP from your main PC.",
        )
        return
    if not remove and deadline <= time.time():
        zen(
            "--error",
            "--no-markup",
            "--title=This kit has expired",
            "--text=Check both clocks. If setup expired, remove any installation here "
            "with the original ZIP and ask the main PC for a new kit.",
        )
        return
    if remove:
        answer = zen(
            "--question",
            "--width=690",
            "--title=Verify this PC",
            "--no-markup",
            "--default-cancel",
            "--text=Remove this helper?\n\n" + _ROLE_NAMES[kind],
        )
    else:
        answer = zen(
            "--question",
            "--width=690",
            "--title=Verify this PC",
            "--no-markup",
            "--default-cancel",
            "--text=" + _ROLE_NAMES[kind] + "\n\nContinue only with a ZIP you created. "
            "Verify both keys. This PC needs an SSH server. If you already installed "
            "this kit, JARVIS will check for its pairing file.",
        )
    if answer is None:
        return
    if not remove:
        while problem := _ssh_problem():
            if (
                zen(
                    "--question",
                    "--no-markup",
                    "--default-cancel",
                    "--width=550",
                    "--title=Check OpenSSH on this PC",
                    "--ok-label=Check again",
                    "--cancel-label=Cancel",
                    "--text=" + problem,
                )
                is None
            ):
                return
    try:
        if remove:
            folder = Path(tempfile.mkdtemp(prefix="JARVIS-helper-", dir=Path.home()))
        else:
            # Find this kit directly without searching Home or saving another copy of its token.
            folder = Path.home() / ("JARVIS-helper-" + hashlib.sha256(raw).hexdigest()[:24])
            if os.path.lexists(folder):
                try:
                    receipt = _resume(folder, raw, kind)
                except (KeyError, OSError, ValueError, TypeError, subprocess.SubprocessError):
                    zen(
                        "--error",
                        "--no-markup",
                        "--width=550",
                        "--title=Check this helper",
                        "--text=This kit was already opened. Its pairing file, permission, "
                        "address or key could not be verified. Nothing changed. Check the original "
                        "network and deadline. To restart, remove the old helper with its "
                        "original ZIP and cancel the waiting setup on the main computer.",
                    )
                    return
                _show_receipt(folder, receipt)
                return
            folder.mkdir(mode=0o700)
        with prepare(kind, raw, folder):
            ready = run(folder, kind, remove)
        if ready:
            _show_receipt(
                folder, quick_pc._json(quick_pc._private_file(folder / "jarvis-pair.json"))
            )
    except Exception:
        zen(
            "--error",
            "--width=690",
            "--title=Verify this PC",
            "--no-markup",
            "--text=Setup failed. Check the role and permissions.",
        )


if __name__ == "__main__":
    main()
