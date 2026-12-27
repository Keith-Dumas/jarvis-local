"""Local, two-sided onboarding for a restricted Linux worker.

Only public material leaves the laptop in a starter ZIP. A receipt cannot
initiate SSH until the owner confirms precisely the previewed host key.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import compute_metrics, compute_nodes
from .streaming import Cancelled

_LOCK = threading.RLock()
_VERIFYING = threading.Lock()
_FILES = {"invite.json", "key", "key.pub"}
_RFC_KEY = b"\0\0\0\x0bssh-ed25519\0\0\0\x20"
_INVALID = "Use the original pairing file from this PC’s current setup."
_STORAGE = "Check the owner and private permissions of the local pairing folder."


def fingerprint(key: str) -> str:
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("Use the ED25519 public key from this helper.")
    raw = base64.b64decode(key.split()[1], validate=True)
    if not raw.startswith(_RFC_KEY) or len(raw) != len(_RFC_KEY) + 32:
        raise ValueError("Invalid ED25519 key.")
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")


def asset_path(relative: str) -> Path:
    """Only called with trusted kit filenames from this package."""
    if not re.fullmatch(r"(?:[a-z0-9_]+/)*[A-Za-z0-9_-]+\.(?:md|py|service|sh)", relative):
        raise ValueError("Unknown helper file.")
    project = Path(__file__).resolve().parents[2]
    folder = (
        project / "deploy"
        if (project / "pyproject.toml").is_file()
        else (Path(sys.prefix) / "share/jarvis/deploy")
    )
    path = folder / relative
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 2**20 and path.resolve() == path:
            return path
    except OSError:
        pass
    raise ValueError("Reinstall JARVIS with its Linux helper files.")


def asset(relative: str) -> bytes:
    return asset_path(relative).read_bytes()


def _json(raw):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError
        return data

    try:
        value = json.loads(raw, object_pairs_hook=unique)
        if type(value) is dict:
            return value
    except (ValueError, TypeError, RecursionError):
        pass
    raise ValueError(_INVALID)


def _private_file(path):
    stamp = compute_nodes.private(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        data = f.read(8193)
    if len(data) > 8192 or compute_nodes.private(path) != stamp:
        raise ValueError(_STORAGE)
    return data


def _save(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _pending(home, kind, name, create=False):
    if kind not in ("ai", "compute", "docs") or not compute_nodes.valid_name(name):
        raise ValueError("Use a short lowercase PC name starting with a letter.")
    home = Path(home)
    for path in (home, home / "quick-pc", home / "quick-pc" / kind):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        compute_nodes.private(path, True)
    return home / "quick-pc" / kind / name


def _identity(path):
    # A pending/installed key which was replaced must not be used or removed.
    key = _private_file(path / "key")
    public = _private_file(path / "key.pub")
    return hashlib.sha256(key + b"\0" + public).hexdigest()


def _invite(path, kind):
    compute_nodes.private(path, True)
    if {p.name for p in path.iterdir()} != _FILES:
        raise ValueError(_STORAGE)
    info = _json(_private_file(path / "invite.json"))
    if info.pop("local_key", None) != _identity(path):
        raise ValueError(_STORAGE)
    expected = {"v", "kind", "name", "nonce", "client_key", "label", "expires", "accept_until"}
    if kind == "ai":
        expected.add("profile")
    if kind == "docs" and "hub_ip" in info:
        # Older kits can still be paired and retired. Recovery needs the
        # original address that the remote SSH authorization restricts.
        expected.add("hub_ip")
        compute_nodes.check_target(f"hub@{info['hub_ip']}")
    if (
        info.keys() != expected
        or type(info["v"]) is not int
        or info["v"] != 1
        or info["kind"] != kind
        or info["name"] != path.name
        or not isinstance(info["nonce"], str)
        or not re.fullmatch("[a-f0-9]{64}", info["nonce"])
        or type(info["accept_until"]) is not int
        or type(info["expires"]) is not int
        or not info["accept_until"] <= info["expires"] - 120
        or not isinstance(info["label"], str)
        or not info["label"].isprintable()
        or not 1 <= len(info["label"]) <= 64
        or (kind == "ai" and not isinstance(info["profile"], str))
    ):
        raise ValueError(_INVALID)
    fingerprint(info["client_key"])
    if not _private_file(path / "key") or not _private_file(path / "key.pub").startswith(
        info["client_key"].encode() + b" "
    ):
        raise ValueError(_INVALID)
    return info


def retire(path):
    """Remove only files created by this installer, never recurse through user paths."""
    with _LOCK:
        _invite(path, path.parent.name)
        for name in ("key", "key.pub", "invite.json"):
            (path / name).unlink()
        path.rmdir()


def mint(home, kind, name, label, days, confirmed, *, profile=None, hub_ip=None):
    """Make a temporary restricted identity. This step has no network effects."""
    if confirmed is not True:
        raise ValueError("Confirm that you want to prepare one helper.")
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("Choose between 1 and 30 days.")
    if not isinstance(label, str) or not label.isprintable() or len(label) > 64:
        raise ValueError("Use a short display name.")
    if kind == "ai" and not isinstance(profile, str):
        raise ValueError("Choose an AI profile.")
    if kind != "ai" and profile is not None:
        raise ValueError("This helper supports compression only.")
    if hub_ip is not None:
        if kind != "docs":
            raise ValueError("This helper does not use a document checker address.")
        compute_nodes.check_target(f"hub@{hub_ip}")
    with _LOCK:
        try:
            path = _pending(home, kind, name, create=True)
            label = label.strip() or name
            now = int(time.time())
            count = 0
            for child in path.parent.iterdir():
                if not compute_nodes.valid_name(child.name):
                    continue
                old = _invite(child, kind)
                if old["accept_until"] <= now:
                    retire(child)
                elif child == path:
                    raise ValueError(
                        "A kit for this name is waiting. Download it again in Add PC or choose another name."
                    )
                else:
                    count += 1
            if count >= compute_nodes.MAX_WORKERS:
                raise ValueError("Finish a pending setup before creating another kit.")
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                stage = Path(tmp) / "identity"
                stage.mkdir(mode=0o700)
                subprocess.run(
                    [
                        "/usr/bin/ssh-keygen",
                        "-q",
                        "-t",
                        "ed25519",
                        "-N",
                        "",
                        "-C",
                        "jarvis-helper",
                        "-f",
                        str(stage / "key"),
                    ],
                    check=True,
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                (stage / "key.pub").chmod(0o600)
                key = " ".join(_private_file(stage / "key.pub").decode().split()[:2])
                fingerprint(key)
                doc = dict(
                    v=1,
                    kind=kind,
                    name=name,
                    label=label,
                    client_key=key,
                    nonce=secrets.token_hex(32),
                    expires=now + days * 86400,
                    accept_until=now + min(86400, days * 86400 - 120),
                )
                if kind == "ai":
                    doc["profile"] = profile
                if hub_ip is not None:
                    doc["hub_ip"] = hub_ip
                _save(
                    stage / "invite.json",
                    json.dumps(dict(doc, local_key=_identity(stage))).encode(),
                )
                if os.path.lexists(path):
                    raise ValueError("A setup with this name already exists.")
                stage.rename(path)
                return doc
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Check ssh-keygen and the private pairing folder.") from None


def archive(invite, files):
    """Return only selected files and the public invitation for an owner download."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("invite.json", json.dumps(invite))
        if "__main__.py" in files:
            raise ValueError("__main__.py is added automatically.")
        for filename, data in files.items():
            if not re.fullmatch(
                r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:py|md|txt|service|sh)", filename
            ):
                raise ValueError("Unexpected helper filename.")
            z.writestr(filename, data)
        z.writestr("__main__.py", Path(__file__).with_name("kit_launcher.py").read_bytes())
    return {
        "name": invite["name"],
        "fingerprint": fingerprint(invite["client_key"]),
        "expires": invite["expires"],
        "accept_until": invite["accept_until"],
        "zip_base64": base64.b64encode(output.getvalue()).decode(),
    }


