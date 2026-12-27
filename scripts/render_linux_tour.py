"""Render a silent, offline walkthrough from three reviewed screenshots.

Needs Python 3.11+, Pycairo, Lato, FFmpeg with libx264, and ffprobe.
From the repository root, use a new output directory.

    python3 scripts/render_linux_tour.py --output preview --stills-only
    python3 scripts/render_linux_tour.py --output media

No server, model, browser, recording device or personal library is used.
Screen excerpts come from the public 3.1 and 3.3 examples. The pointer,
typing, acceptance test and hardware diagrams are illustrations.
"""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import cairo

W, H, FPS = 1600, 900, 24
WHITE, TEXT, MUTED = "f5f8ff", "c3d1ef", "9baecd"
MINT, BLUE, VIOLET = "64efce", "91baff", "b8a5ff"
EDGE, PANEL, DEEP = "34466b", "111e36", "0a1224"
FILES = {
    "home-33": "746d514bd0fbfb143cfa3f7c00d67519a34325bc9d08324a3ea759a861812c4d",
    "build-brief-31": "6d1d6c51f528f691ee529100e006bb8e3a9d2fb40b64e3f6dca63718c60c4b9e",
    "pair-33": "d4346759b5648d83c481a79c0aaedb7ac9cd0b41098699b2845ca2c37c31b955",
}
ASSETS = Path(__file__).resolve().parents[1] / "docs"
NAME = "jarvis-local-linux"


@lru_cache
def read_screen(name):
    path = ASSETS / f"{name}.png"
    if hashlib.sha256(path.read_bytes()).hexdigest() != FILES[name]:
        raise ValueError(f"Review the updated synthetic screenshot before use: {name}")
    return cairo.ImageSurface.create_from_png(str(path))


@lru_cache
def rgb(color):
    return tuple(v / 255 for v in bytes.fromhex(color))


def ink(c, color, opacity=1):
    c.set_source_rgba(*rgb(color), opacity)


def ease(t, start=0, end=1):
    p = max(0, min(1, (t - start) / (end - start)))
    return p * p * (3 - 2 * p)


def path(c, x, y, w, h, radius):
    r = min(radius, w / 2, h / 2)
    c.new_sub_path()
    for i, (cx, cy) in enumerate(
        ((x + w - r, y + r), (x + w - r, y + h - r), (x + r, y + h - r), (x + r, y + r))
    ):
        c.arc(cx, cy, r, (i - 1) * math.pi / 2, i * math.pi / 2)
    c.close_path()


def box(c, x, y, w, h, color=PANEL, r=18, outline=None, a=1, weight=1.5):
    if w <= 0 or h <= 0:
        return
    path(c, x, y, w, h, r)
    if color:
        ink(c, color, a)
        c.fill_preserve()
    if outline:
        ink(c, outline, a)
        c.set_line_width(weight)
        c.stroke()
    c.new_path()


def dot(c, x, y, radius, color=MINT, a=1):
    c.arc(x, y, radius, 0, math.tau)
    ink(c, color, a)
    c.fill()


def line(c, points, color, width=2, a=1):
    c.move_to(*points[0])
    for p in points[1:]:
        c.line_to(*p)
    ink(c, color, a)
    c.set_line_width(width)
    c.stroke()


def text(c, x, y, label, size=30, color=WHITE, *, bold=False, align=0, a=1, limit=None):
    c.select_font_face(
        "Lato",
        cairo.FONT_SLANT_NORMAL,
        cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL,
    )
    c.set_font_size(size)
    advance = c.text_extents(label).x_advance
    if limit is not None and advance > limit:
        raise ValueError(f"{label} is {advance}px wide. Expected at most {limit}px.")
    ink(c, color, a)
    c.move_to(round(x - align * advance), round(y))
    c.show_text(label)
    c.new_path()


def lines(c, x, y, parts, size=32, leading=44, color=TEXT, bold=False, limit=None):
    for i, part in enumerate(parts):
        text(c, x, y + i * leading, part, size, color, bold=bold, limit=limit)


