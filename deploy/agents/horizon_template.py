"""Recover the tested llama.cpp chat template from IFM's official K2 Horizon GGUF."""

import argparse
import hashlib
import mmap
import os
import struct
from pathlib import Path

MODEL_SHA256 = "07773aed93890d4f5d08b421430000d5c8d73cefc74fbdc32e67d820f23207b2"
TEMPLATE_SHA256 = "f6e3cd6dbf0f95016fff531f41f921dee541025733c14580a881cf5a5f9fa750"


def extract(source, target):
    key = b"tokenizer.chat_template"
    header = struct.pack("<Q", len(key)) + key + struct.pack("<I", 8)
    with source.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != MODEL_SHA256:
            raise ValueError("Expected the verified IFM 3.7B Q4_K_M reference GGUF.")
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            pos = data.find(header)
            if pos < 0:
                raise ValueError("Missing template metadata.")
            start = pos + len(header)
            size = struct.unpack_from("<Q", data, start)[0]
            if size > 65536:
                raise ValueError("Unexpected template size.")
            value = data[start + 8 : start + 8 + size]
    if hashlib.sha256(value).hexdigest() != TEMPLATE_SHA256:
        raise ValueError("Unexpected chat template.")
    with target.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(value)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference_gguf", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        extract(args.reference_gguf, args.output)
    except (OSError, ValueError, struct.error) as exc:
        parser.error(str(exc))
