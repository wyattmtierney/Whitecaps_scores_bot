"""Match artwork: one Southsiders system, standard + MLS Cup treatments.

Procedural Pillow rendering (no baked plates), so every post type can be
restyled by theme. Theme selection lives in design.py: MLS Cup Final
matches are detected from competition metadata and automatically get the
gold treatment; everything else gets the standard navy/sky treatment.

Post types: matchday (1280x720 thread banner), score_card (1080x1350 —
goal / kickoff / half time / extra time / penalties), full_time
(1080x1350, "Champions" when the Whitecaps win the cup), starting_xi.
Callers supply resolved data, never API credentials. Whitecaps are always
presented first, home or away, matching the supporter point of view.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import random
import re
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from whitecaps_bot.apifootball import MatchState, TeamLineup
from whitecaps_bot.club_colours import team_colours
from whitecaps_bot.design import (
    CREAM, GOLD, GOLD_DEEP, GOLD_LIGHT, MOSAIC, NAVY, NAVY_DEEP, RULE, SKY,
    STANDARD, Theme, competition_label, theme_for,
)
from whitecaps_bot.lineup import Palette, WHITECAPS, arrange, display_names

ASSETS = Path(__file__).parent / "assets"
SANS, DISPLAY, MONO = "WorkSans.ttf", "UnifrakturMaguntia.ttf", "IBMPlexMono-Medium.ttf"
PT = ZoneInfo("America/Vancouver")
logger = logging.getLogger(__name__)


def _rgb(value):
    if isinstance(value, tuple):
        return value
    value = value.lstrip("#")
    return tuple(bytes.fromhex(value)) if re.fullmatch(r"[0-9a-fA-F]{6}", value) else (128, 128, 128)


def _mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(_rgb(a), _rgb(b)))


@lru_cache(maxsize=128)
def _font(face, size):
    font = ImageFont.truetype(str(ASSETS / "fonts" / face), size)
    if face == SANS:
        font.set_variation_by_name("Bold")
    return font


@lru_cache(maxsize=64)
def _heavy(size):
    font = ImageFont.truetype(str(ASSETS / "fonts" / SANS), size)
    font.set_variation_by_name("Black")
    return font


def _fit(draw, value, size, width, face=SANS):
    while size > 16 and draw.textlength(value, font=_font(face, size)) > width:
        size -= 2
    while value and draw.textlength(value, font=_font(face, size)) > width:
        value = value[:-2].rstrip("…") + "…" if len(value) > 2 else ""
    return value, size


def _text(draw, xy, value, size, width, face=SANS, color=CREAM, anchor="lm"):
    value, size = _fit(draw, value, size, width, face)
    if value:
        draw.text(xy, value, font=_font(face, size), fill=color, anchor=anchor)


def _tracked(draw, xy, value, size, tracking, color, anchor="lm", face=MONO, width=None):
    """Letter-spaced mono label. Shrinks tracking, then size, to fit width."""
    value = value.upper()
    while width and size > 13:
        font = _font(face, size)
        total = sum(font.getlength(c) for c in value) + tracking * max(0, len(value) - 1)
        if total <= width:
            break
        if tracking > 1:
            tracking -= 1
        else:
            size -= 2
    font = _font(face, size)
    total = sum(font.getlength(c) for c in value) + tracking * max(0, len(value) - 1)
    x, y = xy
    if anchor.endswith("m") and anchor.startswith("m"):
        x -= total / 2
    elif anchor.startswith("r"):
        x -= total
    for ch in value:
        draw.text((x, y), ch, font=font, fill=color, anchor="lm")
        x += font.getlength(ch) + tracking
    return total


def _ink(d, box, text, *, face="heavy", align="left", colour=CREAM):
    """Fit actual glyph bounds into a box (kept from the approved layouts)."""
    x, y, w, h = box
    get_font = _heavy if face == "heavy" else lambda n: _font(face, n)
    if not text:
        return
    lo, hi = 1, max(12, h * 2)
    while hi > lo:
        size = (lo + hi + 1) // 2
        x0, y0, x1, y1 = d.textbbox((0, 0), text, font=get_font(size))
        if x1 - x0 <= w and y1 - y0 <= h:
            lo = size
        else:
            hi = size - 1
    font = get_font(lo)
    x0, y0, x1, y1 = d.textbbox((0, 0), text, font=font)
    pad = (w - (x1 - x0)) / 2 if align == "center" else 0
    d.text((x + pad - x0, y + (h - (y1 - y0)) / 2 - y0), text, font=font, fill=colour)


# ── Backgrounds ──────────────────────────────────────────────────────────

def _gradient(size, top, bottom):
    w, h = size
    strip = Image.new("RGB", (1, h))
    strip.putdata([_mix(top, bottom, y / max(1, h - 1)) for y in range(h)])
    return strip.resize(size)


def _stadium(size, colour, opacity, fade_left=False):
    """BC Place line art tinted one colour, optionally fading in from left."""
    try:
        with Image.open(ASSETS / "bc-place-lines.png") as source:
            mask = ImageOps.fit(source.convert("L"), size, method=Image.Resampling.LANCZOS)
    except OSError:
        return None
    alpha = mask.point(lambda v: int(v * opacity))
    if fade_left:
        w, h = size
        ramp = Image.linear_gradient("L").resize((w, h)).point(
            lambda v: 0 if v < 70 else int((v - 70) / 185 * 255))
        alpha = Image.composite(alpha, Image.new("L", size, 0), ramp)
    layer = Image.new("RGBA", size, _rgb(colour) + (0,))
    layer.putalpha(alpha)
    return layer


def _grain(size, strength=14):
    noise = Image.effect_noise(size, strength)
    return Image.merge("RGBA", (noise, noise, noise, Image.new("L", size, 11)))


def _vignette(size, strength=110):
    w, h = size
    mask = Image.radial_gradient("L").resize((w * 2, h * 2)).crop((w // 2, h // 2, w // 2 + w, h // 2 + h))
    layer = Image.new("RGBA", size, _rgb(NAVY_DEEP) + (0,))
    layer.putalpha(mask.point(lambda v: int(v / 255 * strength)))
    return layer


def _mosaic_band(size, theme, rows=2, tile=26):
    """Tissue-mosaic tile field (royal/white/black/gold) along top+bottom."""
    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rng = random.Random(20261218)
    weights = (0.52, 0.26, 0.12, 0.10)
    for band_y, flip in ((0, False), (h - rows * tile, True)):
        for row in range(rows):
            fade = 92 if row == (0 if not flip else rows - 1) else 42
            for x in range(0, w, tile):
                colour = rng.choices(MOSAIC, weights)[0]
                y = band_y + row * tile
                d.rectangle((x + 1, y + 1, x + tile - 2, y + tile - 2),
                            fill=_rgb(colour) + (fade,))
    return layer


@lru_cache(maxsize=16)
def _background_cached(size, theme_name, stadium_opacity, fade_left):
    from whitecaps_bot.design import MLS_CUP
    theme = MLS_CUP if theme_name == "mls_cup" else STANDARD
    im = _gradient(size, _mix(NAVY, "#1b2447", 0.55), NAVY_DEEP).convert("RGBA")
    stadium = _stadium(size, theme.accent_bright if theme.is_cup else SKY,
                       stadium_opacity, fade_left=fade_left)
    if stadium is not None:
        im.alpha_composite(stadium)
    im.alpha_composite(_vignette(size))
    if theme.mosaic:
        im.alpha_composite(_mosaic_band(size, theme))
    im.alpha_composite(_grain(size))
    d = ImageDraw.Draw(im)
    w, h = size
    if theme.frame:
        d.rectangle((26, 26, w - 27, h - 27), outline=_rgb(GOLD) + (255,), width=3)
        d.rectangle((38, 38, w - 39, h - 39), outline=_rgb(GOLD) + (140,), width=1)
    else:
        d.rectangle((0, 0, w, 10), fill=_rgb(SKY) + (255,))
    return im


def _background(size, theme, stadium_opacity=0.20, fade_left=False):
    im = _background_cached(size, theme.name, stadium_opacity, fade_left).copy()
    return im, ImageDraw.Draw(im)


def _canvas(size, stadium=False):
    """Plain/legacy canvas kept for the lineup sheet and its tests."""
    im = Image.new("RGB", size, NAVY)
    if stadium:
        with Image.open(ASSETS / "bc-place-lines.png") as source:
            mask = ImageOps.fit(source.convert("L"), size, method=Image.Resampling.LANCZOS)
        im.paste(SKY, (0, 0, *size), mask.point(lambda a: int(a * .20)))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, size[0], 10), fill=SKY)
    return im, d


def _png(im):
    with io.BytesIO() as result:
        im.convert("RGB").save(result, format="PNG", compress_level=1)
        return result.getvalue()


def _mark(im, x, y, size):
    with Image.open(ASSETS / "southsiders-roundel.png") as source:
        badge = ImageOps.contain(source.convert("RGBA"), (size, size))
    im.alpha_composite(badge, (x, y))


def _footer(im, d, theme, right=""):
    w, h = im.size
    inset = 64 if not theme.frame else 72
    y = h - (122 if theme.frame else 92)
    d.line((inset, y, w - inset, y), fill=_rgb(theme.accent) + (160,), width=2)
    _mark(im, inset, y + 18, 52)
    _tracked(d, (inset + 68, y + 44), "Vancouver Southsiders", 24, 3, _rgb(CREAM), width=w - inset * 2 - 320)
    if right:
        _tracked(d, (w - inset, y + 44), right, 22, 3, _rgb(theme.accent_bright), anchor="rm")


def _duo(d, x, y, width, height, colours):
    """Two-tone club bar; hairline keyline keeps dark halves visible."""
    d.rectangle((x - 2, y - 2, x + width + 1, y + height + 1), outline=_rgb(RULE) + (200,), width=2)
    mid = x + width // 2
    d.rectangle((x, y, mid - 1, y + height - 1), fill=_rgb(colours[0]) + (255,))
    d.rectangle((mid, y, x + width - 1, y + height - 1), fill=_rgb(colours[1]) + (255,))


def _pill(d, cx, cy, value, theme, size=30):
    font = _font(MONO, size)
    w = font.getlength(value) + 56
    d.rounded_rectangle((cx - w / 2, cy - 30, cx + w / 2, cy + 30), radius=30,
                        fill=_rgb(theme.accent) + (255,))
    ink = NAVY_DEEP if theme.is_cup else "#0a1a33"
    d.text((cx, cy + 1), value, font=font, fill=_rgb(ink), anchor="mm")


def _foil_text(im, xy, value, size, width, anchor="lm"):
    """Blackletter display text in a gold-foil gradient (cup treatment)."""
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    value, size = _fit(probe, value, size, width, DISPLAY)
    font = _font(DISPLAY, size)
    x0, y0, x1, y1 = probe.textbbox((0, 0), value, font=font)
    mask = Image.new("L", (x1 - x0 + 8, y1 - y0 + 8), 0)
    ImageDraw.Draw(mask).text((4 - x0, 4 - y0), value, font=font, fill=255)
    foil = _gradient(mask.size, GOLD_LIGHT, GOLD_DEEP).convert("RGBA")
    foil.putalpha(mask)
    # Soft glow behind the foil.
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    x, y = xy
    if anchor.startswith("m"):
        x -= mask.width // 2
    elif anchor.startswith("r"):
        x -= mask.width
    glow.alpha_composite(Image.merge("RGBA", (
        Image.new("L", mask.size, _rgb(GOLD)[0]), Image.new("L", mask.size, _rgb(GOLD)[1]),
        Image.new("L", mask.size, _rgb(GOLD)[2]), mask.point(lambda v: v // 3))),
        (int(x), int(y - mask.height / 2)))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(18)))
    im.alpha_composite(foil, (int(x), int(y - mask.height / 2)))
    return mask.width


def _display(im, d, xy, value, size, width, theme, anchor="lm"):
    if theme.is_cup:
        return _foil_text(im, xy, value, size, width, anchor)
    value, size = _fit(d, value, size, width, DISPLAY)
    d.text(xy, value, font=_font(DISPLAY, size), fill=_rgb(CREAM), anchor=anchor)
    return d.textlength(value, font=_font(DISPLAY, size))


def _trophy(im, cx, cy, height):
    """The real MLS Cup (Philip F. Anschutz Trophy) cutout, gold glow behind.

    Asset: assets/mls-cup-trophy.png, a transparent studio cutout sourced
    via a Pinterest MLS Cup trophy collection (Dec 2026); swap in a
    licensed MLS asset at the same path if one becomes available. Falls
    back to the drawn mark if the asset is missing.
    """
    layer = _trophy_photo(height) or _trophy_layer(height)
    glow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    glow.alpha_composite(layer, (int(cx - layer.width / 2), int(cy - layer.height / 2)))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(24)))
    im.alpha_composite(layer, (int(cx - layer.width / 2), int(cy - layer.height / 2)))


@lru_cache(maxsize=16)
def _trophy_photo(height):
    try:
        png = ASSETS / "mls-cup-trophy.png"
        if png.exists():
            with Image.open(png) as source:
                photo = source.convert("RGBA")
        else:
            # Shipped base64-encoded: the GitHub connector used to land
            # this change cannot push binary files. Drop a real PNG at
            # the path above and it takes over automatically.
            import base64
            import io

            raw = base64.b64decode((ASSETS / "mls-cup-trophy.png.b64").read_text())
            with Image.open(io.BytesIO(raw)) as source:
                photo = source.convert("RGBA")
    except (OSError, ValueError):
        return None
    width = max(1, round(photo.width * height / photo.height))
    return photo.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def _lockup_photo(width):
    """Official MLS Cup lockup (trophy mark + wordmark), extracted from
    the league match graphic Wyatt supplied Dec 2026. Same .b64 shipping
    as the trophy; a real PNG at mls-cup-lockup.png takes over."""
    try:
        png = ASSETS / "mls-cup-lockup.png"
        if png.exists():
            with Image.open(png) as source:
                photo = source.convert("RGBA")
        else:
            import base64
            import io

            raw = base64.b64decode((ASSETS / "mls-cup-lockup.png.b64").read_text())
            with Image.open(io.BytesIO(raw)) as source:
                photo = source.convert("RGBA")
    except (OSError, ValueError):
        return None
    height = max(1, round(photo.height * width / photo.width))
    return photo.resize((width, height), Image.Resampling.LANCZOS)


def _lockup(im, cx, cy, width):
    layer = _lockup_photo(width)
    if layer is None:
        return False
    im.alpha_composite(layer, (round(cx - layer.width / 2), round(cy - layer.height / 2)))
    return True


@lru_cache(maxsize=16)
def _trophy_layer(height):
    s = 3
    w, h = int(height * 0.92 * s), int(height * s)
    layer = Image.new("RGBA", (w + 60 * s, h + 60 * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    ox, oy = 30 * s, 30 * s
    bowl_w, bowl_h = int(w * 0.72), int(h * 0.50)
    bx = ox + (w - bowl_w) // 2
    # Handles first, so the bowl overlaps their inner ends.
    for sign in (-1, 1):
        hx = ox + w // 2 + sign * int(bowl_w * 0.46)
        d.ellipse((hx - int(bowl_w * 0.21), oy + int(bowl_h * 0.10),
                   hx + int(bowl_w * 0.21), oy + int(bowl_h * 0.78)),
                  outline=_rgb(GOLD) + (255,), width=12 * s)
    # Bowl: straight rim tapering to a curved belly.
    bowl = Image.new("L", layer.size, 0)
    bd = ImageDraw.Draw(bowl)
    bd.polygon([(bx, oy), (bx + bowl_w, oy),
                (bx + int(bowl_w * 0.80), oy + bowl_h), (bx + int(bowl_w * 0.20), oy + bowl_h)], fill=255)
    bd.ellipse((bx + int(bowl_w * 0.12), oy + int(bowl_h * 0.34),
                bx + int(bowl_w * 0.88), oy + int(bowl_h * 1.16)), fill=255)
    bd.rectangle((bx, oy, bx + bowl_w, oy + int(bowl_h * 0.42)), fill=255)
    foil = _gradient(layer.size, GOLD_LIGHT, GOLD_DEEP).convert("RGBA")
    foil.putalpha(bowl)
    layer.alpha_composite(foil)
    d = ImageDraw.Draw(layer)
    # Rim and a vertical highlight so the bowl reads as metal, not a blob.
    d.rounded_rectangle((bx - 8 * s, oy - 11 * s, bx + bowl_w + 8 * s, oy + 9 * s),
                        radius=8 * s, fill=_rgb(GOLD_LIGHT) + (255,))
    hl = Image.new("RGBA", layer.size, (255, 255, 255, 0))
    ImageDraw.Draw(hl).rounded_rectangle(
        (bx + int(bowl_w * 0.16), oy + int(bowl_h * 0.14),
         bx + int(bowl_w * 0.30), oy + int(bowl_h * 0.86)),
        radius=18 * s, fill=(255, 248, 220, 72))
    hl.putalpha(Image.composite(hl.getchannel("A"), Image.new("L", layer.size, 0), bowl))
    layer.alpha_composite(hl.filter(ImageFilter.GaussianBlur(6 * s)))
    d = ImageDraw.Draw(layer)
    # Star cut into the bowl.
    sx, sy, r = ox + w // 2, oy + int(bowl_h * 0.50), int(bowl_w * 0.14)
    star = [(sx + r * (1 if i % 2 == 0 else 0.45) * math.sin(i * math.pi / 5),
             sy - r * (1 if i % 2 == 0 else 0.45) * math.cos(i * math.pi / 5)) for i in range(10)]
    d.polygon(star, fill=_rgb(NAVY_DEEP) + (235,))
    # Stem, collar and base.
    stem_w = int(w * 0.15)
    d.rectangle((ox + w // 2 - stem_w // 2, oy + int(bowl_h * 1.04),
                 ox + w // 2 + stem_w // 2, oy + int(h * 0.84)), fill=_rgb(GOLD) + (255,))
    d.rounded_rectangle((ox + int(w * 0.38), oy + int(h * 0.80),
                         ox + int(w * 0.62), oy + int(h * 0.87)),
                        radius=6 * s, fill=_rgb(GOLD_LIGHT) + (255,))
    d.polygon([(ox + int(w * 0.32), oy + h), (ox + int(w * 0.68), oy + h),
               (ox + int(w * 0.60), oy + int(h * 0.87)), (ox + int(w * 0.40), oy + int(h * 0.87))],
              fill=_rgb(GOLD_DEEP) + (255,))
    d.rectangle((ox + int(w * 0.28), oy + h - 8 * s, ox + int(w * 0.72), oy + h),
                fill=_rgb(GOLD_LIGHT) + (255,))
    return layer.resize((layer.width // s, layer.height // s), Image.Resampling.LANCZOS)


# ── Teams ────────────────────────────────────────────────────────────────

_SHORT = {
    "Vancouver Whitecaps": "Whitecaps", "Vancouver Whitecaps FC": "Whitecaps",
    "San Jose Earthquakes": "San Jose", "Seattle Sounders FC": "Seattle",
    "Portland Timbers": "Portland", "Los Angeles Football Club": "LAFC",
    "Los Angeles FC": "LAFC", "New England Revolution": "New England",
    "Real Salt Lake": "RSL", "New York City FC": "NYCFC",
    "New York Red Bulls": "NY Red Bulls", "Sporting Kansas City": "Sporting KC",
    "St. Louis City SC": "St. Louis", "Atlanta United FC": "Atlanta",
    "Chicago Fire FC": "Chicago", "Columbus Crew": "Columbus",
    "Houston Dynamo FC": "Houston", "Minnesota United FC": "Minnesota",
    "Nashville SC": "Nashville", "Philadelphia Union": "Philadelphia",
    "Charlotte FC": "Charlotte", "FC Cincinnati": "Cincinnati",
    "Inter Miami CF": "Inter Miami", "CF Montréal": "Montréal",
    "San Diego FC": "San Diego",
}
WC_BAR = ("#82bfed", CREAM)


def _short_club(name):
    return _SHORT.get(name, name)


def _art_teams(match):
    """Whitecaps-first presentation, including away matches."""
    home = "whitecaps" in match.home_name.lower() or "vancouver" in match.home_name.lower()
    opponent = match.away_name if home else match.home_name
    main, secondary = team_colours(
        opponent, match.away_color if home else match.home_color,
        match.away_alt_color if home else match.home_alt_color)

    def colour(value, fallback):
        value = (value or "").lstrip("#")
        return f"#{value}" if re.fullmatch(r"[0-9a-fA-F]{6}", value) else fallback

    return home, _short_club(opponent), (colour(main, "#0054b3"), colour(secondary, "#090c17"))


def _matchup(d, opponent, separator, x, y, width, colour=CREAM):
    sizes = (68, 38, 68)
    words = ("Whitecaps", separator, opponent)
    for scale in range(100, 33, -2):
        fonts = [_heavy(max(10, size * scale // 100)) for size in sizes]
        lengths = [d.textlength(w, font=f) for w, f in zip(words, fonts)]
        if sum(lengths) + 32 <= width:
            cursor = x
            for word, font, length in zip(words, fonts, lengths):
                d.text((cursor, y), word, font=font, fill=_rgb(colour), anchor="ls")
                cursor += length + 16
            return
    _ink(d, (x, y - 62, width, 62), " ".join(words), colour=colour)


def _kicker(d, x, y, match, theme, fallback, width, anchor="lm"):
    label = competition_label(match) or fallback
    if theme.is_cup:
        label = "MLS Cup Final"
    _tracked(d, (x, y), label, 27, 7, _rgb(theme.accent_bright), anchor=anchor, width=width)
    return label


# ── Post types ───────────────────────────────────────────────────────────

def matchday(match: MatchState, theme: Theme | None = None) -> bytes:
    theme = theme or theme_for(match)
    im, d = _background((1280, 720), theme, stadium_opacity=0.30, fade_left=True)
    home, opponent, colours = _art_teams(match)
    x = 72 if theme.frame else 56
    _kicker(d, x + 4, 96, match, theme, "Matchday", 760)
    title = "The Final" if theme.is_cup else "Match Day"
    _display(im, d, (x, 232), title, 190, 800, theme)
    d = ImageDraw.Draw(im)
    _matchup(d, opponent, "vs" if home else "at", x + 2, 392, 790)
    _duo(d, x + 2, 410, 360, 14, WC_BAR)
    _duo(d, x + 402, 410, 330, 14, colours)
    if match.starts_at:
        local = match.starts_at.astimezone(PT)
        stamp = f"{local.strftime('%I:%M %p').lstrip('0')} PT"
        _ink(d, (x, 452, 560, 84), stamp)
        date = f"{local:%a %b} {local.day}".upper()
        location = f"{date}  /  {match.venue.upper()}" if match.venue else date
    else:
        _ink(d, (x, 452, 640, 84), "Kickoff TBD")
        location = match.venue.upper()
    _tracked(d, (x + 4, 572), location, 26, 4, _rgb(CREAM), width=820)
    _mark(im, x, 606, 62)
    _tracked(d, (x + 78, 638), "Vancouver Southsiders", 22, 3, _rgb(theme.accent_bright), width=520)
    if theme.trophy:
        _lockup(im, 1032, 92, 296)
        _trophy(im, 1046, 368, 376)
    return _png(im)


def _score_block(im, d, theme, wc_score, opp_score, opponent, colours, top=470):
    """Huge Whitecaps-first score with names and club bars under each side."""
    if wc_score is not None and opp_score is not None:
        _ink(d, (92, top, 380, 300), str(wc_score), align="center")
        d.rectangle((508, top + 138, 572, top + 156), fill=_rgb(theme.accent) + (255,))
        _ink(d, (608, top, 380, 300), str(opp_score), align="center")
    else:
        _ink(d, (92, top + 60, 896, 180), "Score updating", align="center")
    _ink(d, (92, top + 322, 380, 52), "Whitecaps", face=SANS, align="center")
    _ink(d, (608, top + 322, 380, 52), opponent, face=SANS, align="center")
    _duo(d, 96, top + 392, 372, 16, WC_BAR)
    _duo(d, 612, top + 392, 372, 16, colours)


def score_card(match: MatchState, title: str, detail: str, score,
               minute=None, note="", theme: Theme | None = None) -> bytes:
    """Goal / kickoff / half time / extra time / penalties card."""
    theme = theme or theme_for(match)
    im, d = _background((1080, 1350), theme, stadium_opacity=0.16)
    home, opponent, colours = _art_teams(match)
    x = 72
    label = competition_label(match)
    kicker = label if label else ("Live" if match.state == "in" else "Matchday")
    if not (theme.is_cup and _lockup(im, x + 148, 104, 292)):
        _tracked(d, (x + 2, 104), kicker, 27, 7, _rgb(theme.accent_bright), width=640)
    if minute is not None:
        _pill(d, 930, 104, f"{minute}'", theme)
    _display(im, d, (x, 238), title, 168, 936, theme)
    d = ImageDraw.Draw(im)
    d.line((x, 330, 1008, 330), fill=_rgb(theme.accent) + (255,), width=3)
    if detail:
        _text(d, (x, 402), detail, 62, 936)
    home_goals, away_goals = score if score is not None else (None, None)
    wc_score, opp_score = (home_goals, away_goals) if home else (away_goals, home_goals)
    _score_block(im, d, theme, wc_score, opp_score, opponent, colours, top=478)
    matchup = f"Whitecaps {'vs' if home else 'at'} {opponent}"
    if match.venue:
        matchup += f"  /  {match.venue}"
    _tracked(d, (540, 972), matchup, 25, 5, _rgb(theme.accent_bright), anchor="mm", width=880)
    if note:
        _tracked(d, (540, 1022), note, 27, 2, _rgb(CREAM), anchor="mm", width=880)
    if theme.trophy:
        _trophy(im, 540, 1128, 140)
    _footer(im, d, theme, right="MLS Cup" if theme.is_cup else "")
    return _png(im)


def full_time(match: MatchState, verdict: str, sample: bool = False,
              theme: Theme | None = None) -> bytes:
    theme = theme or theme_for(match)
    im, d = _background((1080, 1350), theme, stadium_opacity=0.14)
    home, opponent, colours = _art_teams(match)
    scores = (match.home_goals, match.away_goals) if home else (match.away_goals, match.home_goals)
    penalties = ((match.home_shootout, match.away_shootout) if home
                 else (match.away_shootout, match.home_shootout))
    label = re.sub(r" [0-9]+[–-][0-9]+$", "", verdict)
    wc_won = label.lower().startswith("whitecaps win")
    champions = theme.is_cup and wc_won and not sample
    title = "Champions" if champions else "Full Time"
    if not (theme.is_cup and _lockup(im, 540, 104, 292)):
        _kicker(d, 540, 104, match, theme, "Match Result", 700, anchor="mm")
    _display(im, d, (540, 242), title, 196, 940, theme, anchor="mm")
    d = ImageDraw.Draw(im)
    verdict_text = "SAMPLE RESULT" if sample else (
        "Whitecaps win the MLS Cup" if champions else label.upper())
    _ink(d, (92, 356, 896, 58), verdict_text, align="center",
         colour=GOLD_LIGHT if champions else CREAM)
    _score_block(im, d, theme, scores[0], scores[1], opponent, colours, top=448)
    y = 918
    if None not in penalties and penalties[0] != penalties[1]:
        _tracked(d, (540, y), f"Penalties  {penalties[0]}–{penalties[1]}", 28, 5,
                 _rgb(theme.accent_bright), anchor="mm", width=800)
        y += 54
    if match.venue:
        _tracked(d, (540, y), match.venue, 25, 6, _rgb(CREAM), anchor="mm", width=800)
    if theme.trophy:
        _trophy(im, 540, 1128, 168)
    _footer(im, d, theme, right="MLS Cup" if theme.is_cup else "")
    return _png(im)


# ── Starting XI ──────────────────────────────────────────────────────────

def _lineup_luminance(rgb):
    def linear(channel):
        srgb = channel / 255
        return srgb / 12.92 if srgb <= .04045 else ((srgb + .055) / 1.055) ** 2.4
    return sum(coef * linear(channel) for coef, channel in zip((.2126, .7152, .0722), rgb))


def _lineup_number_colour(rgb):
    luminance = _lineup_luminance(rgb)
    return "#ffffff" if 1.05 / (luminance + .05) >= (luminance + .05) / .05 else "#000000"


def _lineup_on_navy(rgb, minimum):
    background = _lineup_luminance((17, 23, 43))
    while (_lineup_luminance(rgb) + .05) / (background + .05) < minimum:
        rgb = tuple((3 * channel + 255) // 4 for channel in rgb)
    return rgb


def _lineup_text_accent(rgb):
    # Brighten only the text accent, not the official club strip.
    return _lineup_on_navy(rgb, 4.5)


def lineup_club_palette(primary: str, secondary: str) -> Palette:
    """Use exact club colours on large swatches; adjust only small visible roles."""
    def parse(value):
        value = (value or "").lstrip("#")
        return tuple(bytes.fromhex(value)) if re.fullmatch(r"[0-9A-Fa-f]{6}", value) else None

    primary_rgb, secondary_rgb = parse(primary), parse(secondary)
    base = primary_rgb or secondary_rgb or (165, 170, 180)
    trim = secondary_rgb or (243, 241, 235)
    accent = max((base, trim), key=lambda rgb: max(rgb) - min(rgb))
    ring = trim
    if (_lineup_luminance(base) + .05) / (_lineup_luminance((17, 23, 43)) + .05) < 3:
        ring = _lineup_on_navy(trim if trim != base else accent, 3)
    number = tuple(bytes.fromhex(_lineup_number_colour(base)[1:]))
    return Palette(accent=accent, bar=(base, trim), disc=base, number=number, ring=ring)


def starting_xi(lineup: TeamLineup, palette: Palette = WHITECAPS,
                theme: Theme | None = None) -> bytes:
    theme = theme or STANDARD
    im, d = _background((1080, 1350), theme, stadium_opacity=0.10)
    accent = _lineup_on_navy(palette.accent, 4.5)
    if theme.is_cup:
        accent = _rgb(GOLD_LIGHT)
    number = _lineup_number_colour(palette.disc)
    if theme.is_cup:
        _duo(d, 64, 64, 952, 14, palette.bar)
    else:
        # Full-width club strip across the top: the two XIs are told apart
        # at a glance in the thread list.
        mid = 540
        d.rectangle((0, 0, mid - 1, 17), fill=tuple(palette.bar[0]) + (255,))
        d.rectangle((mid, 0, 1079, 17), fill=tuple(palette.bar[1]) + (255,))
    _tracked(d, (66, 118), lineup.team_name, 30, 5, accent, width=700)
    if theme.is_cup and not _lockup(im, 906, 118, 216):
        _tracked(d, (1014, 118), "MLS Cup Final", 26, 4, _rgb(GOLD_LIGHT), anchor="rm", width=340)
    _display(im, d, (64, 208), "Starting XI", 138, 952, theme)
    d = ImageDraw.Draw(im)
    d.line((64, 282, 1016, 282), fill=_rgb(theme.accent) + (255,), width=3)
    formation = lineup.formation.strip()
    parts = formation.split("-")
    valid = all(p.isascii() and p.isdigit() and 0 < int(p) <= 10 for p in parts)
    if valid and sum(map(int, parts)) == 10 and len(parts) > 1:
        _pill(d, 920, 330, formation, theme, size=28)
        pitch = (64, 386, 1016, 1197)
        d.rounded_rectangle(pitch, radius=18, fill=_mix(NAVY, "#232349", 0.7) + (255,),
                            outline=_rgb(RULE) + (255,), width=3)
        d.line((64, 791, 1016, 791), fill=_rgb(RULE) + (255,), width=3)
        d.ellipse((475, 726, 605, 856), outline=_rgb(RULE) + (255,), width=3)
        d.rectangle((310, 386, 770, 512), outline=_rgb(RULE) + (255,), width=3)
        d.rectangle((310, 1071, 770, 1197), outline=_rgb(RULE) + (255,), width=3)
        groups = list(reversed(arrange(lineup)))
        names = display_names(list(lineup.starters))
        for index, row in enumerate(groups):
            y = 446 + index * 690 / max(1, len(groups) - 1)
            cell = 952 / len(row)
            for col, player in enumerate(row):
                x = 64 + (col + .5) * cell
                d.ellipse((x - 30, y - 30, x + 30, y + 30), fill=palette.disc + (255,),
                          outline=palette.ring + (255,), width=5)
                _text(d, (x, y), player.jersey or "?", 32, 48, SANS, number, "mm")
                label = names.get(player.name) or player.name
                half_label = min(cell / 2 - 4, d.textlength(label, font=_font(SANS, 38)) / 2 + 8)
                d.rounded_rectangle((x - half_label, y + 35, x + half_label, y + 79),
                                    radius=6, fill=_rgb(NAVY) + (255,))
                _text(d, (x, y + 57), label, 38, cell - 18, SANS, CREAM, "mm")
    else:
        _tracked(d, (66, 330), "Formation not available", 27, 4, accent, width=700)
        for index, player in enumerate(lineup.starters):
            y = 410 + index * 72
            _text(d, (64, y), player.jersey or "?", 38, 70, MONO, accent)
            _text(d, (152, y), player.name, 43, 864)
            d.line((64, y + 32, 1016, y + 32), fill=_rgb(RULE) + (255,), width=2)
    _footer(im, d, theme, right="MLS Cup" if theme.is_cup else "")
    return _png(im)


# ── Delivery ─────────────────────────────────────────────────────────────

def attachment(renderer, filename, alt, *args) -> discord.File | None:
    try:
        return discord.File(io.BytesIO(renderer(*args)), filename=filename, description=alt[:1024])
    except Exception:
        logger.exception("Could not render %s; sending match text without the image", filename)
        return None


async def render_banner(match: MatchState) -> bytes | None:
    try:
        return await asyncio.to_thread(matchday, match)
    except Exception:
        logger.exception("Could not render matchday banner; sending text only")
        return None