def logo(c, x, y, size):
    # Matches the vector mark in the dashboard.
    c.save()
    c.translate(x, y)
    c.scale(size / 30, size / 30)
    gradient = cairo.LinearGradient(0, 0, 30, 30)
    gradient.add_color_stop_rgb(0, *rgb("749fff"))
    gradient.add_color_stop_rgb(1, *rgb("5041f6"))
    path(c, 0, 0, 30, 30, 8)
    c.set_source(gradient)
    c.fill()
    c.translate(3, 3)
    line(
        c,
        [
            (4, 8),
            (12, 3),
            (20, 8),
            (20, 16),
            (12, 21),
            (4, 16),
            (4, 12),
            (12, 17),
            (16, 14.5),
            (16, 9.8),
        ],
        WHITE,
        1.9,
    )
    line(c, [(8, 10.5), (12, 8.1), (12, 13.1)], WHITE, 1.9)
    c.restore()


@lru_cache
def background():
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    c = cairo.Context(surface)
    ink(c, DEEP)
    c.paint()
    for x, y, r, color, alpha in [
        (1380, 150, 950, "414798", 0.37),
        (250, 860, 850, "116c78", 0.24),
    ]:
        g = cairo.RadialGradient(x, y, 5, x, y, r)
        g.add_color_stop_rgba(0, *rgb(color), alpha)
        g.add_color_stop_rgba(1, *rgb(color), 0)
        c.set_source(g)
        c.paint()
    for x in range(40, 1600, 32):
        for y in range(10, 900, 32):
            dot(c, x, y, 1.05, BLUE, 0.115)
    return surface


def header(c, label, phase, time):
    logo(c, 78, 42, 44)
    text(c, 137, 74, "JARVIS Local", 30, bold=True)
    line(c, [(339, 50), (339, 79)], EDGE)
    text(c, 367, 73, label, 23, TEXT, bold=True)
    dot(c, 1513, 64, 5, MINT)
    text(c, 1490, 72, phase, 21, MINT, bold=True, align=1)
    # The inter-shot cut never affects progress.
    for start, end in zip(CUTS, CUTS[1:]):
        x = 80 + 1440 * start / CUTS[-1]
        w = 1440 * (end - start) / CUTS[-1] - 6
        box(c, x, 847, w, 5, EDGE)
        box(c, x, 847, w * min(1, max(0, (time - start) / (end - start))), 5, MINT)


def image(c, name, view, x, y, width):
    sx, sy, sw, sh = view
    scale = width / sw
    h = sh * scale
    box(c, x - 6, y + 10, width + 12, h + 7, "020711", 27, a=0.25)
    c.save()
    path(c, x, y, width, h, 22)
    c.clip()
    c.translate(x, y)
    c.scale(scale, scale)
    c.set_source_surface(read_screen(name), -sx, -sy)
    c.get_source().set_filter(cairo.FILTER_BILINEAR)
    c.paint()
    c.restore()
    box(c, x, y, width, h, None, 22, "415079")
    return lambda u, v: (x + scale * (u - sx), y + scale * (v - sy))


def pointer(c, t, begin, end, duration=1):
    if t < 0 or t > duration + 1.1:
        return
    p = ease(t, 0, duration)
    x, y = (a + (b - a) * p for a, b in zip(begin, end))
    y -= math.sin(math.pi * p) * 33
    opacity = ease(t, 0, 0.2) * (1 - ease(t, duration + 0.65, duration + 1.1))
    hit = ease(t, duration + 0.08, duration + 0.68)
    if 0 < hit < 1:
        dot(c, x, y, 12 + hit * 42, MINT, 0.22 * (1 - hit))
        c.arc(x, y, 10 + hit * 37, 0, math.tau)
        ink(c, MINT, 1 - hit)
        c.set_line_width(4)
        c.stroke()
    c.save()
    c.translate(x, y)
    c.move_to(0, 0)
    for p in [(3, 35), (12, 26), (21, 43), (28, 39), (20, 23), (34, 22)]:
        c.line_to(*p)
    c.close_path()
    ink(c, WHITE, opacity)
    c.fill_preserve()
    ink(c, "080e1a", opacity)
    c.set_line_width(2)
    c.stroke()
    c.restore()


