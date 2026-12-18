"""Bounded, offline native OCR. Decoders only see the selected input and scratch space."""

from __future__ import annotations

import csv
import io
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

from .sandbox import CommandSandbox
from .streaming import Cancelled

MAX_TEXT = 50000
MAX_PREVIEW = 2 * 1024**2
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
SUFFIXES = IMAGE_SUFFIXES | {".pdf"}

# Executed by system Python inside the same restricted namespace as native tools.
# Frame selection also makes multi-page TIFF sources page-addressable.
IMAGE_SCRIPT = """
import sys, json, warnings
from PIL import Image, ImageOps
Image.MAX_IMAGE_PIXELS = 25_000_000
warnings.simplefilter('error', Image.DecompressionBombWarning)
with Image.open('/input', formats=['PNG','JPEG','WEBP','BMP','TIFF']) as image:
    pages = image.n_frames
    if pages > 1000: raise ValueError('Image exceeds 1000 frames')
    if sys.argv[1] == 'info':
        print(pages)
    else:
        image.seek(int(sys.argv[1])-1)
        if image.width * image.height > 25_000_000:
            raise ValueError('Selected frame exceeds 25 million pixels')
        image.load()
        image = ImageOps.exif_transpose(image).convert('RGBA')
        background = Image.new('RGBA', image.size, 'white')
        background.alpha_composite(image)
        image = background.convert('RGB')
        image.thumbnail((2400, 2400))
        image.save('/output/page.png')
        image.thumbnail((1200, 1200))
        image.save('/output/preview.jpg', quality=80)
"""


