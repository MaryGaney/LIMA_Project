#!/usr/bin/env python3
"""
Generate the LIMA face sprite frames (Assets/face/lima_face.001.png ... .031.png)
and the "listening" status badge (Assets/face/listening_ear.png).

Design goals (LIMA design research): friendly and approachable, clearly a robot
(not a realistic human face), not childlike, and expressive enough that students
can tell at a glance whether LIMA is listening, thinking, glad, or concerned.

Styles:
  * mascot (default, v4): glowing aqua eyes, eyebrows, and mouth on a deep navy
    screen. Eyebrows carry the emotion (lifted when listening, one raised when
    thinking, inner ends up for empathy); thought dots rise beside the head while
    thinking; open mouths are rounded with a hint of tongue.
  * classic (--theme NAME): the v3 shapes in one of these colour themes:
  * sunrise  warm cream-to-peach screen, deep plum eyes, coral smile
  * sky      pale sky-blue screen, navy eyes, coral smile
  * lavender light lavender screen (matches the purple body), plum eyes, rose smile
  * plum     the v2 face: dark plum screen with glowing mint features

What keeps it friendly rather than ominous:
  * big, round eyes set low and close together, with the mouth close underneath,
    so the features read as one compact, friendly group;
  * white highlights in the eyes, so they look alive instead of blank;
  * rosy cheeks tucked under the eyes;
  * speaking mouths are soft rounded openings, so LIMA does not grin while
    saying something serious.

Moods (see MOODS in src/gigi/expression/face_definitions.py). Each has its own
eyes, mouth, and blink so a blink never snaps back to the neutral eyes:
  * listen   eyes a little wider and tilted, like a head tilt; small closed smile
  * think    eyes glance up to the side and narrow; small sideways mouth
  * empathy  inner eye corners raised (a soft "aww"); small gentle mouth
  * calm     relaxed, steady eyes and a small kind mouth (used for serious topics:
             never a grin while LIMA is giving crisis resources)
  * happy    smiling eye arcs and a big closed smile (reuses frames 8)

The face engine cuts every frame into three horizontal bands and animates them
independently; the band limits for "lima" live in face_definitions.py and are
mirrored in BANDS below. Nothing may be drawn in (or glow into) the Nose band,
or the bands would not line up when eyes and mouth come from different frames;
main() checks this and refuses to write frames that break it.

Frame numbers (face_definitions.py uses the same numbers):
    1 idle | 1-7 blink (eyes) | 1-4 talk (mouth, 1 = closed) | 8-9 smile / happy
    10-11 look_right | 12-13 look_left | 14 look_up | 15 look_down
    16 listen, 17-19 its blink | 20 think, 21-23 its blink
    24 empathy, 25-27 its blink | 28 calm, 29-31 its blink
"look_right" is the robot's right, so the eyes move toward the viewer's left.

    python tools/generate_lima_face.py                    # write the frames (mascot style)
    python tools/generate_lima_face.py --theme sky        # classic style in a colour theme
    python tools/generate_lima_face.py --preview          # also write a contact sheet to data/
    python tools/generate_lima_face.py --compare          # sheet comparing every style and theme

The robot slices the frames again at startup, so restart LIMA after regenerating.
Edit THEMES / GEOMETRY below and rerun to restyle.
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
FRAME_COUNT = 31

# Must match CHARACTERS["lima"]["part_slices"] in src/gigi/expression/face_definitions.py
BANDS = {"Eyes": (0.0, 0.60), "Nose": (0.60, 0.64), "Mouth": (0.64, 1.0)}

THEMES = {
    "sunrise": {
        "screen": (255, 214, 186),        # soft peach, edges
        "screen_centre": (255, 246, 228),  # warm cream behind the features
        "eye": (64, 44, 92),               # deep plum
        "glow": None,                      # light screens need no glow
        "highlight": (255, 255, 255),
        "mouth": (236, 98, 92),            # coral
        "cheek": (255, 130, 140),
        "cheek_alpha": 120,
    },
    "sky": {
        "screen": (178, 214, 245),
        "screen_centre": (232, 244, 255),
        "eye": (34, 52, 98),
        "glow": None,
        "highlight": (255, 255, 255),
        "mouth": (236, 104, 96),
        "cheek": (255, 138, 160),
        "cheek_alpha": 110,
    },
    "lavender": {
        "screen": (208, 190, 240),
        "screen_centre": (246, 240, 255),
        "eye": (70, 46, 110),
        "glow": None,
        "highlight": (255, 255, 255),
        "mouth": (222, 88, 132),
        "cheek": (255, 128, 170),
        "cheek_alpha": 110,
    },
    "plum": {  # the v2 face, kept so the team can switch back
        "screen": (34, 24, 58),
        "screen_centre": (52, 38, 86),
        "eye": (150, 244, 218),
        "glow": (90, 220, 190),
        "highlight": (255, 255, 255),
        "mouth": (150, 244, 218),
        "cheek": (255, 138, 186),
        "cheek_alpha": 110,
    },
}
PALETTE = dict(THEMES["sunrise"])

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

# Eye state per frame: (style, openness 0..1, dx, dy, scale).
# Styles: round | happy | empathy | listen (round, tilted) | calm (round, softer highlights).
EYES = {
    1: ("round", 1.0, 0, 0, 1.0), 2: ("round", 0.7, 0, 0, 1.0), 3: ("round", 0.35, 0, 0, 1.0),
    4: ("round", 0.06, 0, 0, 1.0), 5: ("round", 0.35, 0, 0, 1.0), 6: ("round", 0.7, 0, 0, 1.0),
    7: ("round", 1.0, 0, 0, 1.0),
    8: ("happy", 1.0, 0, 0, 1.0), 9: ("happy", 1.0, 0, 0, 1.0),
    10: ("round", 1.0, -28, 0, 1.0), 11: ("round", 1.0, -56, 0, 1.0),
    12: ("round", 1.0, 28, 0, 1.0), 13: ("round", 1.0, 56, 0, 1.0),
    14: ("round", 0.95, 0, -26, 1.0), 15: ("round", 0.85, 0, 16, 1.0),
}
# Mouth state per frame: (kind, size). Kinds: smile | talk | grin | small | side | soft | kind
MOUTH = {
    1: ("smile", 1.0), 2: ("talk", 20), 3: ("talk", 36), 4: ("talk", 52),
    8: ("smile", 1.3), 9: ("grin", 52),
}

# Mood frames: open eyes at the first number, then three blink frames (closing).
MOOD_FRAMES = {
    "listen": (16, ("listen", 1.0, 0, -6, 1.08), ("small", 0.62)),
    "think": (20, ("round", 0.88, 34, -30, 1.0), ("side", 1.0)),
    "empathy": (24, ("empathy", 1.0, 0, 6, 1.0), ("soft", 1.0)),
    "calm": (28, ("calm", 0.86, 0, 4, 0.98), ("kind", 1.0)),
}
BLINK_OPENNESS = (0.6, 0.28, 0.06)
for _first, (_style, _open, _dx, _dy, _scale), _mouth in MOOD_FRAMES.values():
    EYES[_first] = (_style, _open, _dx, _dy, _scale)
    MOUTH[_first] = _mouth
    for _k, _o in enumerate(BLINK_OPENNESS, start=1):
        EYES[_first + _k] = (_style, _open * _o, _dx, _dy, _scale)
        MOUTH[_first + _k] = _mouth


def s(v):
    return int(round(v * SS))


def rgba(color, alpha=255):
    return tuple(color) + (alpha,)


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


def draw_eye(layer: Image.Image, cx, cy, style, openness, scale, inner_side):
    """Draw one eye. `inner_side` is +1 if the nose side is to the right, -1 if to the left."""
    g, p = GEOMETRY, PALETTE
    d = ImageDraw.Draw(layer)
    w, h = g["eye_w"] * scale, g["eye_h"] * scale
    if style == "happy":
        round_line(d, arc_points(cx, cy + 12, w * 0.85, 34, upward=True), 24, rgba(p["eye"]))
        return
    eh = max(h * openness, 16)
    r = min(w, eh) / 2
    box = (s(cx - w / 2), s(cy - eh / 2), s(cx + w / 2), s(cy + eh / 2))

    shape = Image.new("L", layer.size, 0)
    ImageDraw.Draw(shape).rounded_rectangle(box, radius=s(r), fill=255)
    if style == "empathy" and openness > 0.2:
        # Lid line: higher at the inner corner, lower at the outer corner (a sympathetic look).
        top = cy - eh / 2
        inner_x, outer_x = cx + inner_side * w / 2, cx - inner_side * w / 2
        inner_y, outer_y = top + eh * 0.12, top + eh * 0.36
        lid = Image.new("L", layer.size, 255)
        ImageDraw.Draw(lid).polygon(
            [(s(inner_x + inner_side * 40), s(inner_y - (outer_y - inner_y) * 0.27)),
             (s(outer_x - inner_side * 40), s(outer_y + (outer_y - inner_y) * 0.27)),
             (s(outer_x - inner_side * 40), 0), (s(inner_x + inner_side * 40), 0)],
            fill=0,
        )
        shape = ImageChops.multiply(shape, lid)
    layer.paste(Image.new("RGBA", layer.size, rgba(p["eye"])), (0, 0), shape)

    if openness < 0.3:
        return
    # Highlights, clipped to the eye so they disappear neatly while blinking.
    hl = Image.new("L", layer.size, 0)
    dh = ImageDraw.Draw(hl)
    spots = [(0.20, -0.20, 24), (-0.22, 0.20, 10)]
    if style == "listen":
        spots = [(0.18, -0.18, 30), (-0.22, 0.22, 12)]   # brighter, more attentive
    elif style == "calm":
        spots = [(0.18, -0.12, 20), (-0.22, 0.20, 8)]
    elif style == "empathy":
        spots = [(0.16, 0.02, 22), (-0.20, 0.26, 9)]     # below the lid line
    for ox, oy, rad in spots:
        hx, hy = cx + ox * w, cy + oy * h * openness
        rad *= scale * min(1.0, openness / 0.7)
        dh.ellipse((s(hx - rad), s(hy - rad), s(hx + rad), s(hy + rad)), fill=240)
    hl = ImageChops.multiply(hl, shape)
    layer.paste(Image.new("RGBA", layer.size, rgba(p["highlight"])), (0, 0), hl)


def draw_mouth(d: ImageDraw.ImageDraw, kind, size):
    g, p = GEOMETRY, PALETTE
    cx, cy = W / 2, g["mouth_cy"]
    color = rgba(p["mouth"])
    sw = g["smile_w"]
    if kind == "smile":
        round_line(d, arc_points(cx, cy - 14 * size, sw * size, 30 * size), 17, color)
    elif kind == "small":   # listening: a small, closed, attentive smile
        round_line(d, arc_points(cx, cy - 10, sw * size, 16), 15, color)
    elif kind == "side":    # thinking: a short line pulled to one side
        round_line(d, [(cx - 44, cy - 2), (cx + 52, cy - 14)], 16, color)
    elif kind == "soft":    # empathy: small, gentle, barely curved
        round_line(d, arc_points(cx, cy - 6, sw * 0.42, 5), 15, color)
    elif kind == "kind":    # calm: a small kind smile, never a grin
        round_line(d, arc_points(cx, cy - 10, sw * 0.5, 11), 15, color)
    elif kind == "talk":
        # A soft open mouth: a gently curved top edge over a rounded bottom. Kept
        # narrower than the grin so it reads as speaking, not beaming.
        w = sw * (0.52 + size / 260)
        top = cy - 18
        pts = arc_points(cx, top, w, 7)                      # top edge, left to right
        for i in range(41):                                  # bottom half-ellipse, right to left
            a = math.pi * i / 40
            pts.append((cx + math.cos(a) * w / 2, top + math.sin(a) * size))
        poly = [(s(x), s(y)) for x, y in pts]
        d.polygon(poly, fill=color)
        d.line(poly + poly[:1], fill=color, width=s(10), joint="curve")  # soften the corners
    elif kind == "grin":
        # A "D" shape: flat top, round bottom, like an open smile.
        w = sw * 0.95
        top = cy - 20
        box = (s(cx - w / 2), s(top - size), s(cx + w / 2), s(top + size))
        d.chord(box, start=0, end=180, fill=color)
        d.rounded_rectangle((s(cx - w / 2), s(top - 6), s(cx + w / 2), s(top + 6)), radius=s(6), fill=color)


def background() -> Image.Image:
    """A soft radial gradient: lighter behind the features, deeper toward the edges."""
    p = PALETTE
    small_w, small_h = W // 8, H // 8
    bg = Image.new("RGB", (small_w, small_h))
    px = bg.load()
    cx, cy = small_w / 2, small_h * 0.55
    for y in range(small_h):
        for x in range(small_w):
            dist = math.hypot((x - cx) / (small_w * 0.6), (y - cy) / (small_h * 0.8))
            t = min(1.0, dist) ** 1.6
            px[x, y] = tuple(int(c0 + (c1 - c0) * t) for c0, c1 in zip(p["screen_centre"], p["screen"], strict=True))
    return bg.resize((s(W), s(H)), Image.BICUBIC).filter(ImageFilter.GaussianBlur(s(8))).convert("RGBA")


_BG = None


STYLE = "mascot"  # "mascot" (v4 default) or "classic" (the v3 themes below)


def render_frame(n: int) -> Image.Image:
    if STYLE == "mascot":
        return render_mascot(n)
    return render_classic(n)


def render_classic(n: int) -> Image.Image:
    global _BG
    g, p = GEOMETRY, PALETTE
    if _BG is None:
        _BG = background()
    base = _BG.copy()

    # Features are drawn on their own layer so a soft glow can go underneath (dark themes).
    feat = Image.new("RGBA", base.size, (0, 0, 0, 0))
    style, openness, dx, dy, scale = EYES.get(n, EYES[1])
    for i, cx in enumerate(g["eye_cx"]):
        tilt = 0
        if style == "listen":
            tilt = -10 if i == 0 else 4  # one eye a touch higher reads as a curious head tilt
        inner_side = 1 if cx < W / 2 else -1
        draw_eye(feat, cx + dx, g["eye_cy"] + dy + tilt, style, openness, scale, inner_side)
    kind, size = MOUTH.get(n, MOUTH[1])
    draw_mouth(ImageDraw.Draw(feat), kind, size)

    if p.get("glow"):
        glow = feat.filter(ImageFilter.GaussianBlur(s(12)))
        tint = Image.new("RGBA", base.size, rgba(p["glow"], 0))
        tint.putalpha(glow.getchannel("A").point(lambda a: int(a * 0.45)))
        base = Image.alpha_composite(base, tint)

    # Cheeks stay put (they are part of the face, not the eyes).
    cheeks = Image.new("RGBA", base.size, (0, 0, 0, 0))
    dc = ImageDraw.Draw(cheeks)
    for cx in g["eye_cx"]:
        ox = -g["cheek_dx"] if cx < W / 2 else g["cheek_dx"]
        x, y = cx + ox, g["cheek_cy"]
        dc.ellipse((s(x - 40), s(y - 15), s(x + 40), s(y + 15)), fill=rgba(p["cheek"], p["cheek_alpha"]))
    cheeks = cheeks.filter(ImageFilter.GaussianBlur(s(7)))
    base = Image.alpha_composite(base, cheeks)
    base = Image.alpha_composite(base, feat)
    return base.resize((W, H), Image.LANCZOS)


# ---------------------------------------------------------------------------
# "mascot" style (v4 default): simple glowing aqua features on a deep navy
# screen, with eyebrows so emotions read at a glance from across a room.
# ---------------------------------------------------------------------------
MASCOT = {
    "screen": (20, 24, 60),
    "screen_centre": (40, 48, 110),
    "feature": (122, 228, 242),
    "glow": (70, 200, 235),
    "highlight": (235, 252, 255),
    "blush": (255, 120, 170),
    "eye_cx": (500, 780),
    "eye_cy": 268,
    "eye_w": 110,
    "eye_h": 154,
    "brow_dy": 124,     # brow height above the eye centre
    "mouth_cy": 566,
}
# Per frame: eyes (kind, openness, dx, dy, scale), brows, mouth (kind, size), extra.
# Eye kinds: oval | happy (^ arcs). Brows: None | soft | worried | raised.
# Mouth kinds: smile | big | grin | talk | small | side | frown | kind.
_M_BASE = {
    1: (("oval", 1.0, 0, 0, 1.0), None, ("smile", 1.0), None),
    8: (("happy", 1.0, 0, 0, 1.0), None, ("big", 1.0), None),
    9: (("happy", 1.0, 0, 0, 1.0), None, ("grin", 1.0), None),
    10: (("oval", 1.0, -26, 0, 1.0), None, ("smile", 1.0), None),
    11: (("oval", 1.0, -52, 0, 1.0), None, ("smile", 1.0), None),
    12: (("oval", 1.0, 26, 0, 1.0), None, ("smile", 1.0), None),
    13: (("oval", 1.0, 52, 0, 1.0), None, ("smile", 1.0), None),
    14: (("oval", 0.95, 0, -22, 1.0), None, ("smile", 1.0), None),
    15: (("oval", 0.85, 0, 14, 1.0), None, ("smile", 1.0), None),
    16: (("oval", 1.0, 0, -4, 1.1), "soft", ("small", 1.0), "tilt"),
    20: (("oval", 0.9, 26, -24, 1.0), "raised", ("side", 1.0), "dots"),
    24: (("oval", 0.95, 0, 6, 0.96), "worried", ("frown", 1.0), None),
    28: (("oval", 0.8, 0, 4, 1.0), None, ("kind", 1.0), None),
}
for _n, _o in zip(range(2, 8), (0.7, 0.35, 0.06, 0.35, 0.7, 1.0), strict=True):
    _M_BASE[_n] = (("oval", _o, 0, 0, 1.0), None, ("smile", 1.0), None)
# Talking mouths share frames 2-4 with the blink (the engine takes eyes and mouth from different frames).
_M_TALK = {2: 0.45, 3: 0.75, 4: 1.0}
for _first in (16, 20, 24, 28):
    (_k, _o, _dx, _dy, _sc), _b, _m, _x = _M_BASE[_first]
    for _i, _f in enumerate(BLINK_OPENNESS, start=1):
        _M_BASE[_first + _i] = ((_k, _o * _f, _dx, _dy, _sc), _b, _m, _x)


def _m_eye(d, cx, cy, kind, openness, scale):
    m = MASCOT
    col = rgba(m["feature"])
    w, h = m["eye_w"] * scale, m["eye_h"] * scale
    if kind == "happy":
        round_line(d, arc_points(cx, cy + 14, w * 1.25, 40, upward=True), 22, col)
        return
    eh = max(h * openness, 18)
    d.ellipse((s(cx - w / 2), s(cy - eh / 2), s(cx + w / 2), s(cy + eh / 2)), fill=col)
    if openness > 0.5:
        r = 13 * scale
        hx, hy = cx + w * 0.16, cy - eh * 0.2
        d.ellipse((s(hx - r), s(hy - r), s(hx + r), s(hy + r)), fill=rgba(m["highlight"]))


def _m_brow(d, cx, cy, kind, side):
    """side: -1 for the viewer's left eye, +1 for the right; the inner end points to the middle."""
    if kind is None:
        return
    m = MASCOT
    col = rgba(m["feature"])
    y = cy - m["brow_dy"]
    inner, outer = cx - side * 58, cx + side * 58
    if kind == "soft":       # gently lifted: attentive
        pts = arc_points(cx, y - 6, 108, 12, upward=True)
    elif kind == "worried":  # inner ends up: sympathetic
        p0, p1, p2 = (outer, y + 10), (cx, y - 6), (inner, y - 22)  # smooth quadratic curve
        pts = [((1 - u) ** 2 * p0[0] + 2 * (1 - u) * u * p1[0] + u * u * p2[0],
                (1 - u) ** 2 * p0[1] + 2 * (1 - u) * u * p1[1] + u * u * p2[1])
               for u in (i / 24 for i in range(25))]
    elif kind == "raised":   # one brow up: curious / thinking
        pts = arc_points(cx, y - (22 if side > 0 else 0), 108, 14 if side > 0 else 4, upward=True)
    else:
        return
    round_line(d, pts, 16, col)


