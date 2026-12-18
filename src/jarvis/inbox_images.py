"""Skip photos and artwork at inbox boundaries without decoding pixels."""

import os
import re
from functools import lru_cache

IMAGE_REASON = "JarvisInbox skips image files. The original stays untouched."
IMAGE_SAMPLE = 1024
IMAGE_SUFFIXES = frozenset(
    """
    apng avif avifs bmp dib gif heic heics heif heifs ico cur icns jfif jif jfi
    jpe jpeg jpg jpg_large jxl jp2 jpf jpm jpx j2c j2k jxr png psd psb svg svgz
    tif tiff webp xbm xpm ppm pbm pgm pnm pam pcx tga qoi hdr exr dds
    arw cr2 cr3 dng erf kdc mos mrw nef nrw orf pef raf rw2 sr2 srf srw x3f
    """.split()
)
_SVG = re.compile(
    rb"(?:<\?xml\b.*?\?>\s*)?(?:<!--.*?-->\s*)*+(?:<!DOCTYPE\s+svg\b[^>]*>\s*)?<svg(?:\s|/?>)",
    re.IGNORECASE | re.DOTALL,
)
_INSTAGRAM_IMAGES = re.compile(
    r"(?:^|/)messages/(?:inbox|archived_threads|archived|message_requests)/[^/]+/(?:photos|gifs)/",
    re.IGNORECASE,
)


def instagram_image_path(name):
    """Meta exports can omit extensions. Match the normalized media directory instead."""
    return bool(_INSTAGRAM_IMAGES.search(name))


def image_name(name):
    _, dot, suffix = name.rpartition(".")
    return (bool(dot) and suffix.lower() in IMAGE_SUFFIXES) or (
        "/" in name and instagram_image_path(name)
    )


def image_suffix(head):
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:8] == b"ftyp":
        if head[8:12] in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return ".heic"
        if head[8:12] in {b"avif", b"avis"}:
            return ".avif"
    if head.startswith((b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")):
        return ".tiff"
    if head.startswith(b"BM") and int.from_bytes(head[14:18], "little") in {
        12,
        40,
        52,
        56,
        64,
        108,
        124,
    }:
        return ".bmp"
    if head.startswith((b"\xff\x0a", b"\0\0\0\x0cJXL \r\n\x87\n")):
        return ".jxl"
    if head.startswith((b"\xff\x4f\xff\x51", b"\0\0\0\x0cjP  \r\n\x87\n")):
        return ".jp2"
    if head.startswith((b"8BPS\0\1", b"8BPS\0\2")):
        return ".psd"
    if head.startswith(b"\0\0\1\0") and 0 < int.from_bytes(head[4:6], "little") <= 256:
        return ".ico"
    if _SVG.match(head[:IMAGE_SAMPLE].removeprefix(b"\xef\xbb\xbf").lstrip()):
        return ".svg"
    return ""


def check_image(name, fd):
    """Recheck the open descriptor immediately before any hash or preservation."""
    if image_name(name) or image_suffix(os.pread(fd, IMAGE_SAMPLE, 0)):
        raise ValueError(IMAGE_REASON)


@lru_cache(maxsize=4096)
def _image_header(files, path, signature):
    # Watcher polls share only the decision, never an open descriptor or file contents.
    with files.opened(path) as fd:
        return bool(image_suffix(os.pread(fd, IMAGE_SAMPLE, 0)))


def ignored_image(files, path, info):
    if image_name(path):
        return True
    try:
        return _image_header(
            files,
            path,
            (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns),
        )
    except OSError:
        # A disappearing or unreadable entry must not hide its siblings.
        return True
