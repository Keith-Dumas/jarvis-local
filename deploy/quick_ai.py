"""Offline, owner-confirmed first installation for an independent JARVIS AI worker."""

from __future__ import annotations

import grp
import hashlib
import json
import os
import platform
import pwd
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path

KIT = Path(__file__).resolve().parent
UNIT = "jarvis-agent.service"
# Match the verified files in the existing offline worker guide. The owner
# supplies the publisher checksum when several builds fit the same profile.
HASHES = {
    "qwen4-35-iq3": "a1f258fcbb23f8e8aa598e2d42a90fb83268501a7403e4d9c245b5c8d96f8cda",
    "qwen4-35-iq4-cpu": "7cfc30e5159a67346061c2084cf4e65f068b2b0ad17c12f255903767acdf317f",
    "lookup": "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
    "horizon": "07773aed93890d4f5d08b421430000d5c8d73cefc74fbdc32e67d820f23207b2",
    "horizon-heretic": "fb145356a55f93ac721e4d32c28b2ea42c5c8193e747a9d5fc3c0fcfcca12fd2",
    "horizon7-heretic": "0f6a49452a9ec380772232dc4a727de3c1ab24b816a340e6208ac657d5271cd8",
    "gemma12-heretic": "4fd210357e88971a5d836f07974193f56c0d79114ca08b93ea986ca2c23cab5f",
    "cascade30-heretic": "14060553d90ad9be8ead83ae99ff9aef6be07725e715cced2d5aba6f9f72ea92",
    "template": "f6e3cd6dbf0f95016fff531f41f921dee541025733c14580a881cf5a5f9fa750",
}


def _kit(filename):
    return runpy.run_path(str(KIT / filename))


def _validate(invite, fingerprint, *, removing=False):
    keys = {
        "v",
        "kind",
        "profile",
        "name",
        "nonce",
        "client_key",
        "label",
        "expires",
        "accept_until",
    }
    if (
        type(invite) is not dict
        or invite.keys() != keys
        or type(invite["v"]) is not int
        or invite["v"] != 1
        or invite["kind"] != "ai"
        or not all(
            isinstance(invite[k], str) for k in ("profile", "name", "client_key", "nonce", "label")
        )
        or not re.fullmatch("[a-f0-9]{64}", invite["nonce"])
        or not invite["label"].isprintable()
        or not 1 <= len(invite["label"]) <= 64
        or type(invite["expires"]) is not int
        or type(invite["accept_until"]) is not int
        or not 0 < invite["accept_until"] <= invite["expires"] - 120
        or (not removing and time.time() >= invite["accept_until"])
        or invite["expires"] > time.time() + 30 * 86400 + 120
    ):
        raise ValueError("Invalid or expired AI pairing invitation.")
    return fingerprint(invite["client_key"])


def _account():
    entry = pwd.getpwuid(os.getuid())
    home = Path(entry.pw_dir)
    groups = {grp.getgrgid(g).gr_name for g in os.getgroups() + [entry.pw_gid]}
    if (
        os.getuid() == 0
        or os.geteuid() != entry.pw_uid
        or home != Path.home()
        or groups & {"sudo", "wheel", "admin", "docker", "lxd", "incus-admin", "disk", "root"}
    ):
        raise ValueError("Use a dedicated, unprivileged login on the helper.")
    return home


def _folder(path, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or path.resolve() != path
    ):
        raise ValueError("Check helper folder ownership, links and permissions.")


def _write(path, data):
    with path.open("xb") as stream:
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            if os.path.samestat(os.fstat(stream.fileno()), path.lstat()):
                path.unlink()
            raise