def _waiting_card(path, invite):
    """Display only public facts. The nonce and local key stay out of the PC list."""
    if invite["accept_until"] <= time.time():
        raise ValueError("Pairing expired. Create another setup kit.")
    if invite["kind"] == "docs" and "hub_ip" not in invite:
        raise ValueError("This older kit needs its original pairing file.")
    stamps = tuple(compute_nodes.private(path / f) for f in sorted(_FILES))
    bound = json.dumps([invite, stamps], sort_keys=True).encode()
    return dict(
        {
            k: invite[k]
            for k in ("name", "label", "kind", "expires", "accept_until", "profile")
            if k in invite
        },
        fingerprint=fingerprint(invite["client_key"]),
        revision=hashlib.sha256(bound).hexdigest(),
    )


def waiting(home, kind):
    """Unexpired invitations only. Opening Add PC cannot retire or rotate a key."""
    with _LOCK:
        try:
            root = _pending(home, kind, "waiting").parent
            cards = []
            for path in root.iterdir():
                if not compute_nodes.valid_name(path.name):
                    continue
                try:
                    cards.append(_waiting_card(path, _invite(path, kind)))
                except (ValueError, OSError):
                    continue
                if len(cards) >= compute_nodes.MAX_WORKERS:
                    break
            return sorted(cards, key=lambda c: c["name"])
        except (OSError, ValueError):
            return []