def _m_mouth(d, kind, size):
    m = MASCOT
    col = rgba(m["feature"])
    cx, cy = W / 2, m["mouth_cy"]
    if kind == "smile":
        round_line(d, arc_points(cx, cy - 22, 176, 38), 20, col)
    elif kind == "big":
        round_line(d, arc_points(cx, cy - 28, 230, 52), 22, col)
    elif kind == "small":
        round_line(d, arc_points(cx, cy - 12, 96, 16), 18, col)
    elif kind == "kind":
        round_line(d, arc_points(cx, cy - 14, 126, 20), 18, col)
    elif kind == "side":
        round_line(d, [(cx - 24, cy - 2), (cx + 66, cy - 16)], 18, col)
    elif kind == "frown":   # small and soft: sympathy, not distress
        round_line(d, arc_points(cx, cy + 4, 110, 16, upward=True), 18, col)
    elif kind in ("talk", "grin"):
        w = 170 if kind == "talk" else 220
        depth = (26 + 40 * size) if kind == "talk" else 74
        top = cy - 30
        pts = arc_points(cx, top, w, 6)
        for i in range(41):
            a = math.pi * i / 40
            pts.append((cx + math.cos(a) * w / 2, top + math.sin(a) * depth))
        poly = [(s(x), s(y)) for x, y in pts]
        d.polygon(poly, fill=col)
        d.line(poly + poly[:1], fill=col, width=s(10), joint="curve")
        # a hint of tongue makes open mouths friendlier
        tw = w * 0.42
        ty = top + depth * 0.62
        d.chord((s(cx - tw / 2), s(ty), s(cx + tw / 2), s(top + depth + 4)), 180, 360,
                fill=rgba(MASCOT["screen_centre"]))