def _source(prompt, magic):
    path = Path(input(prompt).strip()).expanduser()
    st = path.lstat()
    if (
        not path.is_absolute()
        or path.resolve() != path
        or not stat.S_ISREG(st.st_mode)
        or st.st_uid not in (0, os.getuid())
        or st.st_mode & 0o6022
        or st.st_size <= len(magic)
    ):
        raise ValueError(
            "Use an absolute path to a regular file owned by you or root. "
            "Links, set-ID files and shared write access are unsupported."
        )
    if magic == b"\x7fELF" and not os.access(path, os.X_OK):
        raise ValueError("Choose an executable Linux llama-server.")
    with path.open("rb") as reader:
        if reader.read(len(magic)) != magic:
            raise ValueError("File format does not match this profile.")
    return path


def _inputs(profile):
    runtime = _source("Local llama-server path: ", b"\x7fELF")
    with runtime.open("rb") as stream:
        runner_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    print("Check this runtime SHA-256 against your trusted build:", runner_sha)
    files = {"runtime/llama-server": (runtime, runner_sha)}
    model = _source("Local model GGUF path (first file if split): ", b"GGUF")
    expected = HASHES.get(profile)
    if not expected:
        expected = input("Paste this GGUF's trusted SHA-256: ").strip().lower()
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError("The model needs a full SHA-256 checksum.")
    if profile in ("qwen4-35-iq3", "qwen4-35-iq4-cpu"):
        files[f"models/{profile}-00001-of-00002.gguf"] = (model, expected)
        files[f"models/{profile}-00002-of-00002.gguf"] = (
            _source("Local second GGUF path (IQ4_NL): ", b"GGUF"),
            HASHES["lookup"],
        )
    else:
        weights = "nine" if profile == "cpu" else profile
        files[f"models/{weights}.gguf"] = (model, expected)
    if profile in ("horizon-heretic", "horizon7-heretic"):
        files["models/horizon.jinja"] = (
            _source("Verified horizon.jinja path: ", b""),
            HASHES["template"],
        )
    return files


def _copy(source, dest, checksum):
    """Bounded memory. Verify the exact staged bytes before the service can start."""
    digest = hashlib.sha256()
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("Model source changed.")
        with dest.open("xb") as out:
            while chunk := src.read(2**20):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    if digest.hexdigest() != checksum:
        raise ValueError(f"Checksum mismatch for {dest.name}. No model started.")
    dest.chmod(0o700 if dest.name == "llama-server" else 0o600)


def _control(*args):
    run = subprocess.run(
        ["/usr/bin/systemctl", "--user", "--no-pager", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=40,
        text=True,
        check=False,
    )
    if run.returncode and not (args[0] == "show" and run.stdout.strip() == "not-found"):
        raise ValueError("Could not manage the worker's systemd user service.")
    return run.stdout.strip()


def _ready(root, invite):
    end = time.monotonic() + 240
    while time.monotonic() < end and time.time() < invite["accept_until"]:
        if (root / "run/model.sock").is_socket():
            try:
                request = subprocess.run(
                    ["/usr/bin/python3", "-I", str(root / "worker.py"), "request"],
                    input=b'{"type":"health"}',
                    capture_output=True,
                    timeout=6,
                    check=False,
                )
                body = json.loads(request.stdout)
                if (
                    not request.returncode
                    and isinstance(body, dict)
                    and body.get("version") == 1
                    and body.get("profile") == invite["profile"]
                    and body.get("expires") == invite["expires"]
                ):
                    return
            except (ValueError, subprocess.TimeoutExpired):
                pass
        if _control("show", "-p", "ActiveState", "--value", UNIT) == "failed":
            break
        time.sleep(2)
    raise ValueError("The worker did not become ready. Check runtime support and available memory.")


def _candidate(auth, line, *, removing=False):
    st = auth.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
        or st.st_nlink != 1
        or st.st_size > 2**20
        or os.listxattr(auth)
    ):
        raise ValueError("Use a private, unmanaged, ordinary authorized_keys file.")
    before = auth.read_bytes()
    if before and not before.endswith(b"\n"):
        raise ValueError("Check the last line of authorized_keys first.")
    verify = _kit("check_key.py")["verify"]
    if removing:
        after = b"".join(row for row in before.splitlines(keepends=True) if row != line)
        verify(after, before, line)
    else:
        after = before + line
        verify(before, after, line)
    return st, before, after


