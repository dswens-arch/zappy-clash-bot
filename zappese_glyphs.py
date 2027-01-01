"""
zappese_glyphs.py
-----------------
Builds and draws the Zappese button glyphs.

A glyph is 2 to 4 simple strokes on a fixed 24-unit grid, plus at most one
dot. Nobody draws them by hand: build_glyph_set() makes them with a random
generator, throws out any glyph that looks too close to one it already has
(including mirrored or turned copies), and keeps a few planned look-alike
pairs that differ by a single stroke or dot.

Every glyph is drawn in four "hands", picked per Zappy from its skin:
    0 as drawn, 1 mirrored, 2 turned (a quarter turn), 3 heavy-stroked.

The strokes themselves mean nothing. Which glyph goes with which word is
decided when the words table is seeded and lives only in Supabase, so this
file can stay public. The generator also needs a secret seed, so nobody can
rebuild the real set from this code.
"""

from __future__ import annotations

import io
import math
import random

from PIL import Image, ImageDraw, ImageFont

# ─────────────────────────────────────────────
# Strokes, in grid units. The glyph box runs from -12 to 12 on both axes;
# strokes stay inside -10..10 so the heavy hand and a dot both have room.
# kind "line": points is a polyline. kind "circle": (cx, cy, r).
# kind "arc": (cx, cy, r, start_deg, end_deg).
# ─────────────────────────────────────────────
STROKES: dict[str, dict] = {
    "bar_top":     {"kind": "line", "pts": [(-8, -8), (8, -8)]},
    "bar_mid":     {"kind": "line", "pts": [(-8, 0), (8, 0)]},
    "bar_low":     {"kind": "line", "pts": [(-8, 8), (8, 8)]},
    "stem_left":   {"kind": "line", "pts": [(-8, -8), (-8, 8)]},
    "stem_mid":    {"kind": "line", "pts": [(0, -10), (0, 10)]},
    "stem_right":  {"kind": "line", "pts": [(8, -8), (8, 8)]},
    "diag_down":   {"kind": "line", "pts": [(-8, -8), (8, 8)]},
    "diag_up":     {"kind": "line", "pts": [(-8, 8), (8, -8)]},
    "half_diag":   {"kind": "line", "pts": [(-8, -8), (0, 0)]},
    "roof":        {"kind": "line", "pts": [(-8, -2), (0, -10), (8, -2)]},
    "cup":         {"kind": "line", "pts": [(-8, 2), (0, 10), (8, 2)]},
    "hook":        {"kind": "line", "pts": [(-4, -9), (4, -9), (4, 0), (0, 3)]},
    "ring":        {"kind": "circle", "c": (0, 0, 4)},
    "ring_top":    {"kind": "circle", "c": (0, -6, 3)},
    "half_bar":    {"kind": "line", "pts": [(-8, 0), (0, 0)]},
    "bowl":        {"kind": "arc", "c": (0, 2, 7, 0, 180)},
}
STROKE_NAMES = list(STROKES)
# Strokes new glyphs are built from. The hook is left out: it sat across the
# middle of too many glyphs and made them look bunched (Dan, Jan 2027). It
# stays in STROKES so glyphs already in Supabase still draw.
BUILD_STROKES = [s for s in STROKE_NAMES if s != "hook"]

GRID_HALF = 12           # the glyph box is 24 units wide
DOT_CLEARANCE = 6        # a dot's centre sits at least a quarter of the width from every stroke
DOT_SLOTS = [(x, y) for x in range(-10, 11, 2) for y in range(-10, 11, 2)]

HANDS = ("drawn", "mirrored", "turned", "heavy")

GLYPH_COLOR = (245, 197, 24, 255)        # Zappy yellow, reads on dark and light themes
DECOY_COLOR = (245, 197, 24, 70)


# ─────────────────────────────────────────────
# Geometry
# ─────────────────────────────────────────────

def _arc_points(cx, cy, r, a0, a1, steps=24):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


def _stroke_polylines(name: str) -> list[list[tuple[float, float]]]:
    s = STROKES[name]
    if s["kind"] == "line":
        return [s["pts"]]
    if s["kind"] == "circle":
        cx, cy, r = s["c"]
        return [_arc_points(cx, cy, r, 0, 360, 36)]
    cx, cy, r, a0, a1 = s["c"]
    return [_arc_points(cx, cy, r, a0, a1)]


def _dist_point_segment(p, a, b) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def dot_clear(dot, strokes) -> bool:
    """True if the dot keeps its clear space from every stroke."""
    for name in strokes:
        for line in _stroke_polylines(name):
            for a, b in zip(line, line[1:]):
                if _dist_point_segment(dot, a, b) < DOT_CLEARANCE:
                    return False
    return True


