"""Verify an offline authorization edit changed only the one expected line."""

import argparse
from pathlib import Path


def verify(without, with_key, expected):
    line = expected.rstrip(b"\r\n")
    fields = line.split()
    if len(line.splitlines()) != 1 or fields.count(b"ssh-ed25519") != 1:
        raise ValueError("Expected exactly one Ed25519 authorization")
    index = fields.index(b"ssh-ed25519")
    if index + 1 == len(fields) or not line.startswith(b"restrict,") or b'command="' not in line:
        raise ValueError("Expected a restricted worker key")
    key = fields[index + 1]
    if key in without or with_key.count(key) != 1:
        raise ValueError("Duplicate or missing worker authorization")
    current = with_key.splitlines(keepends=True)
    remaining = b"".join(row for row in current if row.rstrip(b"\r\n") != line)
    if remaining == with_key or remaining != without:
        raise ValueError("Unrelated lines changed or the exact worker line is missing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("without", "with_key", "authorized_key"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        verify(*(p.read_bytes() for p in (args.without, args.with_key, args.authorized_key)))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("Exactly the expected worker authorization differs.")


if __name__ == "__main__":
    main()
