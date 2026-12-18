"""Install native Tesseract packages in JARVIS_HOME using configured apt repositories.

No sudo, maintainer scripts, model download, or change to system packages. Poppler,
Bubblewrap and util-linux must already be installed (see OCR.md).
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from jarvis.config import Settings
from jarvis.ocr_engine import OcrEngine


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only report readiness")
    args = parser.parse_args()
    settings = Settings.from_env()
    engine = OcrEngine(settings)
    status = engine.doctor()
    if args.check or status["available"]:
        print(json.dumps(status, indent=2))
        return 0 if status["available"] else 1
    if engine.runtime.exists():
        raise SystemExit(
            "An OCR runtime already exists but failed its check: "
            + status["detail"]
            + "\nSee OCR.md; this script will not overwrite it."
        )
    if not all(
        shutil.which(name)
        for name in (
            "apt-get",
            "apt-cache",
            "dpkg-deb",
            "bwrap",
            "prlimit",
            "pdfinfo",
            "pdftoppm",
            "pdftotext",
        )
    ):
        raise SystemExit("Install the native prerequisites listed in OCR.md first.")
    dependencies = subprocess.run(
        ["apt-cache", "depends", "libtesseract5"], check=True, capture_output=True, text=True
    ).stdout
    leptonica = re.search(r"\b(libleptonica\d+)\b", dependencies)
    if not leptonica:
        raise SystemExit(
            "No compatible Leptonica package in the configured apt repositories. See OCR.md."
        )
    engine.runtime.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(
        prefix=".ocr-install-", dir=engine.runtime.parent
    ) as temporary:
        stage = Path(temporary) / "runtime"
        stage.mkdir(mode=0o700)
        packages = stage / "packages"
        packages.mkdir()
        subprocess.run(
            [
                "apt-get",
                "download",
                "tesseract-ocr",
                "libtesseract5",
                leptonica[1],
                "tesseract-ocr-eng",
                "tesseract-ocr-osd",
            ],
            cwd=packages,
            check=True,
        )
        for package in packages.glob("*.deb"):
            subprocess.run(["dpkg-deb", "-x", str(package), str(stage)], check=True)
        candidate = OcrEngine(settings)
        candidate.runtime = stage
        result = candidate.doctor()
        if not result["available"]:
            raise SystemExit(
                "Runtime validation failed: "
                + result["detail"]
                + "\nUse the system package installation in OCR.md to resolve missing native dependencies."
            )
        stage.rename(engine.runtime)
    print(json.dumps(engine.doctor(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