def focus(c, t, xy, wh):
    box(c, *xy, *wh, None, 15, MINT, ease(t, 0, 0.4) * (1 - ease(t, 2.9, 3.3)), 3)


def wave(c, t):
    for j in range(26):
        p = j / 25
        pts = []
        for x in range(-20, W + 25, 8):
            f = x / W
            y = 650 + (50 + 34 * math.cos(f * 9 + 0.4 * t)) * math.sin(f * 8 + p * 2 + 0.46 * t)
            y += 95 * (p - 0.5) * math.cos(9 * f - 0.3 * t)
            pts.append((x, y))
        line(c, pts, VIOLET if j < 12 else MINT, 1.55, 0.2 + 0.25 * math.sin(math.pi * p))


def title(c, t, end=False):
    wave(c, t + 3 * end)
    logo(c, 744, 120, 112)
    text(c, 800, 369, "JARVIS Local", 120, bold=True, align=0.5)
    label = (
        "Try the offline archive demo in the README."
        if end
        else "Plan a small app. See when extra PCs help."
    )
    text(c, 800, 454, label, 47, TEXT, align=0.5)
    caption = (
        "SINGLE-USER LINUX PROTOTYPE" if end else "LINUX WALKTHROUGH    /    SYNTHETIC EXAMPLES"
    )
    text(c, 800, 531, caption, 23, MINT, bold=True, align=0.5)


def home(c, t):
    text(c, 80, 185, "Start with a weekend packing list.", 61, bold=True)
    text(
        c,
        80,
        245,
        "Open Build software, then choose Build AI app and Try Build Brief.",
        33,
        TEXT,
    )
    pt = image(c, "home-33", (249, 70, 1174, 484), 156, 287, 1288)
    focus(c, t - 1.8, pt(273, 374), (410, 85))
    pointer(c, t - 2.65, pt(897, 285), pt(481, 423), 1.55)


def idea(c, t):
    text(c, 84, 235, "BUILD BRIEF", 23, MINT, bold=True)
    lines(c, 80, 319, ["Describe what", "the app should do."], 64, 75, WHITE, True, 668)
    lines(
        c,
        84,
        489,
        ["Count the items you’ve packed.", "Keep the list available offline."],
        34,
        50,
        limit=658,
    )
    text(c, 84, 669, "Choose Write brief.", 36, BLUE, bold=True, a=ease(t, 4.4, 5))
    pt = image(c, "build-brief-31", (6, 120, 574, 568), 820, 120, 690)
    # Reveal the two lines of the sample already present in the screenshot.
    for i, (x, y, w, duration) in enumerate([(45, 351, 462, 2), (45, 376, 346, 1.5)]):
        amount = ease(t, 0.4 + 2 * i, 0.4 + 2 * i + duration)
        xy = pt(x + w * amount, y)
        box(c, *xy, (1 - amount) * w * 690 / 574, 29, "0c0f18", 0)
        if 0 < amount < 1:
            box(c, *xy, 2, 25, MINT)
    box(c, *pt(375, 570), 226, 34, "121824", 0, a=1 - ease(t, 3.9, 4.2))
    focus(c, t - 4.35, pt(28, 609), (316, 71))
    pointer(c, t - 4.86, pt(465, 400), pt(185, 645), 1.7)


