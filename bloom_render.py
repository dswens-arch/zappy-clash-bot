"""
bloom_render.py — draws The Bloom with Pillow. Everything except the background
is generated from the flower's saved data, so the same data always draws the
same picture.

To add a theme: drop images/bloom/<theme>.png in with the beds in the same
places, and add it to THEMES (and to ROTATION in bloom_engine). Header words live in
TITLE / SUBTITLE.
"""

import io
import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

import bloom_art
import bloom_engine as engine

ROOT = os.path.dirname(os.path.abspath(__file__))
LAYOUT_W = 2212                            # plot coordinates are in this width
OUTPUT_W = 1280
CROWDED = 13          # above this many flowers, draw them smaller
MAX_DROPS = 5         # only flag the longest-waiting, so it reads at a glance


# One entry per scene. Positions are in layout units (see LAYOUT_W).
#   lantern / lamp_box: glow centre, and the box that stays lit at dusk
#   visitor: top-left of the rare visitor    tag_y: number plates on each bed's rim
#   grass: tuft colour    fox: the visitor's colours
THEMES = {
    "winter": {"name": "Winter garden", "file": "winter", "lantern": (1298, 750),
               "lamp_box": (1262, 722, 1336, 788), "visitor": (950, 668), "tag_y": (1128, 1500),
               "grass": (110, 214, 130),
               "fox": {"W": (246, 250, 255), "P": (255, 170, 196), "K": (36, 30, 52)}},
    "desert": {"name": "Desert garden", "file": "desert", "lantern": (1298, 750),
               "lamp_box": (1262, 722, 1336, 788), "visitor": (972, 706), "tag_y": (1124, 1488),
               "grass": (96, 168, 72),
               "fox": {"W": (238, 168, 96), "P": (255, 206, 196), "K": (52, 34, 40)}},
}


def theme_of(g: dict) -> dict:
    """The scene for this garden. Gardens saved before scenes existed are winter."""
    return THEMES.get(g.get("theme"), THEMES["winter"])

TITLE = "GROW IT TOGETHER"
SUBTITLE = "Water a friend’s flower. The whole garden gets better."

# (x, y, pixel scale) in fill order. Two long beds, ten plots each: the back bed
# is one row, the front bed is staggered. Order spreads early flowers out.
_BACK = [(340 + i * 166, 1062 if i % 2 else 1048, 3) for i in range(10)]
_FRONT = [(305 + i * 178, 1452 if i % 2 else 1410, 3) for i in range(10)]
PLOT_SPOTS = [spot for i in (4, 5, 2, 7, 0, 9, 3, 6, 1, 8)
              for spot in ((_FRONT[i], _BACK[i]) if i % 2 == 0 else (_BACK[i], _FRONT[i]))]

PAL = {"zolt": (255, 212, 56), "scorch": (255, 116, 68), "jinx": (52, 208, 150),
       "moss": (136, 196, 72), "glitch": (244, 80, 200), "null": (132, 104, 240)}
INK = (26, 24, 64)


def font(size: int):
    """Pixel font (Jersey 10, open licence). It runs narrow, so size it up."""
    return ImageFont.truetype(os.path.join(ROOT, "fonts", "Jersey10-Regular.ttf"), round(size * 1.25))


def pen(img):
    """A drawing context with hard-edged (unsmoothed) text."""
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    return d


def shade(c, f):
    return tuple(max(0, min(255, int(v * f))) for v in c)


def outline(layer, col):
    alpha = layer.getchannel("A")
    out = Image.new("RGBA", layer.size, col + (255,))
    out.putalpha(alpha.filter(ImageFilter.MaxFilter(3)))
    out.alpha_composite(layer)
    return out