def _authorize(auth, line, stack, *, removing=False):
    st, before, after = _candidate(auth, line, removing=removing)
    edit = Path(tempfile.mkdtemp(dir=auth.parent, prefix="jarvis-ai-backup-"))
    _write(edit / "before", before)
    _write(edit / "after", after)
    (edit / "after").chmod(stat.S_IMODE(st.st_mode))
    current = auth.lstat()
    if (
        not os.path.samestat(current, st)
        or current.st_ctime_ns != st.st_ctime_ns
        or auth.read_bytes() != before
    ):
        raise ValueError("The SSH file changed during setup. Check it before retrying.")

    def undo():
        if auth.is_symlink() or auth.read_bytes() != after:
            raise ValueError("SSH settings changed. Check the saved private backup.")
        _write(edit / "restore", before)
        (edit / "restore").chmod(stat.S_IMODE(st.st_mode))
        os.replace(edit / "restore", auth)

    os.replace(edit / "after", auth)
    stack.callback(undo)
    print("Previous SSH file saved privately in", edit)


def _install(home, invite, bundle, files, receipt, login):
    with _kit("_identity.py")["locked_role"](home, "ai"):
        _install_locked(home, invite, bundle, files, receipt, login)


def _install_locked(home, invite, bundle, files, receipt, login):
    root = home / ".local/share/jarvis-agent"
    units = home / ".config/systemd/user"
    unit = units / UNIT
    drop = units / (UNIT + ".d")
    output = KIT / "jarvis-pair.json"
    for parent in (home, home / ".local", root.parent, home / ".config", units.parent, units):
        _folder(parent, create=parent != home)
    if (
        any(os.path.lexists(p) for p in (root, unit, drop, output))
        or _control("show", "-p", "LoadState", "--value", UNIT) != "not-found"
    ):
        raise ValueError("An installation or receipt already exists. Nothing will be replaced.")
    if time.time() >= invite["accept_until"]:
        raise ValueError("Pairing expired. Make a new kit.")
    # Check an existing login before copying large model files. The final
    # update independently rechecks ownership and the current file contents.
    auth = home / ".ssh/authorized_keys"
    if os.path.lexists(auth):
        _folder(auth.parent)
        _candidate(auth, bundle["worker/authorized_key"])
    if shutil.disk_usage(root.parent).free < 2**30 + sum(
        path.stat().st_size for path, _ in files.values()
    ):
        raise ValueError("Leave space for private model copies and at least one spare GiB.")
    with ExitStack() as rollback:
        root.mkdir(mode=0o700)
        rollback.callback(shutil.rmtree, root)
        for child in ("run", "models", "runtime"):
            (root / child).mkdir(mode=0o700)
        for source in ("worker.py", "profile", "authorized_key"):
            _write(root / source, bundle["worker/" + source])
        _write(root / "quick-ai.json", json.dumps(invite).encode())
        for dest, (src, checksum) in files.items():
            _copy(src, root / dest, checksum)
        rollback.callback(_control, "daemon-reload")
        drop.mkdir(mode=0o700)
        rollback.callback(shutil.rmtree, drop)
        _write(drop / "limits.conf", bundle["worker/limits.conf"])
        _write(unit, bundle["worker/" + UNIT])
        rollback.callback(unit.unlink)
        _control("daemon-reload")
        rollback.callback(_control, "stop", UNIT)
        _control("start", UNIT)
        _ready(root, invite)
        if time.time() >= invite["accept_until"]:
            raise ValueError("Pairing expired during startup.")
        _authorize(login(home), bundle["worker/authorized_key"], rollback)
        _write(output, json.dumps(receipt, indent=2).encode() + b"\n")
        rollback.pop_all()
    print("AI service is ready. Return only jarvis-pair.json to the laptop.")


