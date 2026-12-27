#!/usr/bin/env python3
"""Build the jarvis-local desktop .deb package."""

import argparse
import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {
    "pyproject.toml",
    "scripts/launch.py",
    "scripts/desktop_linux.py",
    "scripts/pair_desktop.py",
    "LICENSE",
}
STATIC_EXT = {".html", ".css", ".js", ".svg"}
WHEELS = {"pypdf", "pillow", "ijson"}
LIC_PAT = ("license", "licence", "copying", "notice", "authors", "unlicense")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def copy(src: Path, dst: Path, mode: int = 0o644) -> None:
    if src.is_symlink() or any(p.is_symlink() for p in src.parents):
        raise ValueError(f"symlink rejected: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    os.chmod(dst, mode)


def safe_member(name: str) -> Path:
    p = Path(name)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"unsafe path: {name}")
    return p


ENGINE_SHA = "af4d3fd9162092b20626fcf1c28903d45fffe4b32a58a10343121467122a802d"
LICENSE_SHA = "5934ed2ce0d15154bcdb9c85203210abac0da4314af34081e36df4599f90b226"


def bundle_engine(archive: Path, license_file: Path, dest: Path) -> None:
    """Only the pinned CPU runtime and notices. Use Ubuntu's system libgomp."""
    if archive.is_symlink() or sha256(archive) != ENGINE_SHA or sha256(license_file) != LICENSE_SHA:
        raise ValueError("Ollama v0.40.26 archive or license checksum mismatch")
    dest.mkdir()
    copy(license_file, dest / "LICENSE")
    with tarfile.open(archive, "r|zst") as source:
        for member in source:
            rel = safe_member(member.name)
            if member.name != "bin/ollama" and (
                rel.parent != Path("lib/ollama")
                or member.isdir()
                or rel.name.startswith("libgomp")
                or "quantize" in rel.name
            ):
                continue
            if not (
                member.isfile() or member.issym() and Path(member.linkname).name == member.linkname
            ):
                raise ValueError("Unexpected engine archive member")
            source.extract(member, dest, filter="data")
    for path in dest.rglob("*"):
        if path.is_symlink() and (not path.is_file() or not path.resolve().is_relative_to(dest)):
            raise ValueError("Broken engine library link")
    for rel in ("bin/ollama", "lib/ollama/llama-server"):
        if not (dest / rel).is_file():
            raise ValueError("Incomplete engine")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("wheel_dir", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument(
        "--ollama",
        type=Path,
        nargs=2,
        metavar=("ARCHIVE", "LICENSE"),
        help="Bundle the pinned CPU engine with its license (Python 3.14)",
    )
    args = ap.parse_args()
    if args.output.suffix != ".deb":
        ap.error("output must end in .deb")
    if args.output.is_symlink() or args.output.exists():
        ap.error(f"output exists: {args.output}")
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extra = []
    for val in cfg.get("tool", {}).get("setuptools", {}).get("data-files", {}).values():
        for item in val if isinstance(val, list) else [val]:
            p = Path(str(item))
            if p.is_absolute() or ".." in p.parts or p.parts[0] != "deploy":
                raise ValueError(f"bad data-files entry: {item}")
            extra.append(p.as_posix())
    pins = {}
    for line in (ROOT / "deploy/desktop/wheels.sha256").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            digest, _, name = line.partition("  ")
            pins[Path(name.strip()).name] = digest.strip().lower()
    wheels = sorted(args.wheel_dir.glob("*.whl"))
    if len(wheels) != 3 or {w.name.split("-")[0].lower() for w in wheels} != WHEELS:
        raise ValueError("expected exactly 3 wheels: pypdf, pillow, ijson")
    for w in wheels:
        if w.is_symlink():
            raise ValueError(f"symlink rejected: {w}")
        if pins.get(w.name) != sha256(w):
            raise ValueError(f"sha256 mismatch: {w.name}")
    with tempfile.TemporaryDirectory(prefix="jarvis-deb-") as tmp:
        stage = Path(tmp) / "pkg"
        base = stage / "usr/lib/jarvis-local"
        for rel in sorted(ALLOWED | set(extra)):
            copy(ROOT / rel, base / rel)
        for py in sorted((ROOT / "src/jarvis").glob("*.py")):
            copy(py, base / "src/jarvis" / py.name)
        for imp in sorted((ROOT / "src/jarvis/importers").rglob("*.py")):
            copy(
                imp, base / "src/jarvis/importers" / imp.relative_to(ROOT / "src/jarvis/importers")
            )
        for f in sorted((ROOT / "src/jarvis/static").iterdir()):
            if f.is_file() and f.suffix in STATIC_EXT:
                copy(f, base / "src/jarvis/static" / f.name)
        vend = base / "vendor"
        for w in wheels:
            with zipfile.ZipFile(w) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel = safe_member(info.filename)
                    out = vend / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, out.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(out, 0o644)
        for src, dst in [
            ("deploy/desktop/control", "DEBIAN/control"),
            ("deploy/desktop/jarvis-local.desktop", "usr/share/applications/jarvis-local.desktop"),
            ("deploy/desktop/jarvis-setup.desktop", "usr/share/applications/jarvis-setup.desktop"),
            (
                "deploy/desktop/jarvis-desktop.service",
                "usr/lib/systemd/user/jarvis-desktop.service",
            ),
            (
                "src/jarvis/static/jarvis.svg",
                "usr/share/icons/hicolor/scalable/apps/jarvis-local.svg",
            ),
            ("LICENSE", "usr/share/doc/jarvis-local/copyright"),
        ]:
            copy(ROOT / src, stage / dst)
        if args.ollama:
            bundle_engine(*args.ollama, base / "engine")
        os.chmod(stage, 0o755)
        for dirpath, dirnames, filenames in os.walk(stage):
            for name in dirnames + filenames:
                path = Path(dirpath) / name
                if path.is_symlink():
                    continue
                binary = path in (
                    base / "engine/bin/ollama",
                    base / "engine/lib/ollama/llama-server",
                )
                os.chmod(path, 0o755 if name in dirnames or binary else 0o644)
        subprocess.run(
            [
                "dpkg-deb",
                "--build",
                "--root-owner-group",
                "-Zxz",
                "-z6",
                str(stage),
                str(args.output),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