def _transform(pt, hand: int):
    x, y = pt
    if hand == 1:            # mirrored
        return (-x, y)
    if hand == 2:            # turned a quarter clockwise
        return (-y, x)
    return (x, y)


# ─────────────────────────────────────────────
# Drawing
# ─────────────────────────────────────────────

def render_glyph(spec: dict, hand: int = 0, size: int = 128, decoy: bool = False) -> Image.Image:
    """spec = {"strokes": [...names], "dot": [x, y] | None}. Returns an RGBA image."""
    scale = size / (2 * GRID_HALF + 4)
    off = size / 2
    width = max(2, round(size * (0.105 if hand == 3 else 0.07)))
    color = DECOY_COLOR if decoy or spec.get("decoy") else GLYPH_COLOR

    # Draw at 4x and shrink, for smooth edges.
    ss = 4
    img = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def px(pt):
        x, y = _transform(pt, hand)
        return ((off + x * scale) * ss, (off + y * scale) * ss)

    w = width * ss
    for name in spec.get("strokes", []):
        for line in _stroke_polylines(name):
            pts = [px(p) for p in line]
            d.line(pts, fill=color, width=w, joint="curve")
            for p in (pts[0], pts[-1]):        # round caps
                d.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill=color)
    if spec.get("dot"):
        cx, cy = px(tuple(spec["dot"]))
        r = w * 0.85
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
    return img.resize((size, size), Image.LANCZOS)


def glyph_png(spec: dict, hand: int = 0, size: int = 128) -> bytes:
    buf = io.BytesIO()
    render_glyph(spec, hand, size).save(buf, format="PNG")
    return buf.getvalue()


def _bits(spec: dict, hand: int = 0, size: int = 32) -> list[int]:
    img = render_glyph(spec, hand, size).split()[3]
    return [1 if v > 90 else 0 for v in img.getdata()]


def _difference(a: list[int], b: list[int]) -> float:
    """Share of inked pixels that differ (0 = identical)."""
    ink = sum(1 for x, y in zip(a, b) if x or y)
    if not ink:
        return 0.0
    return sum(1 for x, y in zip(a, b) if x != y) / ink


# A glyph has to differ from every other glyph, and from every hand of every
# other glyph, by at least this much, or it's thrown out.
MIN_DIFFERENCE = 0.33


# Pairs where one stroke would sit on top of the other and add nothing.
OVERLAPS = {frozenset(p) for p in [("bar_mid", "half_bar"), ("diag_down", "half_diag")]}


def _redundant(strokes) -> bool:
    s = set(strokes)
    return any(pair <= s for pair in OVERLAPS)


def _segments(name):
    return [(a, b) for line in _stroke_polylines(name) for a, b in zip(line, line[1:])]


def _side_by_side(a: str, b: str, gap: float = 1.2, max_angle: float = 20, step: float = 0.5) -> float:
    """How many grid units of stroke a run right alongside stroke b (close and
    nearly parallel). Crossings and joins don't count; a bar sitting on top of
    another bar, or a bowl hugging a bar, does."""
    total = 0.0
    sb = _segments(b)
    for p0, p1 in _segments(a):
        length = math.dist(p0, p1)
        n = max(1, int(length / step))
        ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
        for i in range(n):
            t = (i + .5) / n
            p = (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)
            d, (q0, q1) = min((_dist_point_segment(p, q0, q1), (q0, q1)) for q0, q1 in sb)
            if d < gap:
                diff = abs(math.degrees(ang - math.atan2(q1[1] - q0[1], q1[0] - q0[0]))) % 180
                if min(diff, 180 - diff) < max_angle:
                    total += length / n
    return total


# No two strokes may run side by side for more than this many grid units.
MAX_SIDE_BY_SIDE = 3.0


# Rings crowd whatever sits around them: never two rings, never a ring inside
# a bowl or a cup, and a glyph with a ring has three strokes at most.
RINGS = {"ring", "ring_top"}
CROWDED_PAIRS = {frozenset(p) for p in [("ring", "ring_top"), ("ring", "bowl"), ("ring", "cup")]}


def bunched(strokes) -> bool:
    """True if the glyph would look bunched together: two strokes running close
    alongside each other, rings crowding other strokes, or too much at once."""
    s = set(strokes)
    if any(pair <= s for pair in CROWDED_PAIRS):
        return True
    if s & RINGS and len(s) > 3:
        return True
    return any(_side_by_side(a, b) > MAX_SIDE_BY_SIDE for a in strokes for b in strokes if a != b)