def _remove(home, invite):
    """Revoke only this kit's key. Preserve worker files in a private retirement folder."""
    root = home / ".local/share/jarvis-agent"
    units = home / ".config/systemd/user"
    unit, drop = units / UNIT, units / (UNIT + ".d")
    auth = home / ".ssh/authorized_keys"
    for folder in (root, units, drop, auth.parent):
        _folder(folder)
    for path in (root / "quick-ai.json", root / "authorized_key", unit):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
            raise ValueError("Check the original installation before removing this worker.")
    line = (root / "authorized_key").read_bytes()
    if (
        json.loads((root / "quick-ai.json").read_bytes()) != invite
        or not line.endswith(f" {invite['client_key']} jarvis-{invite['name']}\n".encode())
        or unit.read_bytes() != (KIT / UNIT).read_bytes()
        or {p.name for p in drop.iterdir()} != {"limits.conf"}
        or _control("show", "-p", "FragmentPath", "--value", UNIT) != str(unit)
    ):
        raise ValueError("This kit no longer matches the installation. Review it manually.")
    if (
        input("Type REMOVE to stop this AI service, revoke its SSH key and keep a backup: ")
        != "REMOVE"
    ):
        raise ValueError("Removal cancelled.")
    _control("stop", UNIT)
    with ExitStack() as stack:
        _authorize(auth, line, stack, removing=True)
        stack.pop_all()
    backup = Path(tempfile.mkdtemp(prefix="jarvis-ai-retired-", dir=root.parent))
    print("Preserving files in", backup)
    for path in (unit, drop, root):
        path.rename(backup / path.name)
    _control("daemon-reload")
    print("AI helper removed. Forget its registration on the laptop as well.")


def main():
    if (
        sys.version_info < (3, 11)
        or sys.platform != "linux"
        or not sys.flags.isolated
        or sys.argv[1:] not in ([], ["--remove"])
    ):
        raise ValueError("Run python3 -I quick_ai.py on Linux with Python 3.11 or later.")
    os.umask(0o077)
    home = _account()
    identity = _kit("_identity.py")
    invite = json.loads((KIT / "invite.json").read_bytes())
    removing = sys.argv[1:] == ["--remove"]
    client = _validate(invite, identity["fingerprint"], removing=removing)
    if removing:
        return _remove(home, invite)
    identity["check_role"](home, "ai")
    profile = invite["profile"]
    target, key = identity["local_identity"]()
    host = identity["fingerprint"](key)
    builder = _kit("prepare.py")
    bundle = builder["contents"](
        invite["name"], target, invite["expires"], invite["client_key"], profile=profile
    )
    report = _kit("preflight.py")["report"](
        Path("/"), home, platform.machine(), len(os.sched_getaffinity(0)), profile
    )
    if report["review"] or report["active_worker_limits"]:
        print(*report["review"], sep="\n")
        raise ValueError("Resolve preflight warnings or use a separate unused helper.")
    print("New AI worker", invite["name"], "on", target, "with profile", profile)
    print("Ends", datetime.fromtimestamp(invite["expires"], UTC).isoformat())
    print("Compare this laptop key with the invitation in JARVIS:", client)
    print("Compare this helper host key when pairing on the laptop:", host)
    print("Use a dedicated non-admin account. Keep a separate maintenance login open.")
    print("Use only matching, trusted local files. The installer makes private copies.")
    files = _inputs(profile)
    if (
        input("Type INSTALL to start this model and add the expiring restricted SSH key: ")
        != "INSTALL"
    ):
        raise ValueError("Cancelled. No worker installed.")
    receipt = dict(
        v=1,
        kind="ai",
        name=invite["name"],
        nonce=invite["nonce"],
        target=target,
        host_key=key,
        token="0" * 64,
    )
    _install(home, invite, bundle, files, receipt, identity["check_login"])
    print("Verify this host fingerprint on the laptop:", host)


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        EOFError,
        subprocess.SubprocessError,
    ) as error:
        raise SystemExit(f"AI setup stopped. {error}") from None