def _m_dots(d):
    """Three rising "thought" dots beside the head (top right, inside the Eyes band)."""
    col = rgba(MASCOT["feature"])
    for x, y, r in ((930, 200, 10), (968, 150, 15), (1018, 92, 22)):
        d.ellipse((s(x - r), s(y - r), s(x + r), s(y + r)), fill=col)


def render_mascot(n: int) -> Image.Image:
    m = MASCOT
    global _BG
    if _BG is None:
        saved = dict(PALETTE)
        PALETTE.update(screen=m["screen"], screen_centre=m["screen_centre"])
        _BG = background()
        PALETTE.clear()
        PALETTE.update(saved)
    base = _BG.copy()
    eyes, brows, (mkind, msize), extra = _M_BASE.get(n, _M_BASE[1])
    if n in _M_TALK:
        mkind, msize = "talk", _M_TALK[n]
    feat = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(feat)
    kind, openness, dx, dy, scale = eyes
    for i, cx in enumerate(m["eye_cx"]):
        side = -1 if i == 0 else 1
        tilt = (-10 if i == 0 else 4) if extra == "tilt" else 0
        cy = m["eye_cy"] + tilt
        _m_brow(d, cx, cy, brows, side)
        _m_eye(d, cx + dx, cy + dy, kind, openness, scale)
    _m_mouth(d, mkind, msize)
    if extra == "dots":
        _m_dots(d)
    # soft glow, as if the features were lit from inside the screen
    glow = feat.filter(ImageFilter.GaussianBlur(s(14)))
    tint = Image.new("RGBA", base.size, rgba(m["glow"], 0))
    tint.putalpha(glow.getchannel("A").point(lambda a: int(a * 0.55)))
    base = Image.alpha_composite(base, tint)
    blush = Image.new("RGBA", base.size, (0, 0, 0, 0))
    db = ImageDraw.Draw(blush)
    for cx in m["eye_cx"]:
        x = cx + (-90 if cx < W / 2 else 90)
        db.ellipse((s(x - 38), s(380 - 14), s(x + 38), s(380 + 14)), fill=rgba(m["blush"], 80))
    base = Image.alpha_composite(base, blush.filter(ImageFilter.GaussianBlur(s(9))))
    base = Image.alpha_composite(base, feat)
    return base.resize((W, H), Image.LANCZOS)


