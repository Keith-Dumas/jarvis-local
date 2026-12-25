"""Run a single, user-approved, tool-free Codex turn against a personal ChatGPT plan.

Codex owns authentication. Bubblewrap mounts the native CLI and the login read-only.
The isolated home, logs and working directory are discarded with each subprocess.
No caller-supplied command, endpoint, account, model or API key is accepted.
"""

import hmac
import json
import math
import os
import platform
import re
import secrets
import select
import signal
import stat
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .streaming import Cancelled

_LOGIN = "Sign in to the local Codex CLI with ChatGPT using codex login."
_INSTALL = "Install a current native Codex CLI and Bubblewrap on Linux for subscription access."
_CHECK = "Could not verify included Codex usage. Check your login, connection and plan limits."
_LIMIT = "Included Codex usage is unavailable or credits could be used. Try Laptop leads."
_FAILURE = "Codex could not finish this task. Check your usage before trying again."
_ISOLATION = "Codex could not confirm tool isolation. Check your CLI version and Bubblewrap."
_IDENTITY_KEY = secrets.token_bytes(32)
_ENV = {
    "HOME": "/home/fixture/user",
    "CODEX_HOME": "/home/fixture/user/.codex",
    "LANG": "C.UTF-8",
    "PATH": "/bin",
}
_SERVER = (
    "app-server",
    "--stdio",
    "--strict-config",
    "-c",
    'forced_login_method="chatgpt"',
    "-c",
    'model_provider="openai"',
    "-c",
    'web_search="disabled"',
    "-c",
    'approval_policy="never"',
    "-c",
    'sandbox_mode="read-only"',
    "-c",
    'history.persistence="none"',
    "-c",
    "project_doc_max_bytes=0",
    "-c",
    "agents.enabled=false",
    "-c",
    "analytics.enabled=false",
    *[
        arg
        for feature in (
            "shell_tool",
            "hooks",
            "plugins",
            "memories",
            "apps",
            "image_generation",
            "computer_use",
            "unified_exec",
            "shell_snapshot",
            "browser_use",
            "multi_agent_v2",
            "view_image",
        )
        for arg in ("--disable", feature)
    ],
)


class _Blocked(Exception):
    """Only constant messages can leave the subprocess boundary."""


def _binary(home):
    # The systemd user service may not inherit the editor's PATH. Never search
    # arbitrary PATH entries or run package-manager scripts with the user's login.
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    if not arch or not os.access("/usr/bin/bwrap", os.X_OK):
        raise _Blocked(_INSTALL)
    # Never hide an administrator's host controls inside the isolated home.
    if any(
        (Path("/etc/codex") / name).exists()
        for name in ("requirements.toml", "config.toml", "managed_config.toml")
    ):
        raise _Blocked("This isolated Codex connection does not support managed installations.")
    locations = []
    for prefix in (Path("/usr"), Path("/usr/local"), home / ".local", home / ".codex"):
        locations.append(prefix / "bin/codex")
        # Native binary distributed by npm. Do not use the Node wrapper, which
        # expects an ambient PATH and access to other installed packages.
        package = prefix / "lib/node_modules/@openai/codex"
        target = platform.machine() + "-unknown-linux-musl"
        for root in (package, package / f"node_modules/@openai/codex-linux-{arch}"):
            locations.append(root / "vendor" / target / "bin/codex")
            locations.append(root / "vendor" / target / "codex/codex")
    editors = home / ".vscode/extensions"
    locations += sorted(
        editors.glob(f"openai.chatgpt-*-linux-{arch}/bin/linux-{platform.machine()}/codex"),
        reverse=True,
    )
    for path in locations:
        if path.is_file() and not path.is_symlink() and os.access(path, os.X_OK):
            resolved = path.resolve(strict=True)
            if resolved == path and all(_trusted_folder(p) for p in path.parents):
                return path
    raise _Blocked(_INSTALL)


