"""
zappese_card.py
---------------
Pillow art for Zappese: the fragment a holder digs up, the same fragment
once a glyph is pressed, and the recovered fragment a Zappy brings back.

Nothing here knows what a word or glyph means. It draws whatever line,
glyphs and report text it's given.
"""

from __future__ import annotations

import io
import os
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import zappese_glyphs as G

S = 2                                   # draw at 2x, shrink at the end
INK = (20, 22, 28)
PANEL = (30, 33, 42)
PANEL_HI = (42, 46, 58)
GOLD = (245, 197, 24)
GOLD_DIM = (120, 98, 30)
TEXT = (236, 238, 242)
MUTED = (140, 148, 165)
PAPER = (242, 233, 208)
PAPER_INK = (52, 44, 34)
GREEN = (46, 160, 90)

_HERE = os.path.dirname(os.path.abspath(__file__))


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    for path in (os.path.join(_HERE, "fonts", name), os.path.join(_HERE, name)):
        if os.path.exists(path):
            return ImageFont.truetype(path, size * S)
    return ImageFont.load_default()


def _display(size):
    return _font("Jersey10-Regular.ttf", size)


def _sans(size, weight="Medium"):
    return _font(f"Poppins-{weight}.ttf", size)


def _rounded_paste(base: Image.Image, pic: Image.Image, xy, radius: int):
    mask = Image.new("L", pic.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, pic.size[0], pic.size[1]], radius=radius, fill=255)
    base.paste(pic, xy, mask)


def _hatch(img: Image.Image, seed: int, color=(255, 255, 255, 9), gap=22):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    w, h = img.size
    for x in range(-h, w, gap * S):
        d.line([(x, 0), (x + h, h)], fill=color, width=S)
    img.alpha_composite(layer)