def listening_icon(size: int = 512) -> Image.Image:
    """The "I'm listening" status badge drawn in the top-right corner while the mic is on.

    A microphone with sound waves on a white disc, with real transparency (the
    old icon was an RGB image with a checkerboard painted into it). The face
    engine loads it from Assets/face/listening_ear.png for every character.
    """
    p = PALETTE
    k = SS * 2
    big = size * k
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = big / 2
    ring = MASCOT["glow"] if STYLE == "mascot" else p["mouth"]
    glyph = MASCOT["screen"] if STYLE == "mascot" else (p["eye"] if sum(p["screen"]) > 300 else (64, 44, 92))
    d.ellipse((big * 0.04, big * 0.04, big * 0.96, big * 0.96), fill=(255, 255, 255, 245),
              outline=rgba(ring), width=int(big * 0.045))
    # microphone capsule
    mw, mh = big * 0.17, big * 0.30
    d.rounded_rectangle((c - mw / 2, c - mh * 0.75, c + mw / 2, c + mh * 0.25), radius=mw / 2, fill=rgba(glyph))
    # holder arc and stand
    lw = int(big * 0.035)
    d.arc((c - mw * 0.95, c - mh * 0.55, c + mw * 0.95, c + mh * 0.42), start=10, end=170, fill=rgba(glyph), width=lw)
    d.line((c, c + mh * 0.42, c, c + mh * 0.62), fill=rgba(glyph), width=lw)
    d.line((c - mw * 0.55, c + mh * 0.62, c + mw * 0.55, c + mh * 0.62), fill=rgba(glyph), width=lw)
    # sound waves on both sides
    for r_scale in (0.62, 0.86):
        r = mh * r_scale
        box = (c - r, c - mh * 0.25 - r, c + r, c - mh * 0.25 + r)
        d.arc(box, start=-35, end=35, fill=rgba(ring), width=lw)
        d.arc(box, start=145, end=215, fill=rgba(ring), width=lw)
    return img.resize((size, size), Image.LANCZOS)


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