def _waiting_kit(monitor, kind, name, revision, confirmed):
    """Resolve an exact pending card while the caller holds the pairing lock."""
    if confirmed is not True or not isinstance(revision, str):
        raise ValueError("Confirm the waiting setup kit first.")
    path = _pending(monitor.home.parent, kind, name)
    invite = _invite(path, kind)
    if revision != _waiting_card(path, invite)["revision"]:
        raise ValueError("This kit changed. Refresh the list and try again.")
    return path, invite


def cancel(monitor, kind, *, name, revision, confirmed):
    """Retire an unpaired local key only. In-flight accepts must recheck it before saving."""
    with _LOCK:
        try:
            path, _ = _waiting_kit(monitor, kind, name, revision, confirmed)
            retire(path)
        except OSError:
            raise ValueError("Check the waiting list and private pairing folder.") from None
    return dict(message="Setup cancelled on this computer. The old pairing file cannot connect.")


def recover(monitor, kind, pack, *, name, revision, confirmed):
    """Repackage the original invitation without replacing keys or extending access."""
    with _LOCK:
        try:
            path, invite = _waiting_kit(monitor, kind, name, revision, confirmed)
            result = pack(monitor, invite)
            if _waiting_card(path, _invite(path, kind))["revision"] != revision:
                raise ValueError("This kit changed. Refresh the list and try again.")
            return result
        except OSError:
            raise ValueError("This kit is unavailable. Refresh the list and try again.") from None


def _check_document_login(home, target):
    """AI and Compute kits cannot reuse an enrolled document checker's login."""
    root = Path(home) / "utilities"
    if not os.path.lexists(root):
        return
    compute_nodes.private(root, True)
    devices = root / "devices"
    if not os.path.lexists(devices):
        return
    compute_nodes.private(devices, True)
    for folder in devices.iterdir():
        if compute_nodes.valid_name(folder.name):
            item, _, _ = compute_nodes.read_registration(root, folder.name, (["document-audit"],))
            if item["target"] == target:
                raise ValueError("Use a separate account for document checks.")


