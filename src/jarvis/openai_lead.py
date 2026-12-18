"""Opt-in, stateless text calls to the OpenAI Responses API for agent coordination."""

import http.client
import json
import math
import re
import secrets
import socket
import ssl
import threading
import time

from .streaming import Cancelled

MODELS = ("gpt-5.4-mini", "gpt-6.3-astra")
_LIFETIME = 3600
_MAX_REQUEST = 256 * 1024
_MAX_RESPONSE = 1024 * 1024
_CREDENTIAL = re.compile(
    r"(?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_|hf_|xox[baprs]-)[a-z0-9_-]{16,}"
    r"|\b(?:akia|asia)[a-z0-9]{16}\b"
    r"|-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----"
    r"|\bbearer\s+[a-z0-9_./+=-]{12,}"
    r"|://[^\s/:@]{1,128}:[^\s/@]{1,256}@"
    r"""|(?<![a-z0-9])(?:password|passphrase|api[ _-]?key|access[ _-]?token|"""
    r"""client[ _-]?secret|secret)["']?\s*[:=]\s*["']?[^\s"'<>]{4,}""",
    re.I,
)
_RECONNECT = "The OpenAI session is missing or expired. Reconnect and review the task."
_NETWORK = (
    "OpenAI could not complete the request. Check your connection and API usage before retrying."
)


def reject_credentials(text):
    """Catch common accidental pastes. Users still need to review the submitted text."""
    if type(text) is not str or _CREDENTIAL.search(text.replace('\\"', '"')):
        raise ValueError("Remove possible credentials before submitting the task.")


class _Rejected(Exception):
    """Only fixed, public error descriptions may cross the transport boundary."""


def _answer(data):
    if (
        not isinstance(data, dict)
        or data.get("status") != "completed"
        or data.get("error") is not None
        or data.get("incomplete_details") is not None
        or not isinstance(data.get("output"), list)
    ):
        raise _Rejected("OpenAI did not finish the response. No partial answer was accepted.")
    parts = []
    for item in data["output"]:
        if isinstance(item, dict) and item.get("type") == "reasoning":
            continue
        if (
            not isinstance(item, dict)
            or item.get("type") != "message"
            or item.get("role") != "assistant"
            or item.get("status") != "completed"
            or item.get("phase") not in (None, "commentary", "final_answer")
            or not isinstance(item.get("content"), list)
        ):
            raise _Rejected("OpenAI returned an unsupported response. No action was taken.")
        for block in item["content"]:
            if (
                not isinstance(block, dict)
                or block.get("type") != "output_text"
                or not isinstance(block.get("text"), str)
            ):
                raise _Rejected("OpenAI declined the task or returned unsupported content.")
            if item.get("phase") != "commentary":
                parts.append(block["text"])
    answer = "".join(parts).strip()
    if not answer or len(answer) > 32768 or "\x00" in answer:
        raise _Rejected("OpenAI returned no usable text answer.")
    answer.encode("utf-8")
    usage = data.get("usage")

    def count(field):
        n = usage.get(field) if isinstance(usage, dict) else None
        return n if type(n) is int and 0 <= n <= 2**53 - 1 else None

    return dict(
        answer=answer, input_tokens=count("input_tokens"), generated_tokens=count("output_tokens")
    )