def test(c, t):
    text(c, 80, 187, "What should survive a reload?", 61, bold=True)
    text(
        c,
        80,
        245,
        "Turn the brief into a check you can run after building the app.",
        33,
        TEXT,
    )
    image(c, "build-brief-31", (590, 123, 579, 281), 80, 302, 872)
    text(c, 84, 792, "Review the proposed code before you save it.", 30, BLUE, bold=True)
    box(c, 997, 302, 523, 502, PANEL, 22, EDGE)
    text(c, 1033, 355, "EXAMPLE CHECK", 21, BLUE, bold=True)
    packed = t >= 3.15
    text(c, 1033, 425, f"{int(packed)} of 4 packed", 44, WHITE, bold=True)
    box(c, 1033, 456, 451, 9, EDGE)
    box(c, 1033, 456, 451 * 0.25 * ease(t, 3.15, 3.6), 9, MINT)
    for i, label in enumerate(["Water bottle", "Compass", "Lunch", "Sketchbook"]):
        y = 524 + 61 * i
        checked = packed and i == 0
        box(
            c,
            1035,
            y - 22,
            26,
            26,
            MINT if checked else None,
            6,
            MINT if checked else BLUE,
        )
        if checked:
            line(c, [(1041, y - 10), (1046, y - 5), (1056, y - 15)], DEEP, 3)
        text(c, 1080, y, label, 30, MINT if checked else TEXT)
    pointer(c, t - 1.83, (1435, 648), (1046, 516), 1.22)
    spin = ease(t, 4.6, 5.8)
    if t > 4.6:
        c.save()
        c.translate(1453, 405)
        c.rotate(math.tau * spin)
        c.arc(0, 0, 20, 0.6, math.tau - 0.25)
        ink(c, MINT)
        c.set_line_width(3.7)
        c.stroke()
        line(c, [(8, -8), (20, -4), (24, -16)], MINT, 3.7)
        c.restore()
        box(c, 1020, 481, 470, 244, PANEL, 14, a=0.96 * math.sin(spin * math.pi))
        text(c, 1034, 773, "After reload", 25, MINT, bold=True, a=spin)


def pair(c, t):
    text(c, 84, 220, "OPTIONAL SETUP", 23, MINT, bold=True)
    lines(c, 80, 302, ["Want a second", "opinion?"], 66, 76, WHITE, True)
    lines(
        c,
        84,
        474,
        [
            "On Home, choose Add PC.",
            "Select Run an AI model on a",
            "trusted Linux PC with a model.",
        ],
        34,
        50,
    )
    text(c, 84, 697, "Confirm on both computers.", 34, BLUE, bold=True, a=ease(t, 3.2, 4))
    pt = image(c, "pair-33", (16, 143, 358, 558), 932, 114, 445)
    focus(c, t - 2.5, pt(30, 332), (410, 119))
    pointer(c, t - 3.1, pt(276, 569), pt(226, 392), 1.35)


def wire(c, start, end, t):
    x1, y1 = start
    x2, y2 = end

    def point(p):
        return (x1 + (x2 - x1) * p, y1 + (y2 - y1) * ease(p))

    line(c, [point(i / 70) for i in range(71)], "405883", 3.5)
    f = ease(t, 0, 1.1)
    if f > 0:
        line(c, [point(i * f / 70) for i in range(71)], MINT, 3.5)
        dot(c, *point(f), 8, MINT)


def flow(c, t):
    text(c, 80, 185, "Ask two models to check the plan.", 61, bold=True)
    text(
        c,
        80,
        245,
        "In Parallel answers, each computer drafts a reply to the same task.",
        33,
        TEXT,
    )
    for i, cy in enumerate((410, 647)):
        wire(c, (411, 529), (601, cy), t - 0.6 - 0.15 * i)
        wire(c, (997, cy), (1183, 529), t - 3.55 - 0.25 * i)
    for x, y, w, top, bottom, t0 in [
        (80, 431, 331, "Task", "Check the brief", 0),
        (601, 315, 396, "Laptop", "Draft A", 1.55),
        (601, 552, 396, "Paired PC", "Draft B", 1.75),
        (1183, 431, 337, "Laptop review", "Final answer", 4.6),
    ]:
        pulse = ease(t, t0, t0 + 0.55)
        box(c, x, y, w, 192, PANEL, 22, EDGE)
        box(c, x, y, w, 192, None, 22, MINT, pulse, 2)
        text(c, x + w / 2, y + 74, top, 29, BLUE, align=0.5, bold=True)
        text(
            c,
            x + w / 2,
            y + 132,
            bottom,
            34,
            WHITE,
            align=0.5,
            bold=True,
            a=0.45 + 0.55 * pulse,
            limit=w - 24,
        )
    text(
        c,
        800,
        797,
        "The laptop checks both drafts against the original request.",
        30,
        MINT,
        align=0.5,
        bold=True,
        a=ease(t, 4.5, 5.2),
    )


