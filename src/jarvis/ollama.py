from __future__ import annotations

import http.client
import json
import os
import select
import socket
import threading
import time
from collections.abc import Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import copy
from typing import Any
from urllib.parse import urlsplit

from . import qwen4, reasoning
from .routing import inventory_names
from .streaming import Cancelled, MessageAccumulator, StreamError

_CPU_EMBEDDINGS = ContextVar("jarvis_cpu_embeddings", default=False)
_MAX_RESPONSE = 16 * 1024**2
_MAX_RECORD = 1024**2
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


@contextmanager
def cpu_embeddings(enabled):
    """Keep a native chat's retrieval and its tools off the model's GPU."""
    token = _CPU_EMBEDDINGS.set(enabled)
    try:
        yield
    finally:
        _CPU_EMBEDDINGS.reset(token)


class OllamaError(RuntimeError):
    pass


def _encode(payload):
    # HTTPConnection would encode str as Latin-1. Send compact UTF-8 bytes.
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", errors="backslashreplace"
    )


def _endpoint(base_url):
    try:
        url = urlsplit(base_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError
        return url
    except ValueError as exc:
        raise OllamaError("Ollama URL must be an http(s) endpoint without credentials") from exc


def _connect(url, timeout):
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    try:
        return cls(url.hostname, url.port, timeout=timeout)
    except ValueError as exc:
        raise OllamaError("Invalid Ollama endpoint port") from exc


def _stream_lines(response):
    """Frame NDJSON in bounded bytes before decoding, including split UTF-8 characters."""
    # read1 returns available bytes without waiting for a full block. Unlike
    # HTTPResponse.readline it also avoids repeated peeks into chunked traffic.
    pending = bytearray()
    while data := response.read1(16384):
        start = 0
        while (end := data.find(b"\n", start)) >= 0:
            end += 1
            if pending:
                pending.extend(data[start:end])
                yield bytes(pending)
                pending.clear()
            else:
                yield data[start:end]
            start = end
        if start < len(data):
            pending.extend(data[start:])
            if len(pending) > _MAX_RECORD:
                raise StreamError("Ollama stream record too large")
    if pending:
        yield bytes(pending)


class _IdleConnection:
    """One idle local HTTP socket shared by shallow copies, never a response cache."""

    def __init__(self):
        self.lock = threading.Lock()
        self.idle = None

    def take(self, url, timeout):
        with self.lock:
            idle, self.idle = self.idle, None
        if idle:
            key, pid, expires, conn = idle
            try:
                # poll also works when a busy server assigns a descriptor >= 1024.
                # Readability while idle means a closed or unexpected stream.
                if (
                    key == url
                    and pid == os.getpid()
                    and time.monotonic() < expires
                    and conn.sock is not None
                ):
                    poll = select.poll()
                    poll.register(conn.sock, select.POLLIN)
                    if not poll.poll(0):
                        conn.sock.settimeout(timeout)
                        conn.timeout = timeout
                        return conn
            except (OSError, ValueError):
                pass
            conn.close()

    def put(self, url, conn):
        with self.lock:
            if self.idle is None:
                self.idle = (url, os.getpid(), time.monotonic() + 5, conn)
                return
        conn.close()

    def close(self):
        with self.lock:
            idle, self.idle = self.idle, None
        if idle:
            idle[-1].close()

    def __del__(self):
        self.close()


def new_qwen_turn(cancel, model, *, context, response_tokens, timeout=300):
    """Use the same chat defaults for new, preloaded and agent-warmed runners."""
    adaptive = timeout == 300 and context > qwen4.STANDARD_CONTEXT
    turn = qwen4.ModelTurn(
        cancel,
        context=context,
        response_tokens=response_tokens,
        timeout=1800 if adaptive else timeout,
        model=model,
    )
    turn.adaptive_timeout = adaptive
    return turn


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        timeout: int = 300,
        *,
        context_tokens: int = 8192,
        response_tokens: int = 2048,
        keep_alive: str = "0",
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.context_tokens = context_tokens
        self.response_tokens = response_tokens
        self.keep_alive = keep_alive
        self._idle = _IdleConnection()

    def close(self):
        """Release the idle metadata or embedding connection without touching loaded models."""
        self._idle.close()

    def qwen_turn(self, cancel, model=qwen4.MODEL):
        return new_qwen_turn(
            cancel,
            model,
            context=self.context_tokens,
            response_tokens=self.response_tokens,
            timeout=self.timeout,
        )

    def chat_stream(
        self,
        model,
        messages,
        tools=None,
        cancel=None,
        *,
        native_turn=None,
        required_tool=None,
        coding=False,
        greedy=False,
        short_voice=False,
    ):
        native_model = qwen4.canonical_model(model)
        if native_model:
            if native_turn is not None:
                if native_turn.model != native_model:
                    raise StreamError("The native runner is using a different model")
                if short_voice and not tools and required_tool is None and not coding:
                    yield from native_turn.chat_stream(messages, tools, short_voice=True)
                elif required_tool is None and coding:
                    yield from native_turn.chat_stream(messages, tools, greedy=True, reason=True)
                elif required_tool is None and greedy:
                    yield from native_turn.chat_stream(messages, tools, greedy=True)
                elif required_tool is None:
                    yield from native_turn.chat_stream(messages, tools)
                else:
                    yield from native_turn.chat_stream(messages, tools, required_tool=required_tool)
                return
            yield from qwen4.chat_stream(
                messages,
                cancel,
                tools=tools,
                context=self.context_tokens,
                response_tokens=self.response_tokens,
                timeout=self.timeout,
                model=native_model,
                required_tool=required_tool,
            )
            return
        if cancel is not None and cancel.is_set():
            raise Cancelled("Turn cancelled")
        url = _endpoint(self.base_url)
        connection = _connect(url, self.timeout)
        watcher = None
        transport_socket = None
        response = None

        def watch_cancel():
            while not finished.wait(0.1):
                if cancel.is_set():
                    current_socket = transport_socket or connection.sock
                    if current_socket:
                        try:
                            current_socket.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        return

        payload = {
            "model": model,
            "messages": list(messages),
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.context_tokens, "num_predict": self.response_tokens},
        }
        # JARVIS starter tags expose a switch, not numeric reasoning levels.
        # Do not send unsupported flags to Coder or unrecognized local tags.
        family = model.partition(":")[0].lower()
        if family in {"qwen3", "qwen3.5", "qwen3.6", "deepseek-r1"}:
            payload["think"] = True
        elif family == "gpt-oss":
            payload["think"] = reasoning.get_effort()
        if tools:
            payload["tools"] = list(tools)
        data = _encode(payload)
        if cancel is not None:
            finished = threading.Event()
            watcher = threading.Thread(target=watch_cancel, daemon=True)
            watcher.start()
        try:
            if cancel is not None and cancel.is_set():
                raise Cancelled("Turn cancelled")
            connection.request(
                "POST",
                url.path + "/api/chat",
                data,
                {"Content-Type": "application/json"},
            )
            del data, payload
            transport_socket = connection.sock
            response = connection.getresponse()
            if response.status != 200:
                raise OllamaError(
                    f"Ollama HTTP {response.status}: {response.read(4000).decode(errors='replace')}"
                )
            for line in _stream_lines(response):
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Turn cancelled")
                if len(line) > _MAX_RECORD:
                    raise StreamError("Ollama stream record too large")
                try:
                    chunk = json.loads(line.decode("utf-8"))
                except (ValueError, RecursionError) as exc:
                    raise StreamError("Malformed Ollama stream") from exc
                if not isinstance(chunk, dict) or chunk.get("error"):
                    raise StreamError(
                        str(chunk.get("error"))
                        if isinstance(chunk, dict)
                        else "Invalid stream record"
                    )
                if chunk.get("done_reason") == "length":
                    raise StreamError(
                        "Model reached its response limit; partial output was saved. Try a smaller request."
                    )
                yield chunk
                if chunk.get("done") is True:
                    return
            if cancel is not None and cancel.is_set():
                raise Cancelled("Turn cancelled")
            raise StreamError("Ollama stream ended before its completion marker")
        except (OSError, http.client.HTTPException) as exc:
            if cancel is not None and cancel.is_set():
                raise Cancelled("Turn cancelled") from exc
            raise OllamaError(f"Ollama streaming connection failed: {exc}") from exc
        finally:
            if watcher is not None:
                finished.set()
            if response is not None:
                response.close()
            connection.close()
            if watcher is not None:
                watcher.join(timeout=1)

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data = _encode(payload) if payload is not None else None
        url = _endpoint(self.base_url)
        # Keep streaming and model control on their own sockets. Never follow
        # redirects or route local requests through a system HTTP proxy.
        pool = (
            url.scheme == "http"
            and url.hostname in _LOOPBACK
            and (method == "GET" or path == "/api/embed")
        )
        connection = self._idle.take(url, self.timeout) if pool else None
        if connection is None:
            connection = _connect(url, self.timeout)
        try:
            connection.request(method, url.path + path, data, {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                # Some local HTTP servers write short headers and body separately.
                # A delayed ACK can otherwise stall the second write for ~40 ms.
                if pool and connection.sock is not None and hasattr(socket, "TCP_QUICKACK"):
                    with suppress(OSError):
                        connection.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
                if response.status != 200:
                    detail = response.read(4000).decode("utf-8", errors="replace")
                    raise OllamaError(f"Ollama returned HTTP {response.status}: {detail}")
                expected = response.length
                if expected is not None and expected > _MAX_RESPONSE:
                    raise OllamaError("Ollama response exceeds 16 MiB")
                if response.chunked:
                    # Avoid retaining a Python object per chunk for a fragmented reply.
                    raw = bytearray()
                    while len(raw) <= _MAX_RESPONSE:
                        part = response.read1(min(65536, _MAX_RESPONSE + 1 - len(raw)))
                        if not part:
                            break
                        raw.extend(part)
                else:
                    raw = response.read(_MAX_RESPONSE + 1)
                if len(raw) > _MAX_RESPONSE:
                    raise OllamaError("Ollama response exceeds 16 MiB")
                if expected is not None and len(raw) != expected:
                    raise OllamaError("Truncated Ollama response")
                value = json.loads(raw.decode("utf-8"))
                if not isinstance(value, dict):
                    raise OllamaError("Ollama response must be an object")
            if pool and connection.sock is not None:
                self._idle.put(url, connection)
                connection = None
            return value
        except (TimeoutError, ValueError, RecursionError) as exc:
            raise OllamaError(f"Invalid or timed-out Ollama response: {exc}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise OllamaError(
                f"Cannot reach Ollama at {self.base_url}. Is `ollama serve` running?"
            ) from exc
        finally:
            if connection is not None:
                connection.close()

    def observer(self, timeout=3):
        """Use a short deadline for fresh inventory without changing the chat client."""
        if not 0 < timeout <= 3:
            raise ValueError("Runner observation timeout must be between 0 and 3 seconds")
        # Chat requests have a much longer timeout. Never reuse it for readiness.
        observer = copy(self)
        observer.timeout = timeout
        return observer

    def models(self) -> list[str]:
        response = self._request("GET", "/api/tags")
        try:
            models = inventory_names(response.get("models"))
        except ValueError as exc:
            raise OllamaError(str(exc)) from exc
        names = [name for name in models if not qwen4.canonical_model(name)]
        return [*names, *qwen4.installed_models()]

    def unload(self, model: str) -> None:
        endpoint = urlsplit(self.base_url)
        if endpoint.hostname not in _LOOPBACK:
            raise ValueError("Unloading is available only for a local Ollama service")
        if not isinstance(model, str) or not 1 <= len(model) <= 200 or not model.isprintable():
            raise ValueError("Choose a loaded model")
        if qwen4.canonical_model(model):
            raise ValueError("Use Stop in chat to release the active Qwen 4 runner")
        if model not in {row["name"] for row in self.running_models()}:
            raise ValueError("This model is no longer loaded. Refresh Runtime.")
        result = self._request(
            "POST", "/api/generate", {"model": model, "keep_alive": 0, "stream": False}
        )
        if result.get("done") is not True or result.get("done_reason") != "unload":
            raise OllamaError("The local runner did not confirm the unload")

    def running_models(self, *, timeout: float = 1) -> list[dict[str, Any]]:
        """Observe Ollama's runner inventory without loading or unloading a model."""
        observer = self.observer(timeout)
        models = observer._request("GET", "/api/ps").get("models")
        if not isinstance(models, list) or len(models) > 128:
            raise OllamaError("Invalid running-model inventory")
        result = []
        for item in models:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not 0 < len(item["name"]) <= 200
            ):
                raise OllamaError("Invalid running-model inventory")
            entry = {"name": item["name"]}
            for field in ("size", "size_vram", "context_length"):
                if field in item:
                    if type(item[field]) is not int or item[field] < 0:
                        raise OllamaError("Invalid running-model allocation")
                    entry[field] = item[field]
            if "expires_at" in item:
                if not isinstance(item["expires_at"], str) or len(item["expires_at"]) > 128:
                    raise OllamaError("Invalid running-model expiration")
                entry["expires_at"] = item["expires_at"]
            result.append(entry)
        return result

    def chat(
        self,
        model: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        accumulator = MessageAccumulator(
            long_reply=qwen4.canonical_model(model) and self.response_tokens > qwen4.AUTO_FIT_ABOVE
        )
        for chunk in self.chat_stream(model, messages, tools):
            accumulator.add(chunk.get("message", {}))
        return accumulator.finish()

    def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        # JARVIS indexes at most 16 chunks at a time. Collapse exact repeats
        # within this batch only, then restore positions before storage.
        batch = list(texts)
        unique = list(dict.fromkeys(batch)) if 1 < len(batch) <= 16 else batch
        payload = {"model": model, "input": unique, "keep_alive": 0}
        if _CPU_EMBEDDINGS.get():
            payload["options"] = {"num_gpu": 0}
        response = self._request("POST", "/api/embed", payload)
        embeddings = response.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(unique):
            raise OllamaError("Ollama returned an unexpected embedding response")
        if (
            any(
                not isinstance(vector, list)
                or not 0 < len(vector) <= 16384
                or any(
                    type(value) not in (float, int) or not -3.4028234e38 <= value <= 3.4028234e38
                    for value in vector
                )
                for vector in embeddings
            )
            or len({len(vector) for vector in embeddings}) != 1
        ):
            raise OllamaError("Ollama returned invalid embedding vectors")
        if len(unique) == len(batch):
            return embeddings
        by_text = dict(zip(unique, embeddings, strict=True))
        return [by_text[text].copy() for text in batch]