def _trusted_folder(path):
    info = path.stat()
    if info.st_uid not in {os.getuid(), 0} or info.st_mode & 0o002:
        return False
    return (info.st_mode & 0o020) == 0 or (info.st_uid, info.st_gid) == (os.getuid(), os.getgid())


def _pin(stack, path, *, login=False):
    # O_PATH cannot read credential bytes. Pin the same inode for login status
    # and generation even if the user switches accounts while the worker runs.
    try:
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    except OSError:
        raise _Blocked(_LOGIN if login else _INSTALL) from None
    stack.callback(os.close, fd)
    meta = os.fstat(fd)
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_uid not in ({os.getuid()} if login else {os.getuid(), 0})
        or meta.st_mode & (0o077 if login else 0o022)
        or (login and meta.st_nlink != 1)
    ):
        raise _Blocked(_LOGIN if login else _INSTALL)
    return fd


def _spawn(fds, login):
    binary, auth = fds
    argv = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--cap-drop",
        "ALL",
        "--hostname",
        "jarvis",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/home",
        "--tmpfs",
        "/tmp",
        "--dir",
        _ENV["CODEX_HOME"],
        "--dir",
        "/work",
        "--chdir",
        "/work",
        "--ro-bind-fd",
        str(binary),
        "/bin/codex",
        "--ro-bind-fd",
        str(auth),
        _ENV["CODEX_HOME"] + "/auth.json",
    ]
    if not login:
        # Only the official provider client gets network access. The thread
        # itself must attest to an empty tool set and no working environment.
        argv.append("--share-net")
        for path in ("/etc/resolv.conf", "/etc/ssl/certs/ca-certificates.crt"):
            argv.extend(("--ro-bind", path, path))
    argv.extend(("/bin/codex", *(("login", "status") if login else _SERVER)))
    return subprocess.Popen(
        argv,
        cwd="/",
        env=_ENV,
        pass_fds=fds,
        start_new_session=True,
        bufsize=0,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if login else subprocess.DEVNULL,
    )


def _active(cancel, end):
    if not math.isfinite(end) or time.monotonic() >= end or (cancel and cancel.is_set()):
        raise Cancelled("Codex request stopped.")


@contextmanager
def _process(fds, *, login=False):
    with _spawn(fds, login) as proc:
        try:
            os.set_blocking(proc.stdin.fileno(), False)
            os.set_blocking(proc.stdout.fileno(), False)
            yield proc
        finally:
            # The PID namespace and die-with-parent also terminate descendants.
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