def _random_spec(rng: random.Random) -> dict:
    while True:
        strokes = sorted(rng.sample(BUILD_STROKES, rng.choice([2, 2, 3, 3, 3, 4])))
        if not _redundant(strokes) and not bunched(strokes):
            break
    dot = None
    if rng.random() < 0.35:
        slots = [s for s in DOT_SLOTS if dot_clear(s, strokes)]
        if slots:
            dot = list(rng.choice(slots))
    return {"strokes": strokes, "dot": dot}


def _lookalike(spec: dict, rng: random.Random) -> dict | None:
    """Same glyph with one stroke or the dot added, removed or swapped."""
    strokes = list(spec["strokes"])
    for _ in range(30):
        move = rng.choice(["add", "drop", "dot"])
        new = {"strokes": list(strokes), "dot": spec.get("dot")}
        if move == "add" and len(strokes) < 4:
            extra = rng.choice([s for s in BUILD_STROKES if s not in strokes])
            new["strokes"] = sorted(strokes + [extra])
        elif move == "drop" and len(strokes) > 2:
            new["strokes"].remove(rng.choice(strokes))
        elif move == "dot":
            if spec.get("dot"):
                new["dot"] = None
            else:
                slots = [s for s in DOT_SLOTS if dot_clear(s, strokes)]
                if not slots:
                    continue
                new["dot"] = list(rng.choice(slots))
        else:
            continue
        if new["dot"] and not dot_clear(new["dot"], new["strokes"]):
            continue
        if _redundant(new["strokes"]) or bunched(new["strokes"]):
            continue
        if new != spec:
            return new
    return None


class GlyphBuilder:
    """Adds glyphs one at a time, keeping every glyph clearly its own."""

    def __init__(self, rng: random.Random, existing: list[dict] | None = None):
        self.rng = rng
        self.specs: list[dict] = []
        self._bits: list[list[list[int]]] = []     # per glyph, its bits in every hand
        for spec in existing or []:
            self._keep(spec)

    def _keep(self, spec: dict):
        self.specs.append(spec)
        self._bits.append([_bits(spec, h) for h in (0, 1, 2)])

    def _fits(self, spec: dict, partner: int | None = None) -> bool:
        if spec.get("dot") and not dot_clear(spec["dot"], spec["strokes"]):
            return False
        mine = [_bits(spec, h) for h in (0, 1, 2)]
        # A glyph mustn't look like a mirrored or turned copy of itself unless
        # it's symmetric enough to be the same shape anyway.
        for i, theirs in enumerate(self._bits):
            if i == partner:
                continue
            for a in mine:
                for b in theirs:
                    if _difference(a, b) < MIN_DIFFERENCE:
                        return False
        return True

    def add(self, tries: int = 4000) -> dict:
        for _ in range(tries):
            spec = _random_spec(self.rng)
            if self._fits(spec):
                self._keep(spec)
                return spec
        raise RuntimeError("couldn't find a new glyph that differs enough")

    def add_lookalike(self, base_index: int, tries: int = 200) -> dict | None:
        base = self.specs[base_index]
        for _ in range(tries):
            spec = _lookalike(base, self.rng)
            if spec and self._fits(spec, partner=base_index):
                self._keep(spec)
                return spec
        return None


def decoy_spec() -> dict:
    """The blank-looking decoy glyph: one faint short mark."""
    return {"strokes": ["half_bar"], "dot": None, "decoy": True}


# ─────────────────────────────────────────────
# Contact sheet, for looking the set over
# ─────────────────────────────────────────────

def contact_sheet(glyphs: list[tuple[int, dict]], hands: tuple[int, ...] = (0,), cols: int = 13,
                  cell: int = 96, title: str = "Zappese glyphs") -> bytes:
    """glyphs = [(glyph_id, spec)]. Dark card, yellow header, ids under each glyph."""
    per = len(hands)
    rows = math.ceil(len(glyphs) / cols)
    head = 56
    W = cols * cell * per + 24
    H = head + rows * (cell + 18) + 16
    img = Image.new("RGB", (W, H), (22, 24, 30))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("Ubuntu-Bold.ttf", 26)
        small = ImageFont.truetype("Ubuntu-Regular.ttf", 13)
    except OSError:
        font = small = ImageFont.load_default()
    d.text((14, 14), title, fill=(245, 197, 24), font=font)
    for n, (gid, spec) in enumerate(glyphs):
        r, c = divmod(n, cols)
        x0 = 12 + c * cell * per
        y0 = head + r * (cell + 18)
        d.rounded_rectangle([x0 + 2, y0 + 2, x0 + cell * per - 2, y0 + cell - 2], radius=10, fill=(34, 37, 46))
        for k, hand in enumerate(hands):
            g = render_glyph(spec, hand, cell - 16)
            img.paste(g, (x0 + k * cell + 8, y0 + 8), g)
        d.text((x0 + 6, y0 + cell), f"#{gid}", fill=(170, 175, 190), font=small)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
