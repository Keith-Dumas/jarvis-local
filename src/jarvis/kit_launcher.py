#!/usr/bin/env python3
"""JARVIS Local setup launcher. Run: python3 -I <this-file>.zip"""

import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

NAME_RE = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:py|md|txt|service|sh)")
KIND_MAP = {"compute": "quick_pc.py", "ai": "quick_ai.py", "docs": "quick_docs.py"}
MAX_FILES, MAX_TOTAL, MAX_MEMBER = 128, 8 * 1024 * 1024, 4 * 1024 * 1024


def main():
    args = sys.argv[1:]
    if args == ["--help"]:
        print(
            "Usage: python3 -I <setup>.zip\n"
            "  Unpacks and runs the JARVIS kit.\n"
            "  To remove, run the extracted role-specific script\n"
            "  (e.g. quick_pc.py --remove) from the saved folder."
        )
        return 0
    if args:
        print("Unsupported argument. Run with --help for usage.", file=sys.stderr)
        return 2
    if sys.platform != "linux":
        print("Error: Linux only.", file=sys.stderr)
        return 1
    if not getattr(sys.flags, "isolated", 0):
        print("Error: run with -I for isolation.", file=sys.stderr)
        return 1
    zip_path = Path(sys.argv[0]).resolve()
    if not zip_path.is_file():
        print("Error: ZIP not found.", file=sys.stderr)
        return 1
    old_umask = os.umask(0o077)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_FILES:
                print("Error: too many files.", file=sys.stderr)
                return 1
            names, total = set(), 0
            for info in infos:
                n = info.filename
                if "\\" in n or n.startswith("/") or ".." in Path(n).parts:
                    print("Error: unsafe path.", file=sys.stderr)
                    return 1
                if info.orig_filename != n or (n != "invite.json" and not NAME_RE.fullmatch(n)):
                    print("Error: bad name.", file=sys.stderr)
                    return 1
                if n in names:
                    print("Error: duplicate.", file=sys.stderr)
                    return 1
                names.add(n)
                mode = info.external_attr >> 16
                perm = mode & 0o170000
                if perm not in (0o100000, 0o000000):
                    print("Error: non-regular type.", file=sys.stderr)
                    return 1
                if perm == 0o000000 and (mode & 0o777) != 0o600:
                    print("Error: unexpected writestr mode.", file=sys.stderr)
                    return 1
                if info.file_size > MAX_MEMBER:
                    print(f"Error: member too large: {n}", file=sys.stderr)
                    return 1
                total += info.file_size
            if total > MAX_TOTAL:
                print("Error: total too large.", file=sys.stderr)
                return 1
            if "__main__.py" not in {i.filename for i in infos}:
                print("Error: __main__.py missing.", file=sys.stderr)
                return 1
            if "invite.json" not in names:
                print("Error: invite.json missing.", file=sys.stderr)
                return 1
            raw = zf.read("invite.json")
            inv = json.loads(raw)
            if not isinstance(inv, dict):
                print("Error: invite.json not a dict.", file=sys.stderr)
                return 1
            kind = inv.get("kind")
            if not isinstance(kind, str) or kind not in KIND_MAP:
                print("Error: unknown kind.", file=sys.stderr)
                return 1
            entry = KIND_MAP[kind]
            if entry not in names:
                print("Error: entry script missing.", file=sys.stderr)
                return 1
            setup_dir = Path(tempfile.mkdtemp(prefix="JARVIS-setup-", dir=Path.cwd()))
            for info in infos:
                n = info.filename
                if n == "__main__.py":
                    continue
                target = setup_dir / n
                target.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(info)
                with open(target, "xb") as f:
                    f.write(data)
            print(f"Setup folder: {setup_dir}", flush=True)
            script = setup_dir / entry
            result = subprocess.run([sys.executable, "-I", str(script)], cwd=str(setup_dir))
            if result.returncode == 0:
                receipt = setup_dir / "jarvis-pair.json"
                if receipt.exists():
                    print(f"Receipt: {receipt}")
                    print("Return ONLY that file. Keep setup folder for removal.")
            return result.returncode
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError, EOFError):
        print("Error: setup failed.", file=sys.stderr)
        return 1
    finally:
        os.umask(old_umask)


if __name__ == "__main__":
    sys.exit(main())
