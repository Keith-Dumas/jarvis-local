"""Read capacity metadata for one installed model, without running a prompt."""

import http.client
import json
import re
import socket
import threading
import time
from contextlib import closing, suppress

from .qwen4 import canonical_model

_LOCAL = re.compile(
    r"(https?)://(localhost|127\.0\.0\.1|\[::1\])(?::([1-9]\d{0,4}))?/?", re.I | re.A
)
_MODEL = re.compile(r"[\w][\w.-]*(?:/\w[\w.-]*)*(?::\w[\w.-]*)?", re.A)
_KV = re.compile(r"blk\.(\d{1,5})\.attn_([kv])\.weight")
_INVALID = "Invalid local Ollama model metadata."
_TIMEOUT = 3.0
_LIMIT = 2 * 1024 * 1024


def _endpoint(url):
    # Only the host configuration is used. Pin localhost to a numeric address
    # so DNS and proxy settings cannot turn the check into an external request.
    match = _LOCAL.fullmatch(url) if isinstance(url, str) else None
    if not match or int(match[3] or 0) > 65535:
        raise ValueError("Model inspection needs a loopback Ollama server.")
    client = (
        http.client.HTTPSConnection if match[1].lower() == "https" else http.client.HTTPConnection
    )
    return (
        client,
        "::1" if match[2] == "[::1]" else "127.0.0.1",
        int(match[3]) if match[3] else None,
    )


def _stop(sock):
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _read(endpoint, path, deadline, model=None):
    client, host, port = endpoint
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    body = json.dumps({"model": model}).encode() if model else None
    # Direct http.client does not follow redirects. A per-socket timeout alone
    # could still allow a slowly trickling response to hold the request open.
    with closing(client(host, port, timeout=remaining)) as conn:
        conn.connect()
        stop = threading.Timer(max(0, deadline - time.monotonic()), _stop, (conn.sock,))
        stop.daemon = True
        stop.start()
        try:
            conn.request(
                "POST" if body else "GET",
                path,
                body,
                headers={"Content-Type": "application/json", "Connection": "close"},
            )
            with conn.getresponse() as response:
                if response.status != 200 or (response.length or 0) > _LIMIT:
                    raise ValueError(_INVALID)
                expected = response.length
                raw = response.read(_LIMIT + 1)
                if len(raw) > _LIMIT or (expected is not None and expected != len(raw)):
                    raise ValueError(_INVALID)
        finally:
            stop.cancel()
    result = json.loads(raw.decode("utf-8"))
    if not isinstance(result, dict) or "error" in result:
        raise ValueError(_INVALID)
    return result


def _selected(result, name):
    models = result.get("models")
    if not isinstance(models, list) or len(models) > 4096:
        raise ValueError(_INVALID)
    selected = None
    for row in models:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ValueError(_INVALID)
        if row["name"] == name:
            if selected is not None or row.get("model", name) != name:
                raise ValueError(_INVALID)
            _local_only(row)
            selected = row
    return selected


def _local_only(row):
    if row.get("remote_model") or row.get("remote_host"):
        raise ValueError("Choose an installed local model.")


def _positive(value, maximum=2**31 - 1):
    if value is not None and (type(value) is not int or not 0 < value <= maximum):
        raise ValueError(_INVALID)
    return value


def _label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
        raise ValueError(_INVALID)
    return value