def _watermark(img: Image.Image, spec: dict, box, alpha=20):
    size = box[2] - box[0]
    g = G.render_glyph(spec, 0, size)
    r, gr, b, a = g.split()
    a = a.point(lambda v: v * alpha // 255)
    img.alpha_composite(Image.merge("RGBA", (r, gr, b, a)), (box[0], box[1]))


def _perforation(d: ImageDraw.ImageDraw, y: int, x0: int, x1: int, color):
    x = x0
    while x < x1:
        d.ellipse([x, y - 3 * S, x + 6 * S, y + 3 * S], fill=color)
        x += 14 * S


def _glyph_slot(img, d, x, y, size, spec, hand, state="open", index=1):
    """A rounded tile holding one glyph, with dots under it for its button."""
    fill = PANEL_HI if state != "dim" else PANEL
    d.rounded_rectangle([x, y, x + size, y + size], radius=14 * S, fill=fill,
                        outline=GOLD if state == "picked" else None, width=3 * S)
    g = G.render_glyph(spec, hand, int(size * .74))
    if state == "dim":
        r, gr, b, a = g.split()
        g = Image.merge("RGBA", (r, gr, b, a.point(lambda v: v * 70 // 255)))
    img.alpha_composite(g, (x + int(size * .13), y + int(size * .13)))


def _load_pic(path_or_img, size) -> Image.Image:
    """A file path, bytes or an image. Anything unreadable gets a plain tile."""
    try:
        if isinstance(path_or_img, Image.Image):
            pic = path_or_img
        elif isinstance(path_or_img, (bytes, bytearray)):
            pic = Image.open(io.BytesIO(path_or_img))
        else:
            pic = Image.open(path_or_img)
        return pic.convert("RGB").resize((size, size), Image.LANCZOS)
    except Exception:
        tile = Image.new("RGB", (size, size), (58, 52, 30))
        d = ImageDraw.Draw(tile)
        f = _display(size // (2 * S))
        w = d.textlength("?", font=f)
        d.text(((size - w) / 2, size * .18), "?", font=f, fill=GOLD)
        return tile


def _mark(d: ImageDraw.ImageDraw, right: int, y: int, test: bool, color=GOLD_DIM):
    text = "THE ARCHIVE · TEST" if test else "THE ARCHIVE"
    f = _display(34)
    d.text((right - d.textlength(text, font=f), y), text, font=f, fill=color)


def fragment_card(*, zappy_name: str, line: str, picture, glyphs: list[tuple[dict, int]],
             pressed: int | None = None, test: bool = False, seed: int = 0) -> bytes:
    """The fragment dug up for one Zappy. glyphs = [(spec, hand)] in button order.
    pressed = index of the pressed glyph, for the card after the press."""
    W, H = 880 * S, 460 * S
    img = Image.new("RGBA", (W, H), INK + (255,))
    _hatch(img, seed)
    d = ImageDraw.Draw(img)

    # Card body
    d.rounded_rectangle([20 * S, 20 * S, W - 20 * S, H - 20 * S], radius=28 * S, fill=PANEL)
    if glyphs:
        _watermark(img, glyphs[0][0], (W - 380 * S, 10 * S, W - 30 * S, 360 * S), alpha=14)

    # Portrait
    px, py, ps = 48 * S, 48 * S, 300 * S
    d.rounded_rectangle([px - 6 * S, py - 6 * S, px + ps + 6 * S, py + ps + 6 * S], radius=26 * S, fill=GOLD)
    _rounded_paste(img, _load_pic(picture, ps), (px, py), 20 * S)

    # The Zappese line
    tx = px + ps + 44 * S
    font = _display(58)
    words = line.upper().split()
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if d.textlength(trial, font=font) > W - tx - 60 * S and cur:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    lines.append(cur)
    ty = 54 * S
    for ln in lines[:2]:
        d.text((tx, ty), ln, font=font, fill=GOLD)
        ty += 58 * S

    # Glyph tiles, in the order of the buttons under the card
    n = max(1, len(glyphs))
    tile = min(96 * S, (W - tx - 60 * S - (n - 1) * 14 * S) // n)
    gy = ty + 26 * S
    for i, (spec, hand) in enumerate(glyphs):
        state = "open" if pressed is None else ("picked" if i == pressed else "dim")
        _glyph_slot(img, d, tx + i * (tile + 14 * S), gy, tile, spec, hand, state, i + 1)

    # Stub
    sy = H - 92 * S
    _perforation(d, sy, 40 * S, W - 40 * S, INK)
    d.text((px, sy + 20 * S), zappy_name, font=_sans(24, "Bold"), fill=TEXT)
    _mark(d, W - 48 * S, sy + 12 * S, test)

    if pressed is not None and glyphs:
        _stamp(img, glyphs[pressed], (px + ps - 90 * S, py + ps - 110 * S), seed)

    out = img.convert("RGB").resize((W // S, H // S), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def _stamp(img: Image.Image, glyph: tuple[dict, int], xy, seed: int):
    """A tilted ink stamp with the pressed glyph, over the portrait."""
    size = 170 * S
    st = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(st)
    red = (214, 60, 52, 235)
    d.ellipse([6 * S, 6 * S, size - 6 * S, size - 6 * S], outline=red, width=7 * S)
    d.ellipse([20 * S, 20 * S, size - 20 * S, size - 20 * S], outline=red, width=3 * S)
    g = G.render_glyph(glyph[0], glyph[1], int(size * .52))
    r, gr, b, a = g.split()
    red_g = Image.merge("RGBA", (Image.new("L", g.size, red[0]), Image.new("L", g.size, red[1]),
                                 Image.new("L", g.size, red[2]), a))
    st.alpha_composite(red_g, (int(size * .24), int(size * .24)))
    rng = random.Random(seed)
    # A little wear, so it reads as ink
    holes = Image.new("L", st.size, 255)
    hd = ImageDraw.Draw(holes)
    for _ in range(140):
        x, y = rng.randrange(size), rng.randrange(size)
        rr = rng.randrange(1, 4) * S
        hd.ellipse([x, y, x + rr, y + rr], fill=rng.randrange(0, 120))
    st.putalpha(Image.composite(st.split()[3], Image.new("L", st.size, 0), holes))
    st = st.rotate(rng.choice([-14, -9, 11, 16]), resample=Image.BICUBIC, expand=True)
    img.alpha_composite(st, xy)


def recovered_card(*, zappy_name: str, report: list, payout: str, picture, extras: list[str] = (),
                test: bool = False, seed: int = 0, paid: bool = True) -> bytes:
    """The slip a Zappy brings back: Zappese on paper, payout readable.
    report = tokens in order: a word (str) or a glyph as (spec, hand)."""
    W = 880 * S
    font = _display(46)
    gsize = 46 * S
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    space = probe.textlength(" ", font=font)

    def width(tok):
        return gsize if isinstance(tok, tuple) else probe.textlength(tok.upper(), font=font)

    toks = []
    for t in report:
        toks.extend(t.split() if isinstance(t, str) else [t])
    lines, cur, cw = [], [], 0.0
    maxw = W - 160 * S
    for t in toks:
        tw = width(t)
        if cur and cw + space + tw > maxw:
            lines.append(cur)
            cur, cw = [t], tw
        else:
            cw += (space if cur else 0) + tw
            cur.append(t)
    if cur:
        lines.append(cur)
    extras = list(extras)
    H = (300 + 52 * len(lines) + 40 * len(extras)) * S
    img = Image.new("RGBA", (W, H), INK + (255,))
    _hatch(img, seed)

    # Paper slip with a torn bottom edge
    paper = Image.new("RGBA", (W - 80 * S, H - 60 * S), PAPER + (255,))
    pd = ImageDraw.Draw(paper)
    pw, ph = paper.size
    rng = random.Random(seed)
    teeth = [(x, ph - rng.randrange(4, 14) * S) for x in range(0, pw + 18 * S, 18 * S)]
    mask = Image.new("L", paper.size, 0)
    ImageDraw.Draw(mask).polygon([(0, 0), (pw, 0)] + list(reversed(teeth)) + [(0, ph)], fill=255)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 120), (44 * S, 40 * S), mask)
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10 * S)))

    # Header: small portrait, name, number
    ps = 84 * S
    _rounded_paste(paper, _load_pic(picture, ps), (30 * S, 28 * S), 14 * S)
    pd.text((30 * S + ps + 22 * S, 36 * S), zappy_name, font=_sans(24, "Bold"), fill=PAPER_INK)
    pd.text((30 * S + ps + 22 * S, 72 * S), "RECOVERED FRAGMENT · TEST" if test else "RECOVERED FRAGMENT",
            font=_display(30), fill=(150, 130, 95))
    y = 30 * S + ps + 26 * S
    x = 30 * S
    while x < pw - 30 * S:
        pd.line([(x, y), (x + 10 * S, y)], fill=(170, 155, 125), width=2 * S)
        x += 18 * S
    y += 24 * S
    for ln in lines:
        x = 36 * S
        for t in ln:
            if isinstance(t, tuple):
                g = G.render_glyph(t[0], t[1], gsize)
                a = g.split()[3]
                ink = Image.new("RGBA", g.size, PAPER_INK + (255,))
                paper.paste(ink, (int(x), int(y + 6 * S)), a)
            else:
                pd.text((x, y), t.upper(), font=font, fill=PAPER_INK)
            x += width(t) + space
        y += 52 * S
    y += 10 * S
    pd.text((36 * S, y), payout, font=_sans(30, "Bold"), fill=GREEN if paid else (150, 130, 100))
    y += 10 * S
    for ex in extras:
        y += 40 * S
        pd.text((36 * S, y), ex, font=_sans(18, "Medium"), fill=PAPER_INK)

    img.paste(paper, (40 * S, 30 * S), mask)
    out = img.convert("RGB").resize((W // S, H // S), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()