def _post(payload, timeout, authorize, sockets):
    # A fixed HTTPS target. No redirect handling, proxy discovery, retries, or TLS key log.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.set_alpn_protocols(["http/1.1"])
    connection = http.client.HTTPSConnection(
        "api.openai.com", timeout=min(10, timeout), context=context
    )
    connection.set_debuglevel(0)
    connection.auto_open = False
    try:
        connection.connect()
        # getresponse() may detach this socket, so keep it available for cancellation.
        sockets.append(connection.sock)
        connection.sock.settimeout(timeout)
        headers = {
            "Authorization": "Bearer " + authorize(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "close",
        }
        connection.request("POST", "/v1/responses", payload, headers)
        del headers
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise _Rejected("OpenAI rejected the key or model access. Check your API project.")
            if response.status == 429:
                raise _Rejected("OpenAI rate limit or quota reached. Check your API usage.")
            if response.status != 200:
                raise _Rejected("OpenAI rejected the request. Check model access and API status.")
            raw = response.read(_MAX_RESPONSE + 1)
            if len(raw) > _MAX_RESPONSE:
                raise _Rejected("The OpenAI response exceeded the size limit.")
            return _answer(json.loads(raw.decode("utf-8")))
    finally:
        connection.close()


class Session:
    """One short-lived browser-authorized key. Rotation invalidates all previous approvals."""

    def __init__(self):
        self._lock = threading.RLock()
        self._slot = threading.BoundedSemaphore(1)
        self._session = self._key = self._timer = None
        self._until = self._wall = 0

    def _clear(self, session):
        with self._lock:
            if session != self._session:
                return
            if self._timer is not None:
                self._timer.cancel()
            self._session = self._key = self._timer = None

    def _remaining(self):
        left = min(self._until - time.monotonic(), self._wall - time.time())
        if self._session and left <= 0:
            self._clear(self._session)
        return math.ceil(left) if self._session else 0

    def status(self):
        with self._lock:
            seconds = self._remaining()
            return dict(
                configured=bool(seconds),
                session=self._session,
                models=list(MODELS),
                expires_in_s=seconds,
            )

    def connect(self, key):
        if type(key) is not str or not re.fullmatch(r"sk-[a-zA-Z0-9_-]{16,512}", key):
            raise ValueError("Paste a valid OpenAI secret API key starting with sk-.")
        with self._lock:
            self._clear(self._session)
            self._session = secrets.token_hex(16)
            self._key = key
            self._until = time.monotonic() + _LIFETIME
            self._wall = time.time() + _LIFETIME
            self._timer = threading.Timer(_LIFETIME, self._clear, (self._session,))
            self._timer.daemon = True
            try:
                self._timer.start()
            except RuntimeError:
                self._clear(self._session)
                raise ValueError("Could not start the OpenAI session.") from None
            return self.status()

    def forget(self):
        with self._lock:
            self._clear(self._session)
            return self.status()

    def reject_key(self, text):
        """Prevent accidental API key pastes in any mode, including local tasks."""
        with self._lock:
            if (self._remaining() and self._key in text) or re.search(
                r"(?<![a-zA-Z0-9])sk-[a-zA-Z0-9_-]{16,}", text
            ):
                raise ValueError("Remove API keys before submitting the task.")

    def _authorize(self, session):
        with self._lock:
            if not self._remaining() or type(session) is not str or session != self._session:
                raise ValueError(_RECONNECT)
            return self._key

    def check(self, session, model, text):
        if type(model) is not str or model not in MODELS:
            raise ValueError("Choose a supported OpenAI model.")
        reject_credentials(text)
        if self._authorize(session) in text or session in text:
            raise ValueError("Remove connection keys before submitting the task.")

    def ask(self, session, model, instructions, prompt, *, planning, cancel, deadline):
        """Send exactly one bounded call. Never include a previous response ID or any tools."""
        self.check(session, model, prompt)
        self.check(session, model, instructions)
        if not prompt.strip() or not instructions.strip() or type(planning) is not bool:
            raise ValueError("Provide a text task and coordinator instructions.")
        request = dict(
            model=model,
            input=prompt,
            instructions=instructions,
            reasoning={"effort": "low"},
            max_output_tokens=512 if planning else 2048,
            store=False,
        )
        try:
            payload = json.dumps(request, ensure_ascii=False).encode()
        except UnicodeError:
            raise ValueError("Provide valid UTF-8 text.") from None
        if len(payload) > _MAX_REQUEST:
            raise ValueError("Shorten this task and the draft excerpts for OpenAI.")

        done = threading.Event()
        sockets = []
        result = None
        error = _NETWORK

        def authorize():
            if cancel.is_set() or not math.isfinite(deadline) or time.monotonic() >= deadline:
                raise Cancelled("OpenAI request stopped.")
            return self._authorize(session)

        def exchange():
            nonlocal result, error
            try:
                # Recheck after DNS and TLS, before sending any headers or task content.
                result = _post(payload, max(0.001, deadline - time.monotonic()), authorize, sockets)
            except _Rejected as exc:
                error = str(exc)
            except Exception:
                # Never propagate raw network, certificate or parser text into the job.
                pass
            finally:
                self._slot.release()
                done.set()

        authorize()
        if not self._slot.acquire(blocking=False):
            raise ValueError("An earlier OpenAI connection is still closing.")
        # DNS/connect are blocking operations. A single bounded helper allows prompt
        # cancellation even there, and cannot proceed to a POST after revocation.
        try:
            threading.Thread(target=exchange, daemon=True, name="openai-lead").start()
        except RuntimeError:
            self._slot.release()
            raise ValueError(_NETWORK) from None
        try:
            while not done.wait(0.05):
                authorize()
            authorize()
        finally:
            if not done.is_set() and sockets:
                try:
                    sockets[0].shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if result is None:
            raise ValueError(error)
        self.check(session, model, result["answer"])
        return result