def _projection_heads(tensors, fields):
    """Ollama may omit a hybrid model's per-layer KV array in non-verbose mode.

    Infer only when every expected attention block has separate, consistent
    K and V projections. Avoid fetching verbose vocabulary and token arrays.
    """
    blocks = fields["block_count"]
    interval = fields["full_attention_interval"] or 1
    width = fields["embedding_length"]
    if not (blocks and width and fields["key_length"] and fields["value_length"]):
        return None
    if not isinstance(tensors, list):
        raise ValueError(_INVALID)
    seen = set()
    counts = set()
    for tensor in tensors:
        if not isinstance(tensor, dict) or not isinstance(tensor.get("name"), str):
            raise ValueError(_INVALID)
        match = _KV.fullmatch(tensor["name"])
        if not match:
            continue
        layer = int(match[1])
        shape = tensor.get("shape")
        length = fields["key_length" if match[2] == "k" else "value_length"]
        if (
            layer >= blocks
            or (layer + 1) % interval
            or not isinstance(shape, list)
            or len(shape) != 2
            or _positive(shape[0]) != width
            or not _positive(shape[1])
            or shape[1] % length
        ):
            return None
        counts.add(shape[1] // length)
        seen.add((layer, match[2]))
    if len(counts) == 1 and len(seen) == 2 * (blocks // interval):
        return counts.pop()
    return None


def inspect_model(agent, model):
    """Return a fixed allowlist of scalar fields for an exact local tag."""
    if (
        not isinstance(model, str)
        or not 1 <= len(model) <= 200
        or not _MODEL.fullmatch(model)
        or canonical_model(model)
        or model.lower().endswith((":cloud", "-cloud", "-cloud:latest"))
    ):
        raise ValueError("Choose an installed local model.")
    endpoint = _endpoint(agent.settings.ollama_url)
    deadline = time.monotonic() + _TIMEOUT
    try:
        tag = _selected(_read(endpoint, "/api/tags", deadline), model)
        if tag is None:
            raise ValueError("The model is not installed. Refresh your model list.")
        size = _positive(tag.get("size"), 2**53 - 1)
        if size is None:
            raise ValueError(_INVALID)
        shown = _read(endpoint, "/api/show", deadline, model)
        _local_only(shown)
        info = shown.get("model_info")
        details = shown.get("details", {})
        caps = shown.get("capabilities", tag.get("capabilities", []))
        if (
            not isinstance(info, dict)
            or not isinstance(details, dict)
            or not isinstance(caps, list)
            or not all(isinstance(c, str) for c in caps)
        ):
            raise ValueError(_INVALID)
        arch = _label(info.get("general.architecture", details.get("family")))
        tag_details = tag.get("details", {})
        if not isinstance(tag_details, dict):
            raise ValueError(_INVALID)
        quant = _label(
            details.get("quantization_level", tag_details.get("quantization_level", "unknown"))
        )
        fields = {}
        for field, key in (
            ("context_length", "context_length"),
            ("block_count", "block_count"),
            ("head_count", "attention.head_count"),
            ("kv_heads", "attention.head_count_kv"),
            ("embedding_length", "embedding_length"),
            ("key_length", "attention.key_length"),
            ("value_length", "attention.value_length"),
            ("full_attention_interval", "full_attention_interval"),
        ):
            value = info.get(f"{arch}.{key}")
            if field == "kv_heads" and isinstance(value, list):
                if len(value) != fields["block_count"] or any(
                    type(n) is not int or n < 0 for n in value
                ):
                    raise ValueError(_INVALID)
                value = max(value) or None
            fields[field] = _positive(value)
        if fields["kv_heads"] is None:
            fields["kv_heads"] = _projection_heads(shown.get("tensors", []), fields)
        if fields["head_count"] and (fields["kv_heads"] or 0) > fields["head_count"]:
            raise ValueError(_INVALID)
        running = _selected(_read(endpoint, "/api/ps", deadline), model)
        loaded = _positive(running.get("context_length")) if running else None
        if time.monotonic() > deadline:
            raise TimeoutError
        return dict(
            name=model,
            size_bytes=size,
            architecture=arch,
            quantization=quant,
            loaded_context=loaded,
            embedding_only="embedding" in caps and "completion" not in caps,
            **fields,
        )
    except (OSError, http.client.HTTPException, RecursionError):
        raise ValueError("Cannot inspect the local Ollama server. Check Runtime.") from None
    except (UnicodeError, json.JSONDecodeError, OverflowError):
        raise ValueError(_INVALID) from None