def pairing(home, kind, receipt):
    """Validate local provenance and bind the UI decision to the exact receipt and key."""
    if not isinstance(receipt, str) or not 1 <= len(receipt) <= 4096 or not receipt.isascii():
        raise ValueError(_INVALID)
    data = _json(receipt)
    if (
        data.keys() != {"v", "kind", "name", "nonce", "target", "host_key", "token"}
        or type(data["v"]) is not int
        or data["v"] != 1
        or data["kind"] != kind
        or not all(isinstance(v, str) for k, v in data.items() if k != "v")
        or not re.fullmatch("[a-f0-9]{64}", data["nonce"])
        or not re.fullmatch("[a-f0-9]{64}", data["token"])
        or (kind == "ai") != (data["token"] == "0" * 64)
    ):
        raise ValueError(_INVALID)
    with _LOCK:
        try:
            path = _pending(home, kind, data["name"])
            info = _invite(path, kind)
            if info["nonce"] != data["nonce"] or info["client_key"] == data["host_key"]:
                raise ValueError(_INVALID)
            if info["accept_until"] <= time.time():
                raise ValueError("The pairing window ended. Create a new kit.")
            compute_nodes.check_new_target(home, data["target"])
            if kind != "docs":
                _check_document_login(home, data["target"])
            if data["target"].startswith("root@"):
                raise ValueError("Use a regular account on the helper.")
            digest = hashlib.sha256(receipt.encode() + json.dumps(info, sort_keys=True).encode())
            digest.update(_private_file(path / "key"))
            public = dict(
                name=info["name"],
                label=info["label"],
                target=data["target"],
                expires=info["expires"],
                fingerprint=fingerprint(data["host_key"]),
                revision=digest.hexdigest(),
            )
            return public, data, path
        except OSError:
            raise ValueError("No waiting kit matches this file. Check the PC name.") from None


def pin_options(path: Path, target: str, *, expected=None) -> list[str]:
    """One explicitly pinned host. Never add keys or consult the owner's SSH trust database."""
    host = compute_nodes.check_target(target).split("@")[1]
    try:
        compute_nodes.private(path.parent, True)
        line = _private_file(path).decode("ascii")
        key = line.removeprefix(host + " ").removesuffix("\n")
        if fingerprint(key) != expected and expected is not None:
            raise ValueError("The helper host key changed.")
        if line != f"{host} {key}\n" or not re.fullmatch(r"/[A-Za-z0-9_./ -]+", str(path)):
            raise ValueError("Check the helper host key.")
    except (UnicodeError, OSError):
        raise ValueError("Check the helper host key.") from None
    return [
        '-oUserKnownHostsFile="' + str(path) + '"',
        "-oGlobalKnownHostsFile=/dev/null",
        "-oHostKeyAlgorithms=ssh-ed25519",
        "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no",
        "-oPreferredAuthentications=publickey",
    ]


def _space(monitor, name, target=None):
    if not compute_nodes.valid_name(name):
        raise ValueError("Pick a PC name starting with a lowercase letter.")
    if monitor.closed.is_set():
        raise ValueError("Compute is closing.")
    agents = getattr(monitor.team, "registry", None)
    if target and agents and any(x["target"] == target for x in agents.registrations()):
        raise ValueError("Use a separate account for AI and Compute.")
    root = monitor.home
    if not os.path.lexists(root):
        return
    compute_nodes.private(root, True)
    devices = root / "devices"
    if not os.path.lexists(devices):
        return
    compute_nodes.private(devices, True)
    if os.path.lexists(devices / name) or compute_nodes.role_held(root, name):
        raise ValueError("Choose a new PC name. Existing setups cannot be overwritten.")
    count = 0
    for path in devices.iterdir():
        if not compute_nodes.valid_name(path.name):
            continue
        item = monitor.registry._read(path.name)
        if target and item["target"].split("@")[1] == target.split("@")[1]:
            raise ValueError("This address is already registered for Compute.")
        count += 1
    if count >= compute_nodes.MAX_WORKERS:
        raise ValueError("All eight Compute slots are in use.")


def _assets(monitor, name):
    _space(monitor, name)
    return {
        "quick_pc.py": asset("quick_pc.py"),
        "START_HERE.md": asset("QUICK_PC.md"),
        "enroll.py": asset("compute/enroll.py"),
        "worker.py": asset("compute/worker.py"),
        "compute_metrics.py": Path(compute_metrics.__file__).read_bytes(),
    }


