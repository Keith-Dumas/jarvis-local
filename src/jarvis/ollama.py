from __future__ import annotations

import http.client
import json
import math
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from . import qwen4
from .streaming import Cancelled, MessageAccumulator, StreamError

_CPU_EMBEDDINGS = ContextVar("jarvis_cpu_embeddings", default=False)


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

    def qwen_turn(self, cancel, model=qwen4.MODEL):
        return new_qwen_turn(
            cancel,
            model,
            context=self.context_tokens,
            response_tokens=self.response_tokens,
            timeout=self.timeout,
        )

    def chat_stream(
        self, model, messages, tools=None, cancel=None, *, native_turn=None, required_tool=None
    ):
        native_model = qwen4.canonical_model(model)
        if native_model:
            if native_turn is not None:
                if native_turn.model != native_model:
                    raise StreamError("The native runner is using a different model")
                if required_tool is None:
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
        url = urlsplit(self.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username:
            raise OllamaError("Ollama URL must be an http(s) endpoint without credentials")
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        connection = cls(url.hostname, url.port, timeout=self.timeout)
        finished = threading.Event()
        cancel = cancel or threading.Event()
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

        watcher = threading.Thread(target=watch_cancel, daemon=True)
        watcher.start()
        payload = {
            "model": model,
            "messages": list(messages),
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.context_tokens, "num_predict": self.response_tokens},
        }
        if "coder" not in model:
            payload["think"] = model.startswith("qwen3:")
        if tools:
            payload["tools"] = list(tools)
        try:
            if cancel.is_set():
                raise Cancelled("Turn cancelled")
            connection.request(
                "POST",
                url.path + "/api/chat",
                json.dumps(payload),
                {"Content-Type": "application/json"},
            )
            transport_socket = connection.sock
            response = connection.getresponse()
            if response.status != 200:
                raise OllamaError(
                    f"Ollama HTTP {response.status}: {response.read(4000).decode(errors='replace')}"
                )
            while True:
                if cancel.is_set():
                    raise Cancelled("Turn cancelled")
                line = response.readline(1048577)
                if cancel.is_set():
                    raise Cancelled("Turn cancelled")
                if not line:
                    raise StreamError("Ollama stream ended before its completion marker")
                if len(line) > 1048576:
                    raise StreamError("Ollama stream record too large")
                try:
                    chunk = json.loads(line)
                except ValueError as exc:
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
        except (OSError, http.client.HTTPException) as exc:
            if cancel.is_set():
                raise Cancelled("Turn cancelled") from exc
            raise OllamaError(f"Ollama streaming connection failed: {exc}") from exc
        finally:
            finished.set()
            if response is not None:
                response.close()
            connection.close()
            watcher.join(timeout=1)

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(16 * 1024**2 + 1)
                if len(raw) > 16 * 1024**2:
                    raise OllamaError("Ollama response exceeds 16 MiB")
                value = json.loads(raw.decode("utf-8"))
                if not isinstance(value, dict):
                    raise OllamaError("Ollama response must be an object")
                return value
        except urllib.error.HTTPError as exc:
            detail = exc.read(4000).decode("utf-8", errors="replace")
            raise OllamaError(f"Ollama returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(
                f"Cannot reach Ollama at {self.base_url}. Is `ollama serve` running?"
            ) from exc
        except (TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
            raise OllamaError(f"Invalid or timed-out Ollama response: {exc}") from exc

    def models(self) -> list[str]:
        response = self._request("GET", "/api/tags")
        models = response.get("models")
        if not isinstance(models, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in models
        ):
            raise OllamaError("Invalid installed-model inventory")
        names = [item["name"] for item in models if not qwen4.canonical_model(item["name"])]
        return [*names, *qwen4.installed_models()]

    def unload(self, model: str) -> None:
        endpoint = urlsplit(self.base_url)
        if endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}:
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
        if not 0 < timeout <= 3:
            raise ValueError("Runner observation timeout must be between 0 and 3 seconds")
        # Chat requests have a much longer timeout. Never reuse it for readiness.
        observer = OllamaClient(self.base_url, timeout=timeout)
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
        accumulator = MessageAccumulator()
        for chunk in self.chat_stream(model, messages, tools):
            accumulator.add(chunk.get("message", {}))
        return accumulator.finish()

    def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = {"model": model, "input": list(texts), "keep_alive": 0}
        if _CPU_EMBEDDINGS.get():
            payload["options"] = {"num_gpu": 0}
        response = self._request("POST", "/api/embed", payload)
        embeddings = response.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise OllamaError("Ollama returned an unexpected embedding response")
        if (
            any(
                not isinstance(vector, list)
                or not vector
                or any(
                    type(value) not in (float, int) or not math.isfinite(value) for value in vector
                )
                for vector in embeddings
            )
            or len({len(vector) for vector in embeddings}) != 1
        ):
            raise OllamaError("Ollama returned invalid embedding vectors")
        return embeddings