class OcrEngine:
    def __init__(self, settings):
        self.runtime = (
            Path(os.getenv("JARVIS_OCR_RUNTIME", str(settings.home / "ocr-runtime")))
            .expanduser()
            .resolve()
        )

    def tool(self, name):
        system = shutil.which(name, path="/usr/bin:/bin")
        if system:
            return system
        if (self.runtime / "usr/bin" / name).is_file():
            return "/ocr-runtime/usr/bin/" + name
        raise ValueError("OCR tools are missing. See OCR.md or run scripts/setup_ocr.py.")

    def run(self, argv, directory, cancel, source=None, timeout=60, output_limit=2 * 1024**2):
        base = CommandSandbox.base()
        if argv[0] == "/usr/bin/python3":
            import PIL

            interpreter = Path(sys.executable).resolve()
            if not interpreter.is_relative_to("/usr"):
                raise ValueError("OCR requires a Python interpreter installed under /usr")
            package = Path(PIL.__file__).parent
            base += ["--ro-bind", str(package), "/ocr-python/PIL"]
            libs = package.parent / "pillow.libs"
            if libs.is_dir():
                base += ["--ro-bind", str(libs), "/ocr-python/pillow.libs"]
            base += ["--setenv", "PYTHONPATH", "/ocr-python"]
            argv = [str(interpreter), *("-s" if arg == "-I" else arg for arg in argv[1:])]
        if self.runtime.is_dir():
            base += ["--ro-bind", str(self.runtime), "/ocr-runtime"]
            libraries = sorted((self.runtime / "usr/lib").glob("*-linux-gnu"))
            if libraries:
                base += [
                    "--setenv",
                    "LD_LIBRARY_PATH",
                    ":".join("/ocr-runtime/usr/lib/" + p.name for p in libraries),
                ]
            data = self.runtime / "usr/share/tesseract-ocr/5/tessdata"
            if data.is_dir():
                base += [
                    "--setenv",
                    "TESSDATA_PREFIX",
                    "/ocr-runtime/usr/share/tesseract-ocr/5/tessdata",
                ]
        if source:
            if not stat.S_ISREG(Path(source).lstat().st_mode):
                raise ValueError("Decoder input must be a regular file, not a link")
            base += ["--ro-bind", str(source), "/input"]
        base += [
            "--bind",
            str(directory),
            "/output",
            "--setenv",
            "OMP_THREAD_LIMIT",
            "2",
            "--chdir",
            "/output",
            "--remount-ro",
            "/",
            "--",
        ]
        limits = [
            "/usr/bin/prlimit",
            "--as=1610612736",
            "--cpu=60",
            "--nofile=64",
            "--fsize=33554432",
            "--",
            *argv,
        ]
        process = subprocess.Popen(
            base + limits,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if cancel.is_set():
                        raise Cancelled("Extraction paused or cancelled")
                    if time.monotonic() >= deadline:
                        raise ValueError("Page extraction exceeded its time limit")
                    if selector.select(0.1):
                        block = os.read(process.stdout.fileno(), 65536)
                        if not block:
                            break
                        output.extend(block)
                        if len(output) > output_limit:
                            raise ValueError("Page extraction exceeded its output limit")
                process.wait(timeout=2)
                if process.returncode:
                    raise ValueError(
                        "Local extraction failed: " + output.decode(errors="replace")[-1000:]
                    )
                return output.decode(errors="replace")
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
            process.stdout.close()

    def doctor(self):
        import tempfile
        from threading import Event

        try:
            for name in ("pdfinfo", "pdftoppm", "pdftotext", "tesseract"):
                self.tool(name)
            with tempfile.TemporaryDirectory(prefix="jarvis-ocr-check-") as temp:
                self.run(
                    ["/usr/bin/python3", "-I", "-c", "from PIL import Image"],
                    temp,
                    Event(),
                    timeout=10,
                )
                languages = self.run(
                    [self.tool("tesseract"), "--list-langs"], temp, Event(), timeout=10
                )
            languages = [
                s
                for s in languages.splitlines()
                if re.fullmatch(r"[a-zA-Z_]{2,30}", s) and s != "osd"
            ]
            if not languages:
                raise ValueError("Install at least one Tesseract language pack")
            return {
                "available": True,
                "languages": languages,
                "detail": "Local OCR ready · no network · two CPU threads",
            }
        except (OSError, ValueError, PermissionError, subprocess.SubprocessError) as exc:
            return {"available": False, "languages": [], "detail": str(exc)}

    def pages(self, source, suffix, directory, cancel):
        if suffix == ".pdf":
            info = self.run([self.tool("pdfinfo"), "/input"], directory, cancel, source)
            if re.search(r"^Encrypted:\s+yes", info, re.M):
                raise ValueError("Encrypted PDFs are unsupported; supply an unlocked copy")
            match = re.search(r"^Pages:\s+(\d+)", info, re.M)
            if not match:
                raise ValueError("Cannot determine the PDF page count")
            pages = int(match[1])
        else:
            pages = int(
                self.run(
                    ["/usr/bin/python3", "-I", "-c", IMAGE_SCRIPT, "info"],
                    directory,
                    cancel,
                    source,
                )
            )
        if not 1 <= pages <= 1000:
            raise ValueError("Source must contain 1–1000 pages or frames")
        return pages

    def extract(self, source, suffix, page, language, layout, directory, cancel, force_ocr=False):
        directory = Path(directory)
        native_text = ""
        if suffix == ".pdf":
            self.run(
                [
                    self.tool("pdftoppm"),
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    "-singlefile",
                    "-scale-to",
                    "2400",
                    "-png",
                    "/input",
                    "/output/page",
                ],
                directory,
                cancel,
                source,
            )
            self.run(
                [
                    self.tool("pdftotext"),
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    "-layout",
                    "/input",
                    "/output/native.txt",
                ],
                directory,
                cancel,
                source,
            )
            native_text = self.read_text(directory / "native.txt").strip()
            self.run(
                ["/usr/bin/python3", "-I", "-c", IMAGE_SCRIPT, "1"],
                directory,
                cancel,
                directory / "page.png",
            )
        else:
            self.run(
                ["/usr/bin/python3", "-I", "-c", IMAGE_SCRIPT, str(page)], directory, cancel, source
            )
        confidence = None
        if native_text and not force_ocr:
            text, method = native_text, "pdf_text"
        else:
            self.run(
                [
                    self.tool("tesseract"),
                    "/output/page.png",
                    "/output/result",
                    "-l",
                    language,
                    "--psm",
                    str(layout),
                    "txt",
                    "tsv",
                ],
                directory,
                cancel,
            )
            text, method = self.read_text(directory / "result.txt").strip(), "tesseract"
            tsv = self.read_file(directory / "result.tsv", 8 * 1024**2)
            values = [
                float(row["conf"])
                for row in csv.DictReader(io.StringIO(tsv.decode()), delimiter="\t")
                if row.get("level") == "5"
                and row.get("text", "").strip()
                and float(row["conf"]) >= 0
            ]
            if values:
                confidence = round(sum(values) / len(values), 1)
        preview = self.read_file(directory / "preview.jpg", MAX_PREVIEW)
        return {"text": text, "method": method, "confidence": confidence, "preview": preview}

    @staticmethod
    def read_file(path, limit):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Decoder output must be a regular file")
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Decoder output exceeds its size limit")
        return raw

    @staticmethod
    def read_text(path):
        raw = OcrEngine.read_file(path, MAX_TEXT * 4)
        text = raw.decode("utf-8", errors="replace").replace("\x00", "")
        if len(raw) > MAX_TEXT * 4 or len(text) > MAX_TEXT:
            raise ValueError("Extracted page exceeds 50,000 characters")
        return text