def review(c, t):
    text(c, 80, 185, "The team passed five more checks.", 61, bold=True)
    text(
        c,
        80,
        245,
        "One run per route on 18 synthetic coding, logic and evidence tasks.",
        33,
        TEXT,
    )
    box(c, 80, 305, 1440, 405, PANEL, 24, EDGE)
    for x, label in ((126, "ROUTE"), (573, "TASKS PASSED"), (1230, "MEAN TIME / TASK")):
        text(c, x, 378, label, 22, BLUE, bold=True)
    for i, (label, score, seconds, color) in enumerate(
        [("Laptop alone", 12, 6.5, BLUE), ("Two drafts + review", 17, 22.6, MINT)]
    ):
        y = 476 + i * 132
        text(c, 126, y + 12, label, 36, bold=True)
        for n in range(18):
            delay = 0.6 + 0.9 * i + 0.035 * n
            step = ease(t, delay, delay + 0.44) if n < score else 0
            box(c, 573 + n * 25, y - 27, 19, 54, EDGE, 5)
            box(c, 573 + n * 25, y - 27, 19, 54, color, 5, a=step)
        text(c, 1155, y + 12, f"{score}/18", 38, color, bold=True, align=1)
        text(c, 1454, y + 12, f"{seconds:.1f} s", 38, WHITE, align=1, bold=True)
    text(
        c,
        80,
        792,
        "The team took 16.1 seconds longer per task on average.",
        32,
        MINT,
        bold=True,
        a=ease(t, 3.1, 3.8),
    )


def shared(c, t):
    text(c, 80, 185, "Can three PCs run one large model?", 61, bold=True)
    text(
        c,
        80,
        245,
        "In a separate experiment, three CPUs and two GPUs split a 480B model.",
        33,
        TEXT,
    )
    text(c, 80, 358, "WEIGHT BUFFERS BY COMPUTER", 22, BLUE, bold=True)
    text(c, 1520, 358, "Qwen3-Coder 480B  /  Heretic IQ1_S", 25, TEXT, align=1)
    # CPU plus GPU weight buffers per host. Widths use GiB consistently.
    buffers = [
        (41.22, "Laptop", "CPU + RTX 4050", MINT),
        (22.61, "Desktop", "CPU + GTX 1060", BLUE),
        (26.85, "Desktop", "CPU only", VIOLET),
    ]
    x = 80
    total = sum(row[0] for row in buffers)
    for i, (size, label, device, color) in enumerate(buffers):
        w = 1416 * size / total
        p = ease(t, 0.5 + 0.65 * i, 1.7 + 0.65 * i)
        box(c, x, 405, w, 248, PANEL, 20, EDGE)
        box(c, x, 405, w * p, 248, color, 20, a=0.13)
        box(c, x + 21, 426, (w - 42) * p, 6, color)
        text(c, x + 35, 495, label, 32, WHITE, bold=True)
        text(c, x + 35, 542, device, 27, TEXT)
        text(c, x + 35, 618, f"{size:.2f} GiB", 44, color, bold=True, a=p)
        x += w + 12
    text(
        c,
        80,
        762,
        "The model fit across three PCs. It took nearly 13 minutes to load.",
        38,
        MINT,
        bold=True,
        a=ease(t, 3.15, 3.9),
    )


def speed(c, t):
    text(c, 80, 185, "The laptop wrote code faster.", 61, bold=True)
    text(
        c,
        80,
        245,
        "16 synthetic tasks per setup, with direct answers and no extra reasoning.",
        33,
        TEXT,
    )
    box(c, 80, 306, 1440, 406, PANEL, 24, EDGE)
    for x, label in [
        (126, "CONFIGURATION"),
        (657, "CODING TOKENS / SECOND"),
        (1256, "TASKS PASSED"),
    ]:
        text(c, x, 376, label, 22, BLUE, bold=True)
    for i, (label, rate, score, color) in enumerate(
        [
            ("Qwen 4 35B  /  laptop", 29.05, 13, MINT),
            ("Qwen 4 35B  /  three PCs", 16.44, 12, BLUE),
            ("Qwen3-Coder 480B  /  three PCs", 0.48, 14, VIOLET),
        ]
    ):
        y = 455 + i * 99
        text(c, 126, y + 11, label, 32, WHITE, bold=True, limit=518)
        box(c, 657, y - 15, 416, 30, EDGE, 7)
        box(
            c,
            657,
            y - 15,
            416 * rate / 30 * ease(t, 0.55 + 0.38 * i, 1.7 + 0.38 * i),
            30,
            color,
            7,
        )
        text(c, 1203, y + 12, f"{rate:.2f}", 36, color, bold=True, align=1)
        text(c, 1436, y + 12, f"{score}/16", 36, WHITE, bold=True, align=1)
    text(
        c,
        80,
        791,
        "On this hardware, we kept the laptop’s 35B model as the default.",
        31,
        MINT,
        bold=True,
        a=ease(t, 3.1, 3.9),
    )


