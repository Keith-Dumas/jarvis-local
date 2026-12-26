"""Accumulate complete calls before any tool action is considered."""

import json
import re
import sys
from io import StringIO

# Qwen chat templates recognize these even inside a JSON string.
_CONTROL_START = re.compile(r"<(?=\||/?(?:think|tool_call|tool_response)>|tts_)")


def quote_untrusted(value):
    """Preserve JSON data without literal model control tokens."""
    return _CONTROL_START.sub(r"\\u003c", json.dumps(value, ensure_ascii=False))


class StreamError(RuntimeError):
    pass


class Cancelled(StreamError):
    pass


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate tool argument")
        fields[key] = value
    return fields


def generation_stats(chunk):
    """Read the provider's cumulative output count and decode speed, when available."""
    timings = chunk.get("timings")
    if isinstance(timings, dict):
        count = timings.get("predicted_n")
        duration = timings.get("predicted_ms")
        scale = 1000
        # llama.cpp b12977 counts the first output token in predicted_n but
        # obtains it from the last prompt batch, before timed decode steps.
        prefill_tokens = 1
    elif chunk.get("done") is True:
        count = chunk.get("eval_count")
        duration = chunk.get("eval_duration")
        scale = 1_000_000_000
        prefill_tokens = 0
    else:
        return None
    if (
        type(count) is not int
        or not prefill_tokens < count <= 2**53 - 1
        or type(duration) not in (int, float)
        or not 0 < duration <= sys.float_info.max
    ):
        return None
    if isinstance(timings, dict) and "predicted_per_second" in timings:
        rate = timings["predicted_per_second"]
    else:
        rate = (count - prefill_tokens) * scale / duration
    if type(rate) not in (int, float) or not 0 < rate <= sys.float_info.max:
        return None
    stats = {"generated_tokens": count, "tokens_per_second": rate}
    if isinstance(timings, dict) and chunk.get("done") is True:
        # llama.cpp reports evaluated tokens and reused tokens separately.
        # Never infer cache hits from timing, or treat input tokens as output.
        cached, evaluated = timings.get("cache_n"), timings.get("prompt_n")
        if (
            type(cached) is type(evaluated) is int
            and cached >= 0
            and evaluated >= 0
            and 0 < cached + evaluated <= 2**53 - 1
        ):
            stats.update(cached_tokens=cached, evaluated_tokens=evaluated)
    return stats


class MessageAccumulator:
    def __init__(self, *, long_reply=False):
        # Long local answers may exceed 4 bytes per token and include
        # template/end frames. Never expand the metadata or tools allowance.
        self._max_frames = 131072 if long_reply else 65536
        self._max_bytes = (1024 if long_reply else 256) * 1024
        self._metadata_bytes = 0
        self._content = StringIO()
        self._thinking = StringIO()
        self.calls = {}
        self.size = 0
        self.fragments = 0

    @property
    def content(self):
        return self._content.getvalue()

    @property
    def thinking(self):
        return self._thinking.getvalue()

    def add(self, message: dict) -> str:
        if not isinstance(message, dict):
            raise StreamError("Stream message must be an object")
        content = message.get("content", "")
        thinking = message.get("thinking", "")
        if not isinstance(content, str) or not isinstance(thinking, str):
            raise StreamError("Invalid streamed text")
        # Charge actual UTF-8 text, not one JSON envelope for every token.
        # Metadata and tool fragments remain bounded, including empty frames.
        self.fragments += 1
        if self.fragments > self._max_frames:
            raise StreamError("Too many model stream fragments")
        self.size += len(content.encode()) + len(thinking.encode())
        if message.keys() - {"content", "thinking", "role"}:
            extra = {k: v for k, v in message.items() if k not in {"content", "thinking", "role"}}
            if extra:
                length = len(json.dumps(extra))
                self.size += length
                self._metadata_bytes += length
        if self._metadata_bytes > 262144:
            raise StreamError("Model metadata exceeds 256 KiB")
        if self.size > self._max_bytes:
            raise StreamError(f"Model response exceeds {self._max_bytes // 1024} KiB")
        self._content.write(content)
        self._thinking.write(thinking)
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            raise StreamError("Invalid tool call list")
        for call in calls:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                raise StreamError("Invalid tool call")
            function = call["function"]
            index = function.get("index", call.get("index", len(self.calls)))
            if type(index) is not int or not 0 <= index < 16:
                raise StreamError("Invalid tool call index or too many calls")
            target = self.calls.setdefault(index, {"name": "", "arguments": None})
            name = function.get("name", "")
            if not isinstance(name, str):
                raise StreamError("Invalid tool name")
            if name:
                if target["name"] and target["name"] != name:
                    raise StreamError("Tool name changed during streaming")
                target["name"] = name
            if "arguments" in function:
                args = function["arguments"]
                if isinstance(args, str):
                    if target["arguments"] is None:
                        target["arguments"] = ""
                    if not isinstance(target["arguments"], str):
                        raise StreamError("Mixed tool argument encodings")
                    target["arguments"] += args
                elif isinstance(args, dict):
                    if target["arguments"] is None:
                        target["arguments"] = {}
                    if not isinstance(target["arguments"], dict):
                        raise StreamError("Mixed tool argument encodings")
                    for key, value in args.items():
                        if key in target["arguments"] and target["arguments"][key] != value:
                            raise StreamError("Tool arguments changed during streaming")
                        target["arguments"][key] = value
                else:
                    raise StreamError("Tool arguments must be an object")
        return content

    def finish(self) -> dict:
        message = {"role": "assistant", "content": self.content}
        if self.thinking:
            message["thinking"] = self.thinking
        calls = []
        for function in self.calls.values():
            arguments = function["arguments"]
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments, object_pairs_hook=_unique_fields)
                except (ValueError, RecursionError) as exc:
                    raise StreamError("Incomplete or ambiguous tool arguments") from exc
            if not function["name"] or not isinstance(arguments, dict):
                raise StreamError("Incomplete tool call")
            # Python's JSON parser accepts unpaired UTF-16 surrogates. They
            # cannot be persisted as UTF-8 or safely sent to the next provider.
            try:
                json.dumps(
                    [function["name"], arguments], ensure_ascii=False, allow_nan=False
                ).encode()
            except (ValueError, RecursionError, TypeError) as exc:
                raise StreamError("Invalid tool argument encoding") from exc
            calls.append({"function": {"name": function["name"], "arguments": arguments}})
        if calls:
            message["tool_calls"] = calls
        return message