def flower_sprite(seed: int, water: int, types: list[str], levels: dict | None = None):
    """Returns (image, stem_base_x, stem_base_y) at 1x pixel size.
    Spark effects grow with each watering and with duplicate boosts."""
    r = random.Random(seed)
    levels = levels or {}
    watered = min(water, 7)

    def lv(kind):
        return levels.get(kind, 1)
    size, ox, oy = 170, 85, 160
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if water == 0 and not types:                         # seed mound
        d = ImageDraw.Draw(img)
        d.pieslice([ox - 14, oy - 8, ox + 14, oy + 8], 180, 360, fill=(160, 108, 80), outline=(70, 44, 40))
        d.ellipse([ox - 4, oy - 13, ox + 4, oy - 6], fill=(236, 204, 140), outline=(90, 62, 40))
        return img, ox, oy
    if types:
        water = max(water, 2)                            # tending always shows
    h = 14 + min(water, 7) * 10
    phase, amp = r.random() * 6, r.uniform(2, 4)
    path = [(ox + math.sin(phase + i / h * 3.5) * amp * (i / h), oy - i) for i in range(h + 1)]
    green = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(green)
    d.line(path, fill=(64, 142, 98), width=3)
    for w in range(max(min(water, 7), 2)):
        x, y = path[int((w + 1) / (max(min(water, 7), 2) + 1) * h)]
        s = -1 if w % 2 else 1
        length = r.randint(9, 14) + (4 if "moss" in types else 0)
        d.polygon([(x, y), (x + s * length * .5, y - length * .55),
                   (x + s * length, y - length * .45), (x + s * length * .55, y + 1)], fill=(92, 176, 112))
        d.line([(x, y), (x + s * length * .8, y - length * .4)], fill=(64, 142, 98))
    img.alpha_composite(outline(green, (34, 78, 66)))
    tx, ty = int(path[-1][0]), int(path[-1][1])

    if water < 2:                                        # sprout
        bud = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(bud)
        d.ellipse([tx - 9, ty - 8, tx, ty], fill=(150, 224, 140))
        d.ellipse([tx, ty - 11, tx + 9, ty - 2], fill=(184, 240, 160))
        img.alpha_composite(outline(bud, (40, 96, 70)))
        return img, ox, oy

    radius = 13 + len(types) * 3.8
    cols = [PAL[t] for t in types][::-1] or [(244, 244, 255)]
    rings = cols if len(cols) > 1 else [cols[0], shade(cols[0], 1.18) if types else (255, 226, 240)]
    petals, rot = r.randint(5, 8), r.random() * 6.28
    for i, c in enumerate(rings):
        ring_r = radius * (1 - i / len(rings) * .78)
        for k in range(petals):
            a = rot + i * math.pi / petals + k * 6.283 / petals + r.uniform(-.12, .12)
            length = ring_r * r.uniform(.84, 1.08)
            width = max(3, length * r.uniform(.26, .34))
            ca, sa = math.cos(a), math.sin(a)
            pts = []
            for t in range(24):
                u = t / 24 * 6.283
                px, py = length * .52 + math.cos(u) * length * .5, math.sin(u) * width
                pts.append((tx + px * ca - py * sa, ty + px * sa + py * ca))
            petal = Image.new("RGBA", img.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(petal)
            d.polygon(pts, fill=c)
            d.line([(tx + ca * length * .3, ty + sa * length * .3),
                    (tx + ca * length * .8, ty + sa * length * .8)],
                   fill=shade(c, 1.22) if max(c) < 235 else shade(c, .88))
            if "glitch" in types and (k - i) % petals < lv("glitch"):
                petal = ImageChops.offset(petal, 3 if k % 2 else -3, 0)
            img.alpha_composite(outline(petal, shade(c, .52)))

    d = ImageDraw.Draw(img)
    core = max(3, int(radius * .16))
    d.ellipse([tx - core, ty - core, tx + core, ty + core], fill=(255, 232, 140), outline=(150, 100, 40))

    def twinkle(x, y, c):
        x, y = int(x), int(y)
        d.line([x - 2, y, x + 2, y], fill=c)
        d.line([x, y - 2, x, y + 2], fill=c)
        d.point((x, y), fill=(255, 255, 255))

    e = random.Random(seed + 77)       # its own stream, so effects never reshape petals

    def around():
        a, q = e.random() * 6.283, radius + e.uniform(4, 13)
        return tx + math.cos(a) * q, ty + math.sin(a) * q

    def speck(x, y, c):
        d.rectangle([int(x), int(y), int(x) + 1, int(y) + 1], fill=c)

    if "moss" in types:                                  # vines that lengthen
        for v in range(lv("moss")):
            side, length = (-1 if v % 2 else 1), 8 + watered * 4 + v * 3
            vine = [(tx + side * (6 + v * 4 + math.sin(i / 5) * 5), ty + radius * .5 + i)
                    for i in range(length + 1)]
            vine = [p for p in vine if p[1] < oy]
            if len(vine) > 1:
                d.line(vine, fill=(136, 196, 72), width=2)
                for x, y in vine[3::7]:
                    d.ellipse([x + side - 2, y - 2, x + side + 3, y + 2], fill=(176, 224, 96), outline=(64, 110, 50))
    if "zolt" in types:
        for _ in range(2 + watered // 2 + (lv("zolt") - 1) * 3):
            twinkle(*around(), (255, 196, 20))
        for _ in range(lv("zolt") - 1):                  # little bolts
            x, y = around()
            d.line([(x, y - 7), (x - 3, y - 1), (x + 2, y - 1), (x - 2, y + 6)], fill=(255, 226, 80), width=2)
    if "scorch" in types:
        for i in range(4 + watered + (lv("scorch") - 1) * 7):
            speck(tx + e.uniform(-radius, radius), ty - radius - e.uniform(0, 10 + lv("scorch") * 5),
                  (255, 128, 48) if i % 3 else (255, 196, 60))
    if "null" in types:
        for _ in range(3 + watered // 2 + (lv("null") - 1) * 5):
            twinkle(*around(), (150, 128, 255))
    if "glitch" in types:
        for i in range(watered + (lv("glitch") - 1) * 5):
            speck(*around(), (244, 80, 200) if i % 2 else (90, 240, 240))
    if "jinx" in types:                                  # one firefly per level
        for i in range(lv("jinx")):
            x = int(tx + (-1 if i == 1 else 1) * (radius + 8))
            y = int(ty + (-8, 4, 14)[i])
            d.ellipse([x - 6, y - 4, x + 6, y + 8], fill=(255, 238, 120, 90))
            d.ellipse([x - 6, y - 5, x - 1, y - 1], fill=(220, 232, 255), outline=(90, 90, 130))
            d.ellipse([x + 1, y - 5, x + 6, y - 1], fill=(220, 232, 255), outline=(90, 90, 130))
            d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=(70, 50, 60))
            d.ellipse([x - 3, y + 1, x + 3, y + 6], fill=(255, 230, 70), outline=(190, 130, 20))
    return img, ox, oy


def _surprise(f: dict):
    """The bud or opened bloom for a flower, or None for seed, sprout and petals."""
    types = engine.types_on(f)
    if engine.is_bud(f):
        return bloom_art.draw("bud", PAL[types[0]] if types else (196, 214, 255))
    if f.get("form") not in engine.FORMS:
        return None
    img = bloom_art.draw(f["form"])
    d, r = ImageDraw.Draw(img), random.Random(f["seed"])
    for t in types:                      # Sparks keep reacting: more with water and boosts
        for _ in range(engine.level(f, t) + f["water"] // 3):
            x, y = r.randint(8, 101), r.randint(8, 77)
            d.line([x - 2, y, x + 2, y], fill=PAL[t])
            d.line([x, y - 2, x, y + 2], fill=PAL[t])
    return img


def sprite(g_flower: dict, u: int):
    """(image, stem_base_x, stem_base_y) scaled for pixel size u."""
    special = _surprise(g_flower)
    if special is not None:
        k = 2 if u > 1 else 1            # these are drawn larger than petal flowers
        bx, by = bloom_art.BASE
        return special.resize((special.width * k, special.height * k), Image.NEAREST), bx * k, by * k
    types = engine.types_on(g_flower)
    img, ox, oy = flower_sprite(g_flower["seed"], g_flower["water"], types,
                                {t: engine.level(g_flower, t) for t in types})
    return img.resize((img.width * u, img.height * u), Image.NEAREST), ox * u, oy * u


def light_for(g: dict) -> str:
    """Bright Monday to Thursday, golden Friday and Saturday, evening for the bloom."""
    day = engine.day_index(g)
    if g["closed"] or day >= 6:
        return "dusk"
    return "golden" if day >= 4 else "day"


# light: (colour the scene is multiplied by, how strongly the lantern glows)
LIGHTS = {"day": (None, 0), "golden": ((255, 218, 184), 0.55), "dusk": ((84, 100, 168), 1)}


@lru_cache(maxsize=12)
def _background(theme: str, light: str):
    """The background in that light, with the lantern glow after daytime. Cached."""
    t = THEMES[theme]
    im = Image.open(os.path.join(ROOT, "images", "bloom", f"{t['file']}.png")).convert("RGB")
    tint, strength = LIGHTS[light]
    if tint is None:
        return im.convert("RGBA")
    sx = im.width / LAYOUT_W
    scene = ImageChops.multiply(im, Image.new("RGB", im.size, tint))
    if light == "golden":                # a peach sky, fading out above the beds
        fade = Image.linear_gradient("L").resize((im.width, int(im.height * 0.6)))
        sky = Image.new("L", im.size, 0)
        sky.paste(fade.point(lambda v: (255 - v) * 55 // 100), (0, 0))
        scene = Image.composite(Image.new("RGB", im.size, (255, 166, 128)), scene, sky)
    glow = Image.new("L", im.size, 0)
    d = ImageDraw.Draw(glow)
    cx, cy = int(t["lantern"][0] * sx), int(t["lantern"][1] * sx)
    for radius, v in [(330, 30), (230, 60), (150, 100), (80, 160)]:
        d.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=int(v * strength))
    glow = glow.filter(ImageFilter.GaussianBlur(60))
    warm = ImageChops.screen(scene, Image.new("RGB", im.size, (190, 120, 40)))
    scene = Image.composite(warm, scene, glow)
    box = tuple(int(v * sx) for v in t["lamp_box"])
    scene.paste(im.crop(box), box[:2])
    return scene.convert("RGBA")


def _pixels(d, rows, x, y, s, colors):
    for j, row in enumerate(rows):
        for i, ch in enumerate(row):
            if ch in colors:
                d.rectangle([x + i * s, y + j * s, x + (i + 1) * s - 1, y + (j + 1) * s - 1], fill=colors[ch])


def _grass(d, sx, week, colour):
    r = random.Random(900 + week)
    for x0, x1, y0, y1 in [(0, 2212, 975, 1005), (0, 130, 1150, 1600), (2090, 2212, 1150, 1600),
                           (150, 2060, 1215, 1250), (150, 2060, 1605, 1650)]:
        for _ in range(max(6, (x1 - x0) // 45)):
            x, y = int(r.randint(x0, x1) * sx), int(r.randint(y0, y1) * sx)
            _pixels(d, ["G...G", "G.G.G", ".GGG."], x, y, 7, {"G": colour})


def _butterflies(d, sx, week):
    r = random.Random(500 + week)
    for x, y in [(330, 880), (700, 960), (1010, 840), (1500, 930), (1960, 900), (1180, 1180)]:
        c = r.choice([(255, 150, 210), (255, 214, 90), (130, 220, 255), (200, 160, 255)])
        _pixels(d, ["XX...XX", "XXX.XXX", ".XXKXX.", "XXXKXXX", "XX.K.XX"],
                int(x * sx), int(y * sx), 8, {"X": c, "K": (40, 30, 50)})


def _fox(d, sx, t):
    rows = [".W.....W......", ".WW...WW......", ".WPWWWPW......", ".WWWWWWW......",
            ".WKWWWKW......", ".WWWKWWW...WW.", "..WWWWW...WWWW", "..WWWWWW..WWWW",
            ".WWWWWWWW.WWW.", ".WWWWWWWWWWW..", ".WW.WW.WWW...."]
    _pixels(d, rows, int(t["visitor"][0] * sx), int(t["visitor"][1] * sx), 11, t["fox"])


def _header(d, width, g):
    p = engine.progress(g)

    def text(y, s, size, fill):
        f = font(size)
        while d.textlength(s, font=f) > width - 120:
            size -= 4
            f = font(size)
        d.text((width // 2, y), s, font=f, fill=fill, anchor="mm", stroke_width=6, stroke_fill=INK)

    text(150, TITLE, 150, (255, 255, 255))
    text(290, SUBTITLE, 64, (255, 232, 150))
    x0, x1, y0 = 300, width - 300, 420
    d.rounded_rectangle([x0, y0, x1, y0 + 60], 30, fill=INK, outline=(255, 255, 255), width=5)
    if p["possible"] and p["done"]:
        end = x0 + (x1 - x0) * min(1, p["done"] / p["possible"])
        d.rounded_rectangle([x0 + 8, y0 + 8, max(end, x0 + 56), y0 + 52], 22, fill=(84, 200, 255))
    for m in p["marks"]:
        x = x0 + (x1 - x0) * m["share"]
        on = m["unlocked"]
        d.ellipse([x - 34, y0 - 4, x + 34, y0 + 64], fill=(255, 214, 64) if on else (70, 70, 120),
                  outline=(255, 255, 255), width=5)
        d.text((x, y0 + 112), m["label"], font=font(48), fill=(255, 214, 64) if on else (255, 255, 255),
               anchor="mm", stroke_width=4, stroke_fill=INK)
    line = f"Week {g['week']} bloomed" if g["closed"] else engine.goal_line(g)
    text(y0 + 220, line, 70, (150, 224, 255))


def _jpeg(img) -> io.BytesIO:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=90)
    buf.seek(0)
    return buf


def render_garden(g: dict) -> io.BytesIO:
    theme = theme_of(g)
    bg = _background(g.get("theme") if g.get("theme") in THEMES else "winter", light_for(g)).copy()
    sx = bg.width / LAYOUT_W
    d = pen(bg)
    unlocked = {m["key"] for m in engine.progress(g)["marks"] if m["unlocked"]}
    if "grass" in unlocked:
        _grass(d, sx, g["week"], theme["grass"])
    if "visitor" in unlocked:
        _fox(d, sx, theme)

    placed = [(f, PLOT_SPOTS[f["no"] - 1]) for f in g["flowers"]]
    if len(placed) > CROWDED:                             # back row shrinks so 20 still reads
        placed = [(f, (x, y, u - 1 if y < 1200 else u)) for f, (x, y, u) in placed]
    placed.sort(key=lambda p: p[1][1])                    # back rows first
    for f, (x, y, u) in placed:
        img, ox, oy = sprite(f, u)
        bg.alpha_composite(img, (int(x * sx) - ox, int(y * sx) - oy))
    if "butterflies" in unlocked:
        _butterflies(d, sx, g["week"])

    waiting = sorted(engine.thirsty(g), key=lambda f: (max(map(int, f["waterers"]), default=-1), f["no"]))
    dry = {f["no"] for f in waiting[:MAX_DROPS]} if not g["closed"] else set()
    for f, (x, y, u) in placed:
        X, Y = int(x * sx), int(y * sx)
        if f["no"] in dry:                      # beside the stem, clear of other rows
            cx, cy = X + 62, Y - 74
            d.ellipse([cx - 40, cy - 40, cx + 40, cy + 40], fill=(255, 255, 255), outline=INK, width=6)
            _pixels(d, ["....X....", "...XXX...", "...XXX...", "..XXXXX..", ".XXXXXXX.", ".XWXXXXX.",
                        "XXWXXXXXX", "XXXWXXXXX", ".XXXXXXX.", "..XXXXX.."],
                    cx - 27, cy - 30, 6, {"X": (84, 200, 255), "W": (255, 255, 255)})
    for f, (x, y, u) in placed:                # numbers last, so no drop hides one
        X, top = int(x * sx), int(theme["tag_y"][y > 1200] * sx)
        d.rounded_rectangle([X - 55, top, X + 55, top + 82], 18, fill=(255, 255, 255), outline=INK, width=7)
        d.text((X, top + 41), str(f["no"]), font=font(74), fill=INK, anchor="mm")

    _header(d, bg.width, g)
    height = int(bg.height * OUTPUT_W / bg.width)
    return _jpeg(bg.resize((OUTPUT_W, height), Image.LANCZOS))


def clean(name: str) -> str:
    """Drop characters the picture font can't draw (emoji and the like)."""
    kept = "".join(c for c in name if c.isprintable() and (ord(c) < 0x250 or c in "’‘“”–—…"))
    return " ".join(kept.split()) or "A friend"


def render_card(g: dict, no: int) -> io.BytesIO:
    """Close-up of one flower: what it has and what it still needs."""
    f = engine.flower(g, no)
    card = Image.new("RGB", (800, 920), (22, 20, 46))
    d = pen(card)
    d.text((48, 60), f"#{no} · {clean(f['name'])}", font=font(46), fill=(255, 214, 64), anchor="lm")
    left = 6 - len(f["tends"])
    if engine.is_bud(f):
        hint = " · one more Spark type opens it" if f["tends"] else " · waiting for Sparks"
    else:
        hint = f" · {left} types from Giant" if f["tends"] and left else ""
    sub = engine.bloom_name(f) + hint
    d.text((48, 118), sub, font=font(28), fill=(255, 255, 255), anchor="lm")
    img, _, _ = sprite(f, 1)
    crop = img.crop(img.getbbox())
    k = max(1, min(460 // crop.width, 420 // crop.height))
    crop = crop.resize((crop.width * k, crop.height * k), Image.NEAREST)
    card.paste(crop, ((800 - crop.width) // 2, 160 + (440 - crop.height) // 2), crop)
    times = "time" if f["water"] == 1 else "times"
    d.text((48, 640), f"Watered {f['water']} {times}", font=font(30), fill=(150, 210, 255), anchor="lm")
    for i, t in enumerate(engine.SPARK_TYPES):
        x, y = 74 + (i % 2) * 370, 720 + (i // 2) * 72
        on = t in f["tends"]
        d.ellipse([x - 24, y - 24, x + 24, y + 24], fill=PAL[t] if on else (34, 32, 62),
                  outline=(255, 255, 255) if on else (112, 112, 150), width=2)
        d.text((x, y), t[0].upper(), font=font(24), fill=(28, 20, 44) if on else (140, 140, 176), anchor="mm")
        more = f" ×{engine.level(f, t)}" if engine.level(f, t) > 1 else ""
        d.text((x + 44, y), t.title() + (more if on else " · needed"), font=font(28),
               fill=(255, 255, 255) if on else (160, 160, 196), anchor="lm")
    return _jpeg(card)


def render_keepsake(g: dict, no: int) -> io.BytesIO:
    """One person's flower over the garden, with everyone who grew it."""
    f = engine.flower(g, no)
    people = engine.helpers(f)
    shown = people[:12]
    height = 820 + max(1, math.ceil(len(shown) / 2)) * 86 + (40 if len(people) > 12 else 0)
    card = Image.new("RGB", (800, height), (22, 20, 46))
    scene = _background(g.get("theme") if g.get("theme") in THEMES else "winter", "dusk").crop((640, 600, 1920, 1655)).resize((752, 620), Image.LANCZOS)
    card.paste(scene.convert("RGB"), (24, 24))
    img, _, _ = sprite(f, 1)
    crop = img.crop(img.getbbox())
    k = max(1, min(8, 520 // crop.width, 440 // crop.height))   # a seed stays seed-sized
    crop = crop.resize((crop.width * k, crop.height * k), Image.NEAREST)
    card.paste(crop, ((800 - crop.width) // 2, 600 - crop.height), crop)
    d = pen(card)

    def text(x, y, s, size, fill, room=740):
        face = font(size)
        while size > 14 and d.textlength(s, font=face) > room:
            size -= 2
            face = font(size)
        d.text((x, y), s, font=face, fill=fill, anchor="mm", stroke_width=4, stroke_fill=INK)

    text(400, 70, f"WEEK {g['week']} · {theme_of(g)["name"].upper()}", 30, (255, 255, 255))
    text(400, 694, f"{clean(f['name'])}'s flower", 46, (255, 214, 64))
    text(400, 744, engine.bloom_name(f), 30, (255, 255, 255))
    text(400, 800, "Grown by" if people else "Resting until spring", 26, (150, 210, 255))
    for i, (user, water, kinds) in enumerate(shown):
        x = 400 if len(shown) == 1 else (590 if i % 2 else 210)
        y = 848 + (i // 2) * 86
        text(x, y, clean(engine.name_of(g, user)), 32, (255, 255, 255), room=360)
        bits = []
        if water:
            bits.append(f"{water} water{'s' if water > 1 else ''}")
        if kinds:
            bits.append(", ".join(t.title() for t in kinds))
        text(x, y + 34, " · ".join(bits), 20, (180, 180, 214), room=360)
    if len(people) > 12:
        text(400, height - 26, f"and {len(people) - 12} more", 20, (255, 255, 255))
    return _jpeg(card)