CUTS = [0, 5, 11, 19, 28, 35, 43, 51, 60, 70, 76]
SHOTS = [title, home, idea, test, pair, flow, review, shared, speed, title]
LABELS = [
    "",
    "01    /    Home",
    "02    /    Build AI app",
    "03    /    Acceptance test",
    "04    /    Add PC",
    "05    /    Parallel answers",
    "06    /    Two-PC results",
    "07    /    Shared model",
    "08    /    Three-PC results",
    "",
]


def frame(time):
    out = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    c = cairo.Context(out)
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.set_line_join(cairo.LINE_JOIN_ROUND)
    c.set_source_surface(background())
    c.paint()
    i = max(n for n, start in enumerate(CUTS[:-1]) if time >= start)
    t, left = time - CUTS[i], CUTS[i + 1] - time
    if LABELS[i]:
        phase = "SIMULATED WALKTHROUGH" if i < 6 else "MEASURED RESULTS"
        header(c, LABELS[i], phase, time)
    c.save()
    opacity = (ease(t, 0, 0.32) if i else 1) * (ease(left, 0, 0.28) if i < 9 else 1)
    if opacity < 1:
        c.push_group()
        c.translate(0, 20 * (1 - opacity) * (1 if left > 0.3 else -1))
    if i == 9:
        title(c, t, end=True)
    else:
        SHOTS[i](c, t)
    if opacity < 1:
        c.pop_group_to_source()
        c.paint_with_alpha(opacity)
    c.restore()
    return out


def render(target):
    if sys.byteorder != "little":
        raise RuntimeError("The FFmpeg pixel format assumes a little-endian CPU.")
    args = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-n",
        "-filter_threads",
        "1",
        "-f",
        "rawvideo",
        "-pixel_format",
        "bgr0",
        "-video_size",
        f"{W}x{H}",
        "-framerate",
        str(FPS),
        "-i",
        "pipe:0",
        "-an",
        "-map_metadata",
        "-1",
        "-vf",
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-preset",
        "veryfast",
        "-crf",
        "17",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-bsf:v",
        "filter_units=remove_types=6",
        "-movflags",
        "+faststart",
        str(target),
    ]
    with subprocess.Popen(args, stdin=subprocess.PIPE) as enc:
        for n in range(CUTS[-1] * FPS):
            if n % 240 == 0:
                print(f"Rendering {n // FPS} / {CUTS[-1]} s", flush=True)
            enc.stdin.write(frame(n / FPS).get_data())
    if enc.returncode:
        raise RuntimeError("FFmpeg failed.")
    metadata = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(target)]
        )
    )
    (stream,) = metadata["streams"]
    assert stream["codec_name"] == "h264" and stream["pix_fmt"] == "yuv420p"
    assert stream["width"] == W and stream["height"] == H
    assert int(stream["nb_frames"]) == CUTS[-1] * FPS and float(stream["duration"]) == CUTS[-1]
    print(f"Verified {CUTS[-1]} s, {W}×{H}, {FPS} fps, video only.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stills-only", action="store_true")
    args = parser.parse_args()
    os.nice(15)
    args.output.mkdir(parents=True, exist_ok=False)
    for name in FILES:
        read_screen(name)
    frame(2).write_to_png(str(args.output / f"{NAME}.png"))
    if args.stills_only:
        for t in (2, 8, 12, 17, 26, 32, 41, 49, 58, 68, 74):
            frame(t).write_to_png(str(args.output / f"frame-{t:02d}.png"))
    else:
        render(args.output / f"{NAME}.mp4")


if __name__ == "__main__":
    main()
