#!/usr/bin/env python3
"""
Generate the LIMA face sprite frames (Assets/face/lima_face.001.png ... .015.png).

Design goals (LIMA design research): friendly and approachable, clearly a robot
(not a realistic human face), and not childlike. Built for a purple robot body:
a plum screen keeps glare low and frames soft mint eyes.

What makes it read as friendly rather than ominous (v2, 2026-12):
  * big, round eyes set low and fairly close together, with the smile close
    underneath, so the features form one compact group (a large empty
    forehead and a far-away mouth read as a stare);
  * white highlights in the eyes, so they look alive instead of blank;
  * a wide smile with rounded ends;
  * small pink cheeks tucked under the eyes (the old wide-set cheek marks in
    the middle band looked like a stretched-out nose);
  * a soft lighter centre on the screen instead of a flat dark field.

The face engine cuts every frame into three horizontal bands and animates them
independently; the band limits for "lima" live in face_definitions.py and are
mirrored in BANDS below. Nothing may be drawn in (or glow into) the Nose band,
or the bands would not line up when eyes and mouth come from different frames;
main() checks this and refuses to write frames that break it.

Frame numbers follow the face engine's convention (see face_definitions.py):
    1 idle | 1-7 blink (eyes) | 1-4 talk (mouth, 1 = closed) | 8-9 smile (mouth)
    10-11 look_right | 12-13 look_left | 14 look_up | 15 look_down
"look_right" is the robot's right, so the eyes move toward the viewer's left.

    python tools/generate_lima_face.py            # write the frames
    python tools/generate_lima_face.py --preview  # also write a contact sheet to data/
Edit PALETTE / GEOMETRY below and rerun to restyle.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "Assets" / "face"
W, H = 1280, 720
SS = 2  # supersampling for smooth edges

# Must match CHARACTERS["lima"]["part_slices"] in src/gigi/expression/face_definitions.py
BANDS = {"Eyes": (0.0, 0.60), "Nose": (0.60, 0.64), "Mouth": (0.64, 1.0)}

PALETTE = {
    "screen": (34, 24, 58),        # plum, edges
    "screen_centre": (52, 38, 86),  # lighter plum behind the features
    "eye": (150, 244, 218),        # soft mint
    "eye_glow": (90, 220, 190),
    "highlight": (255, 255, 255),
    "mouth": (150, 244, 218),
    "cheek": (255, 138, 186),      # warm pink, drawn translucent
}
GEOMETRY = {
    "eye_cx": (505, 775),   # left/right eye centres (viewer's view)
    "eye_cy": 292,          # inside the Eyes band (0-432 px)
    "eye_w": 150,
    "eye_h": 162,
    "cheek_dx": 92,         # cheek offset outward from the eye centre
    "cheek_cy": 384,
    "mouth_cy": 540,        # inside the Mouth band (460-720 px)
    "smile_w": 190,
}

# eye state per frame: (openness 0..1, dx, dy, happy)
EYES = {
    1: (1.0, 0, 0, False), 2: (0.7, 0, 0, False), 3: (0.35, 0, 0, False), 4: (0.06, 0, 0, False),
    5: (0.35, 0, 0, False), 6: (0.7, 0, 0, False), 7: (1.0, 0, 0, False),
    8: (1.0, 0, 0, True), 9: (1.0, 0, 0, True),
    10: (1.0, -28, 0, False), 11: (1.0, -56, 0, False),
    12: (1.0, 28, 0, False), 13: (1.0, 56, 0, False),
    14: (0.95, 0, -26, False), 15: (0.85, 0, 16, False),
}
# mouth state per frame: ("smile", size) | ("open", height) | ("grin", height)
MOUTH = {1: ("smile", 1.0), 2: ("open", 22), 3: ("open", 38), 4: ("open", 54), 8: ("smile", 1.25), 9: ("grin", 52)}


def s(v):
    return int(round(v * SS))


def round_line(d: ImageDraw.ImageDraw, points, width, color):
    """A thick polyline with rounded ends and joints."""
    pts = [(s(x), s(y)) for x, y in points]
    d.line(pts, fill=color, width=s(width), joint="curve")
    r = s(width) / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def arc_points(cx, cy, w, depth, n=40, upward=False):
    """Points along a shallow curve |w| wide; the middle sits `depth` below (or above) the ends."""
    pts = []
    for i in range(n + 1):
        t = -1 + 2 * i / n
        y = cy + depth * (1 - t * t) * (-1 if upward else 1)
        pts.append((cx + t * w / 2, y))
    return pts


def draw_eye(layer: Image.Image, cx, cy, openness, happy):
    g, p = GEOMETRY, PALETTE
    d = ImageDraw.Draw(layer)
    w, h = g["eye_w"], g["eye_h"]
    if happy:
        # upward-curved "smiling" eye
        round_line(d, arc_points(cx, cy + 12, w * 0.85, 34, upward=True), 24, p["eye"] + (255,))
        return
    eh = max(h * openness, 16)
    r = min(w, eh) / 2
    box = (s(cx - w / 2), s(cy - eh / 2), s(cx + w / 2), s(cy + eh / 2))

    mask = Image.new("L", layer.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=s(r), fill=255)
    d.rounded_rectangle(box, radius=s(r), fill=p["eye"] + (255,))

    if openness < 0.3:
        return
    # Highlights, clipped to the eye so they disappear neatly while blinking.
    hl = Image.new("L", layer.size, 0)
    dh = ImageDraw.Draw(hl)
    for ox, oy, rad in ((0.20, -0.22, 24), (-0.22, 0.20, 10)):
        hx, hy = cx + ox * w, cy + oy * h * openness
        rad *= min(1.0, openness / 0.7)  # shrink while the eye closes, so they are not cut off
        dh.ellipse((s(hx - rad), s(hy - rad), s(hx + rad), s(hy + rad)), fill=235)
    hl = ImageChops.multiply(hl, mask)
    white = Image.new("RGBA", layer.size, p["highlight"] + (255,))
    layer.paste(white, (0, 0), hl)


def draw_mouth(d: ImageDraw.ImageDraw, kind, size):
    g, p = GEOMETRY, PALETTE
    cx, cy = W / 2, g["mouth_cy"]
    color = p["mouth"] + (255,)
    if kind == "smile":
        w = g["smile_w"] * size
        round_line(d, arc_points(cx, cy - 14 * size, w, 30 * size), 17, color)
    elif kind in ("open", "grin"):
        # A "D" shape: flat top, round bottom, like an open smile.
        w = g["smile_w"] * (0.42 + size / 150) if kind == "open" else g["smile_w"] * 0.95
        top = cy - 14 - (6 if kind == "grin" else 0)
        box = (s(cx - w / 2), s(top - size), s(cx + w / 2), s(top + size))
        d.chord(box, start=0, end=180, fill=color)
        # soften the top corners
        d.rounded_rectangle((s(cx - w / 2), s(top - 6), s(cx + w / 2), s(top + 6)), radius=s(6), fill=color)


def background() -> Image.Image:
    """Plum screen with a soft, lighter glow behind the features."""
    p = PALETTE
    small_w, small_h = W // 8, H // 8
    bg = Image.new("RGB", (small_w, small_h))
    px = bg.load()
    cx, cy = small_w / 2, small_h * 0.55
    for y in range(small_h):
        for x in range(small_w):
            dist = math.hypot((x - cx) / (small_w * 0.55), (y - cy) / (small_h * 0.75))
            t = min(1.0, dist) ** 1.6
            px[x, y] = tuple(int(c0 + (c1 - c0) * t) for c0, c1 in zip(p["screen_centre"], p["screen"], strict=True))
    return bg.resize((s(W), s(H)), Image.BICUBIC).filter(ImageFilter.GaussianBlur(s(8))).convert("RGBA")


_BG = None


def render_frame(n: int) -> Image.Image:
    global _BG
    g, p = GEOMETRY, PALETTE
    if _BG is None:
        _BG = background()
    base = _BG.copy()

    # features drawn on their own layer so we can add a soft glow underneath
    feat = Image.new("RGBA", base.size, (0, 0, 0, 0))
    openness, dx, dy, happy = EYES.get(n, EYES[1])
    for cx in g["eye_cx"]:
        draw_eye(feat, cx + dx, g["eye_cy"] + dy, openness, happy)
    kind, size = MOUTH.get(n, MOUTH[1])
    draw_mouth(ImageDraw.Draw(feat), kind, size)

    glow = feat.filter(ImageFilter.GaussianBlur(s(12)))
    tint = Image.new("RGBA", base.size, p["eye_glow"] + (0,))
    tint.putalpha(glow.getchannel("A").point(lambda a: int(a * 0.45)))
    base = Image.alpha_composite(base, tint)

    # Cheeks stay put (they are part of the face, not the eyes) and fade while blinking less than eyes.
    cheeks = Image.new("RGBA", base.size, (0, 0, 0, 0))
    dc = ImageDraw.Draw(cheeks)
    for cx in g["eye_cx"]:
        ox = -g["cheek_dx"] if cx < W / 2 else g["cheek_dx"]
        x, y = cx + ox, g["cheek_cy"]
        dc.ellipse((s(x - 40), s(y - 15), s(x + 40), s(y + 15)), fill=p["cheek"] + (110,))
    cheeks = cheeks.filter(ImageFilter.GaussianBlur(s(7)))
    base = Image.alpha_composite(base, cheeks)
    base = Image.alpha_composite(base, feat)
    return base.resize((W, H), Image.LANCZOS)


def band_rows(name: str) -> tuple[int, int]:
    a, b = BANDS[name]
    return math.floor(H * a), math.floor(H * b)


def check_bands(frames: dict[int, Image.Image]) -> list[str]:
    """Every frame must have an identical Nose band, so mixed eye/mouth frames line up."""
    top, bottom = band_rows("Nose")
    ref = frames[1].crop((0, top, W, bottom)).convert("RGB")
    problems = []
    for n, img in frames.items():
        diff = ImageChops.difference(ref, img.crop((0, top, W, bottom)).convert("RGB")).getbbox()
        if diff:
            problems.append(f"frame {n}: features reach into the Nose band (rows {top}-{bottom}) at {diff}")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true", help="also write data/lima_face_preview.png")
    args = ap.parse_args()
    frames = {n: render_frame(n) for n in range(1, 16)}
    problems = check_bands(frames)
    if problems:
        raise SystemExit("Not writing frames:\n  " + "\n  ".join(problems))
    for n, img in frames.items():
        img.save(OUT_DIR / f"lima_face.{n:03d}.png")
    print(f"Wrote 15 frames to {OUT_DIR}")
    if args.preview:
        thumb_w, thumb_h = W // 4, H // 4
        sheet = Image.new("RGB", (thumb_w * 5, thumb_h * 3), (0, 0, 0))
        for i, n in enumerate(range(1, 16)):
            sheet.paste(frames[n].convert("RGB").resize((thumb_w, thumb_h)), ((i % 5) * thumb_w, (i // 5) * thumb_h))
        out = ROOT / "data" / "lima_face_preview.png"
        out.parent.mkdir(exist_ok=True)
        sheet.save(out)
        print(f"Preview: {out}")


if __name__ == "__main__":
    main()