def repack(monitor, invite):
    return archive(invite, _assets(monitor, invite["name"]))


def prepare(monitor, *, name, label="", days=7, confirmed):
    """Prepare one private download. No worker contact or new registrations."""
    with _LOCK:
        try:
            files = _assets(monitor, name)
            invite = mint(monitor.home.parent, "compute", name, label, days, confirmed)
            return archive(invite, files)
        except OSError:
            raise ValueError("Check the Compute directory and Linux kit installation.") from None


def preview(monitor, *, receipt):
    public, _, _ = pairing(monitor.home.parent, "compute", receipt)
    try:
        _space(monitor, public["name"], public["target"])
    except OSError:
        raise ValueError(_STORAGE) from None
    return public


class _Gate:
    def __init__(self, monitor):
        self.monitor = monitor
        self.generation = monitor.stop_generation
        self.access = monitor.team.remote_access()

    def is_set(self):
        m = self.monitor
        return (
            m.closed.is_set()
            or self.generation != m.stop_generation
            or self.access.is_set()
            or m._stopped()
        )

    def check(self):
        if self.is_set():
            raise ValueError("Resume Compute and remote access before verifying a helper.")


def _stage(root, public, data, pending, profile="compression"):
    """The live registry cannot see a staged kit until a pinned probe succeeds."""
    base = root / "devices" / public["name"]
    base.parent.mkdir(mode=0o700)
    base.mkdir(mode=0o700)
    doc = dict(
        id=public["name"],
        label=public["label"],
        target=public["target"],
        quick_pin=public["fingerprint"],
        quick_key=_identity(pending),
        profiles=[profile],
        token=data["token"],
        expires=public["expires"],
    )
    pin = public["target"].split("@")[1] + " " + data["host_key"] + "\n"
    _save(base / "known_hosts", pin.encode("ascii"))
    _save(base / "device.json", json.dumps(doc).encode())
    for filename in ("key", "key.pub"):
        _save(base / filename, _private_file(pending / filename))
    return base


def _verify(root, item, gate):
    try:
        result, _, _ = compute_nodes.exchange(root, item, {"type": "telemetry"}, gate, 7)
        if type(result) is not dict or result.keys() != {"telemetry"}:
            raise ValueError
        sample = compute_metrics.normalize(result["telemetry"])
        if not sample["threads"] or not sample["ram_total_mib"]:
            raise ValueError
        return sample
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        OverflowError,
        subprocess.SubprocessError,
        Cancelled,
    ):
        gate.check()
        raise ValueError(
            "Could not verify this helper. Check its SSH service, address and host key, then retry."
        ) from None


def accept(monitor, *, receipt, revision, confirmed):
    if confirmed is not True or not isinstance(revision, str):
        raise ValueError("Confirm the helper address and host key first.")
    if not _VERIFYING.acquire(blocking=False):
        raise ValueError("Another Compute helper is being checked.")
    try:
        home = monitor.home.parent
        gate = _Gate(monitor)
        gate.check()
        with tempfile.TemporaryDirectory(dir=home) as directory:
            root = Path(directory)
            with _LOCK:
                public, data, pending = pairing(home, "compute", receipt)
                if public["revision"] != revision:
                    raise ValueError("The pairing file changed. Preview it again.")
                name = public["name"]
                _space(monitor, name, public["target"])
                base = _stage(root, public, data, pending)
                item, stamp, _ = compute_nodes._load(root, name)
            # Do not hold a scheduler lock over an SSH connection.
            sample = _verify(root, item, gate)
            with _LOCK, monitor.lock, monitor.team.lock, monitor.registry.lock:
                gate.check()
                if (
                    pairing(home, "compute", receipt)[0] != public
                    or compute_nodes._load(root, name)[1] != stamp
                ):
                    raise ValueError("The pairing was changed. Preview it again.")
                _space(monitor, name, public["target"])
                for folder in (monitor.home, monitor.home / "devices"):
                    folder.mkdir(mode=0o700, exist_ok=True)
                    compute_nodes.private(folder, True)
                base.rename(monitor.home / "devices" / name)
                monitor.cache.pop(name, None)
                message = "Verified hardware readings. Use Compute to queue a compression test."
                if sample["cpu_c"] is None or sample["threads"] < 4:
                    message = "Hardware readings verified. Benchmarks need CPU temperature and four logical CPUs."
                try:
                    retire(pending)
                except (OSError, ValueError):
                    message += " Check the old local pairing folder before reusing this name."
                return dict(name=name, label=public["label"], message=message)
    except PermissionError:
        raise ValueError(
            "Check local permissions and resume remote access before pairing."
        ) from None
    except OSError:
        raise ValueError(_STORAGE) from None
    finally:
        _VERIFYING.release()