class _Channel:
    """Bounded, interruptible JSON Lines over the app server's private pipes."""

    def __init__(self, proc, cancel, end):
        self.proc, self.cancel, self.end = proc, cancel, end
        self.pending = bytearray()
        self.read_budget = 4 * 1024 * 1024
        self.sequence = 0

    def _read(self):
        while True:
            _active(self.cancel, self.end)
            if select.select([self.proc.stdout], [], [], 0.05)[0]:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                self.read_budget -= len(chunk)
                if self.read_budget < 0:
                    raise _Blocked(_FAILURE)
                return chunk

    def check_login(self):
        self.read_budget = 4096
        while chunk := self._read():
            self.pending.extend(chunk)
        while self.proc.poll() is None:
            _active(self.cancel, self.end)
            time.sleep(0.01)
        if self.pending.startswith(b"bwrap:"):
            raise _Blocked(_ISOLATION)
        if self.proc.returncode or self.pending.strip() != b"Logged in using ChatGPT":
            raise _Blocked(_LOGIN)

    def event(self):
        _active(self.cancel, self.end)
        while b"\n" not in self.pending:
            chunk = self._read()
            if not chunk or len(self.pending) > 512 * 1024:
                raise _Blocked(_FAILURE)
            self.pending.extend(chunk)
        line, _, self.pending = self.pending.partition(b"\n")
        event = json.loads(line.decode())
        # Never service any server-to-client request for tools, auth or approvals.
        if not isinstance(event, dict) or ("id" in event and "method" in event):
            raise _Blocked(_ISOLATION)
        return event

    def call(self, method, **params):
        message = dict(method=method, params=params)
        if method != "initialized":
            self.sequence += 1
            message["id"] = self.sequence
        payload = memoryview(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        if len(payload) > 256 * 1024:
            raise _Blocked("Shorten the text for Codex.")
        while payload:
            _active(self.cancel, self.end)
            if select.select([], [self.proc.stdin], [], 0.05)[1]:
                payload = payload[os.write(self.proc.stdin.fileno(), payload) :]
        if "id" not in message:
            return
        while True:
            event = self.event()
            if event.get("method") and "id" not in event:
                if event["method"] in ("error", "turn/completed") or (
                    event["method"] == "account/updated" and method != "account/read"
                ):
                    raise _Blocked(_FAILURE)
                continue
            if (
                event.get("error")
                or type(event.get("id")) is not int
                or event["id"] != self.sequence
                or not isinstance(event.get("result"), dict)
            ):
                raise _Blocked(_ISOLATION if method == "thread/start" else _FAILURE)
            return event["result"]


def _identity(channel):
    account = channel.call("account/read", refreshToken=False)
    profile = account.get("account") or {}
    if profile.get("type") != "chatgpt" or profile.get("planType") not in {
        "plus",
        "pro",
        "prolite",
        "promax",
    }:
        raise _Blocked("Connect a personal ChatGPT Plus or Pro account in Codex.")
    limits = channel.call(
        "account/rateLimits/read", excludeResetCreditDetails=True, supportsLunaReserve=False
    )
    snapshot = limits["rateLimits"]
    credits = snapshot.get("credits") or {}
    if (
        limits.get("ordinaryUsageAllowed") is not True
        or snapshot != (limits.get("rateLimitsByLimitId") or {}).get("codex")
        or snapshot.get("rateLimitReachedType") is not None
        or snapshot.get("spendControlReached") not in (None, False)
        or credits.get("hasCredits") is not False
        or credits.get("unlimited") is not False
        or (
            credits.get("balance") is not None
            and not re.fullmatch(r"0(?:\.0+)?", credits["balance"])
        )
    ):
        raise _Blocked(_LIMIT)
    for window in ("primary", "secondary"):
        if window == "secondary" and snapshot.get(window) is None:
            continue
        used = snapshot[window]["usedPercent"]
        if type(used) is not int or not 0 <= used < 100:
            raise _Blocked(_LIMIT)
    identity = [account.get("userId"), limits.get("accountId"), profile["planType"]]
    if not all(isinstance(value, str) and value for value in identity):
        raise _Blocked(_CHECK)
    return hmac.digest(_IDENTITY_KEY, json.dumps(identity).encode(), "sha256").hex()


def _thread(channel, instructions):
    result = channel.call(
        "thread/start",
        ephemeral=True,
        isolatedDynamicTools=True,
        dynamicTools=[],
        environments=[],
        baseInstructions="Answer from the supplied text only. No tools or actions.",
        developerInstructions=instructions,
        cwd="/work",
        sandbox="read-only",
        approvalPolicy="never",
        modelProvider="openai",
        allowProviderModelFallback=False,
    )
    thread = result.get("thread", {})
    if (
        result.get("isolatedDynamicTools") is not True
        or result.get("modelProvider") != "openai"
        or result.get("serviceTier") is not None
        or result.get("approvalPolicy") != "never"
        or result.get("sandbox") != {"type": "readOnly", "networkAccess": False}
        or result.get("instructionSources") != []
        or thread.get("ephemeral") is not True
        or thread.get("environments") != []
        or not isinstance(thread.get("id"), str)
        or not thread["id"].strip()
    ):
        raise _Blocked(_ISOLATION)
    return thread["id"]


def _reply(channel, thread_id, prompt):
    turn = channel.call(
        "turn/start",
        threadId=thread_id,
        environments=[],
        effort="low",
        input=[{"type": "text", "text": prompt}],
    )["turn"]["id"]
    # Missing event IDs must never match a malformed turn/start response.
    if not isinstance(turn, str) or not turn.strip():
        raise _Blocked(_FAILURE)
    answer, usage = None, {}
    while True:
        event = channel.event()
        method, params = event.get("method"), event.get("params") or {}
        if method in {"error", "account/updated"}:
            raise _Blocked(_FAILURE)
        if params.get("threadId") != thread_id:
            continue
        if method == "turn/completed":
            completed = params["turn"]
            if (
                completed["id"] != turn
                or completed["status"] != "completed"
                or completed.get("error")
            ):
                raise _Blocked(_FAILURE)
            break
        if params.get("turnId") != turn:
            continue
        if method == "thread/tokenUsage/updated":
            usage = params["tokenUsage"]["total"]
        if method in ("item/started", "item/completed"):
            item = params["item"]
            if item["type"] not in ("userMessage", "reasoning", "agentMessage"):
                raise _Blocked(_ISOLATION)
            if (
                method == "item/completed"
                and item["type"] == "agentMessage"
                and item.get("phase") in (None, "final_answer")
            ):
                answer = item["text"].strip()
    if not answer or len(answer) > 32768 or "\x00" in answer:
        raise _Blocked(_FAILURE)
    answer.encode()

    def count(field):
        n = usage.get(field)
        return n if type(n) is int and 0 <= n <= 2**53 - 1 else None

    return dict(
        answer=answer, input_tokens=count("inputTokens"), generated_tokens=count("outputTokens")
    )


def _run(*, account, cancel, deadline, identity=None, instructions="Check readiness.", prompt=None):
    _active(cancel, deadline)
    with ExitStack() as stack:
        home = Path.home()
        fds = (_pin(stack, _binary(home)), _pin(stack, home / ".codex/auth.json", login=True))
        with _process(fds, login=True) as proc:
            _Channel(proc, cancel, deadline).check_login()
        if not account:
            return {}
        _active(cancel, deadline)
        with _process(fds) as proc:
            channel = _Channel(proc, cancel, deadline)
            channel.call(
                "initialize",
                clientInfo=dict(name="jarvis_local", title="JARVIS Local", version="2"),
                capabilities=dict(experimentalApi=True),
            )
            channel.call("initialized")
            verified = _identity(channel)
            if prompt is not None and not hmac.compare_digest(verified, identity):
                raise _Blocked("The Codex account changed. Check it again and review your task.")
            thread = _thread(channel, instructions)
            if prompt is None:
                return dict(identity=verified)
            result = _reply(channel, thread, prompt)
            _active(cancel, deadline)
            return result


def status(*, account=False):
    """Only an explicit account check may use network. Never start a model turn."""
    try:
        data = _run(
            account=account, cancel=None, deadline=time.monotonic() + (25 if account else 3)
        )
        return dict(available=True, reason="", **data)
    except _Blocked as exc:
        return dict(available=False, reason=str(exc))
    except Exception:
        return dict(available=False, reason=_CHECK if account else _INSTALL)


def ask(instructions, prompt, *, planning, cancel, deadline, identity):
    """Only a fresh successful account and isolation check may release the prompt."""
    if (
        type(identity) is not str
        or not identity
        or type(planning) is not bool
        or not isinstance(prompt, str)
        or not prompt.strip()
        or not isinstance(instructions, str)
        or not instructions.strip()
    ):
        raise ValueError("Check Codex access and review the task first.")
    try:
        return _run(
            account=True,
            cancel=cancel,
            deadline=deadline,
            identity=identity,
            instructions=instructions,
            prompt=prompt,
        )
    except Cancelled:
        raise
    except _Blocked as exc:
        raise ValueError(str(exc)) from None
    except Exception:
        raise ValueError(_FAILURE) from None
