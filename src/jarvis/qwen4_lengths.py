"""Count the Qwen 4 pilot's rendered tokens without importing Torch or loading weights.

The training environment supplies the CPU tokenizers package. A short-lived
isolated process owns the vocabulary, merges, and text. The web process retains
only bounded content digests and integer counts across requests.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import threading
from collections import OrderedDict
from pathlib import Path

# These two pinned GGUF revisions have byte-identical GGUF v3 metadata, through
# (and excluding) the tensor table. This also pins the chat template, EOS,
# byte-level vocabulary, control tokens, and Qwen4 pre-tokenizer identifier.
_HEADER_SIZE = 10_948_108
_HEADER_SHA256 = "f9aaa9f8065b6d4351f02364d72a6c2fedab8966e99f587f1555f5f57e38d065"
# Same pre-token split as the training environment's Qwen4 override.
_SPLIT = (
    r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?[\p{L}\p{M}]+|\p{N}|"
    r" ?[^\s\p{L}\p{M}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+"
)
# The pinned template rendered for one user message with thinking disabled.
_PREFIX = "<|im_start|>system\nReasoning effort is set to off.<|im_end|>\n<|im_start|>user\n"
_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think></think>"
_EOS = "<|im_end|>"
_CACHE_LIMIT = 1024
_cache: OrderedDict[bytes, int] = OrderedDict()
_lock = threading.Lock()


def _metadata(shard):
    fd = os.open(shard, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Invalid checkpoint")
        header = stream.read(_HEADER_SIZE)
    if hashlib.sha256(header).hexdigest() != _HEADER_SHA256:
        raise ValueError("Unsupported tokenizer metadata")
    return header


def _array(header, name):
    """Read one of the three known arrays only after the metadata hash matches."""
    key = b"tokenizer.ggml." + name
    offset = header.index(key) + len(key)
    _, kind, size = struct.unpack_from("<IIQ", header, offset)
    offset += 16
    for _ in range(size):
        if kind == 8:
            length = struct.unpack_from("<Q", header, offset)[0]
            offset += 8
            yield header[offset : offset + length].decode("utf-8")
            offset += length
        elif kind == 5:
            yield struct.unpack_from("<i", header, offset)[0]
            offset += 4
        else:
            raise ValueError("Unexpected token metadata")


def _tokenizer(shard):
    from tokenizers import AddedToken, Regex, Tokenizer, models, pre_tokenizers

    header = _metadata(shard)
    vocab = {token: i for i, token in enumerate(_array(header, b"tokens"))}
    special = [
        AddedToken(token, special=True, normalized=False)
        for token, kind in zip(vocab, _array(header, b"token_type"), strict=True)
        if kind == 3
    ]
    merges = [tuple(pair.split(" ")) for pair in _array(header, b"merges")]
    backend = Tokenizer(
        models.BPE(vocab=vocab, merges=merges, continuing_subword_prefix="", end_of_word_suffix="")
    )
    backend.pre_tokenizer = pre_tokenizers.Sequence(
        [
            pre_tokenizers.Split(Regex(_SPLIT), behavior="isolated"),
            pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False),
        ]
    )
    backend.add_special_tokens(special)
    return backend


def _count(tokenizer, question, answer):
    # qwen4_worker.encode_example tokenizes the answer continuation separately.
    def length(text):
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    return length(_PREFIX + question + _SUFFIX) + length(answer + _EOS)


def _worker(shard):
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (768 * 2**20, 768 * 2**20))
    raw = sys.stdin.buffer.read(768 * 1024 + 1)
    if len(raw) > 768 * 1024:
        return 1
    rows = json.loads(raw)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        return 1
    tokenizer = _tokenizer(shard)
    print(json.dumps([_count(tokenizer, q, a) for q, a in rows]))
    return 0


def _local_assets(model):
    from . import qwen4, qwen4_trial

    if not qwen4_trial.installed(model):
        return None
    assets = qwen4.assets(model)
    if assets is None:
        return None
    return qwen4_trial.LAB / "venv312/bin/python", assets[1]


def _measure(python, shard, rows):
    result = subprocess.run(
        [str(python), "-IB", str(Path(__file__).resolve()), str(shard)],
        input=json.dumps(rows, ensure_ascii=False).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd="/",
        env={
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "TOKENIZERS_PARALLELISM": "false",
            "CUDA_VISIBLE_DEVICES": "",
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        },
        timeout=8,
        check=True,
    )
    return json.loads(result.stdout)


def preflight(model, pairs):
    """Return ordered full template lengths, or None if exact counts are unavailable."""
    if not isinstance(model, str) or not isinstance(pairs, (tuple, list)) or len(pairs) > 64:
        return None
    rows = []
    for pair in pairs:
        if not isinstance(pair, dict):
            return None
        q, a = pair.get("question"), pair.get("answer")
        if not (
            isinstance(q, str) and 1 <= len(q) <= 1000 and isinstance(a, str) and 1 <= len(a) <= 800
        ):
            return None
        rows.append((q, a))
    try:
        assets = _local_assets(model)
        if not assets:
            return None
        # Invalidate on replacement or modification without re-reading the
        # tokenizer header for hits. Digests keep private text out of cache keys.
        signature = [model]
        for path in assets:
            info = path.stat()
            signature.extend([info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns])
        keys = [
            hashlib.sha256(json.dumps([signature, row], ensure_ascii=False).encode()).digest()
            for row in rows
        ]
        with _lock:
            missing = {key: row for key, row in zip(keys, rows) if key not in _cache}
            if missing:
                lengths = _measure(*assets, list(missing.values()))
                if (
                    not isinstance(lengths, list)
                    or len(lengths) != len(missing)
                    or any(type(n) is not int or not 0 < n <= 8192 for n in lengths)
                ):
                    return None
                _cache.update(zip(missing, lengths))
            for key in keys:
                _cache.move_to_end(key)
            while len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
            return [_cache[key] for key in keys]
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        return None


if __name__ == "__main__":
    raise SystemExit(_worker(sys.argv[1]))