def _installed(root, name, profile):
    item, stamp, _ = compute_nodes.read_registration(root, name, ([profile],))
    path = root / "devices" / name
    if "quick_pin" not in item or compute_nodes.role_held(root, name):
        raise ValueError("This is not a removable quick helper.")
    files = {"key", "key.pub", "device.json", "known_hosts"}
    if not item["enabled"]:
        files.add("paused")
    if {p.name for p in path.iterdir()} != files:
        raise ValueError("There are other files in this helper directory.")
    pub = _private_file(path / "key.pub").decode("ascii").rstrip("\n")
    if not pub.endswith(" jarvis-helper"):
        raise ValueError("Cannot verify the original helper key.")
    fingerprint(pub.removesuffix(" jarvis-helper"))
    current = tuple((f, compute_nodes.private(path / f)) for f in sorted(files))
    revision = hashlib.sha256(repr((stamp, current)).encode()).hexdigest()
    return dict(
        name=name,
        label=item["label"],
        expires=item["expires"],
        enabled=item["enabled"] and item["expires"] > time.time(),
        revision=revision,
    )


def _remove_local(root, name, profile, current):
    # Only unlink verified generated files. Never recurse through user folders.
    path = root / "devices" / name
    files = ["key", "key.pub", "known_hosts", "device.json"]
    if (path / "paused").exists():
        files.append("paused")
    if _installed(root, name, profile) != current:
        raise ValueError("The helper changed. Refresh before forgetting it.")
    for filename in files:
        (path / filename).unlink()
    path.rmdir()


def registered(monitor):
    """Only complete kits are eligible for local retirement."""
    rows = []
    for item, _ in monitor.registry._snapshots():
        if "quick_pin" in item:
            try:
                rows.append(_installed(monitor.home, item["id"], "compression"))
            except (ValueError, OSError, KeyError, RecursionError, TypeError):
                continue
    return rows


def forget(monitor, *, name, revision, confirmed):
    if confirmed is not True or not compute_nodes.valid_name(name):
        raise ValueError("Confirm which local helper you want to forget.")
    try:
        with _LOCK, monitor.lock, monitor.registry.lock:
            current = _installed(monitor.home, name, "compression")
            worker = monitor.workers.get(name)
            if (
                monitor.closed.is_set()
                or current["revision"] != revision
                or current["enabled"]
                or monitor.switching == name
                or monitor.pool.active_device() == name
                or (worker and worker.active_device())
            ):
                raise ValueError(
                    "Pause this helper, finish its jobs and refresh before forgetting it."
                )
            _remove_local(monitor.home, name, "compression", current)
            monitor.cache.pop(name, None)
            return dict(
                name=name,
                label=current["label"],
                message=(
                    "Removed the local key. Run python3 -I quick_pc.py --remove on the helper to revoke it there."
                ),
            )
    except (OSError, KeyError, TypeError, RecursionError):
        raise ValueError(
            "Cannot verify the original helper files. No other PC was changed."
        ) from None