def set_style(name: str) -> None:
    global STYLE, _BG
    STYLE = name
    _BG = None


def set_theme(name: str) -> None:
    """Pick a colour theme for the classic style (and switch to that style)."""
    global _BG
    set_style("classic")
    PALETTE.clear()
    PALETTE.update(THEMES[name])
    _BG = None


def render_all() -> dict[int, Image.Image]:
    frames = {n: render_frame(n) for n in range(1, FRAME_COUNT + 1)}
    problems = check_bands(frames)
    if problems:
        raise SystemExit("Not writing frames:\n  " + "\n  ".join(problems))
    return frames


# (eyes frame, mouth frame, label): composed the way the face engine combines bands.
LABELLED = [(1, 1, "neutral"), (16, 16, "listening"), (20, 20, "thinking"), (8, 8, "happy"),
            (24, 24, "empathy"), (28, 28, "calm"), (1, 3, "talking"), (4, 1, "blink")]


def contact_sheet(frames: dict[int, Image.Image], picks) -> Image.Image:
    thumb_w, thumb_h = W // 4, H // 4
    cols = 4
    rows = math.ceil(len(picks) / cols)
    sheet = Image.new("RGB", (thumb_w * cols, thumb_h * rows), (255, 255, 255))
    for i, (e, m) in enumerate(picks):
        img = mood_frame(frames, e, m).convert("RGB").resize((thumb_w, thumb_h))
        sheet.paste(img, ((i % cols) * thumb_w, (i // cols) * thumb_h))
    return sheet


def mood_frame(frames, eyes_n, mouth_n):
    """Compose the eyes of one frame with the mouth of another, as the face engine does."""
    top = math.floor(H * BANDS["Mouth"][0])
    out = frames[eyes_n].copy()
    out.paste(frames[mouth_n].crop((0, top, W, H)), (0, top))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", choices=sorted(THEMES),
                    help="use the classic style in this colour theme instead of the mascot face")
    ap.add_argument("--preview", action="store_true", help="also write data/lima_face_preview.png")
    ap.add_argument("--compare", action="store_true",
                    help="only write data/lima_face_themes.png comparing every theme (frames untouched)")
    args = ap.parse_args()
    (ROOT / "data").mkdir(exist_ok=True)

    if args.compare:
        thumb_w, thumb_h = W // 5, H // 5
        picks = [(1, 1), (16, 16), (8, 8), (24, 24)]
        rows = ["mascot", *THEMES]
        sheet = Image.new("RGB", (thumb_w * len(picks), thumb_h * len(rows)), (255, 255, 255))
        for r, name in enumerate(rows):
            if name == "mascot":
                set_style("mascot")
            else:
                set_theme(name)
            frames = render_all()
            for c, (e, m) in enumerate(picks):
                img = mood_frame(frames, e, m).convert("RGB").resize((thumb_w, thumb_h))
                sheet.paste(img, (c * thumb_w, r * thumb_h))
        out = ROOT / "data" / "lima_face_themes.png"
        sheet.save(out)
        print(f"Style comparison (rows: {', '.join(rows)}; columns: neutral, listening, happy, empathy): {out}")
        return

    if args.theme:
        set_theme(args.theme)
    else:
        set_style("mascot")
    frames = render_all()
    for n, img in frames.items():
        img.save(OUT_DIR / f"lima_face.{n:03d}.png")
    listening_icon().save(OUT_DIR / "listening_ear.png")
    label = f"classic '{args.theme}'" if args.theme else "mascot"
    print(f"Wrote {FRAME_COUNT} {label} frames and the listening badge to {OUT_DIR}")
    if args.preview:
        out = ROOT / "data" / "lima_face_preview.png"
        contact_sheet(frames, [(e, m) for e, m, _ in LABELLED]).save(out)
        print(f"Preview ({', '.join(label for _, _, label in LABELLED)}): {out}")


if __name__ == "__main__":
    main()
