"""Match-day banner image for the thread opener.

Whitecaps crest on the left on navy, opponent crest on the right on their own
colour, the round name across the top and the kickoff time big along the
bottom. Built with Pillow from ESPN's crest PNGs; if anything fails the caller
posts the opener without an image.
"""
from __future__ import annotations

import asyncio
import io
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from whitecaps_bot.apifootball import MatchState
from whitecaps_bot.club_colours import team_colours

logger = logging.getLogger("whitecaps_bot.banner")

FONTS = Path(__file__).parent / "assets" / "fonts"
PT = ZoneInfo("America/Vancouver")

W, H = 1280, 720
BAND_Y = 560                  # Southsiders band along the bottom
_SHORT_LABELS = {
    "San Jose Earthquakes": "San Jose", "Seattle Sounders FC": "Seattle", "Real Salt Lake": "RSL",
    "Los Angeles FC": "LAFC", "LA Galaxy": "LA Galaxy", "Portland Timbers": "Portland",
}
NAVY = (0, 36, 93)            # Whitecaps navy #00245D
SKY = (157, 194, 234)         # Whitecaps light blue #9DC2EA
WHITE = (255, 255, 255)
FALLBACK_OPP = (58, 63, 71)
# Vancouver Southsiders brand, sampled from their match-day posts.
SS_NAVY = (0x1C, 0x1D, 0x3D)       # poster background
SS_INK = (0x0A, 0x0A, 0x2A)        # darkest navy, for text on light blue
SS_SKY = (0x9B, 0xBB, 0xE1)        # light blue
SS_OFFWHITE = (0xEA, 0xEC, 0xF2)   # headline white
ROUNDEL = Path(__file__).parent / "assets" / "southsiders-roundel.png"
STADIUM_ART = Path(__file__).parent / "assets" / "bc-place-lines.png"
LOGO_TIMEOUT = aiohttp.ClientTimeout(total=5)


def _font(name: str, size: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONTS / name), size)
    if weight is not None:
        try:
            # DM Sans is a variable font: axes are optical size, weight.
            font.set_variation_by_axes([14, weight])
        except (OSError, AttributeError):
            pass
    return font


def _hex(value: str) -> tuple[int, int, int] | None:
    value = (value or "").strip().lstrip("#")
    if len(value) != 6:
        return None
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return None


def _luma(rgb: tuple[int, int, int]) -> float:
    r, g, b = (c / 255 for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def opponent_color(primary: str, alternate: str) -> tuple[int, int, int]:
    """The opponent's colour, dark enough to carry white text and lines.

    Prefers their primary, then their alternate, as long as it isn't very
    light. Only if both are light (white, pale yellow) is one darkened.
    Navy-like blues are kept: every layout now shows the opponent on navy
    or next to light blue, with white outlines, so they stay distinct.
    (ESPN lists San Jose as 003da6 / ffffff; an earlier "too close to
    navy" rule turned them grey.)"""
    parsed = [rgb for rgb in (_hex(primary), _hex(alternate)) if rgb is not None]
    for rgb in parsed:
        if _luma(rgb) <= 0.6:
            return rgb
    if parsed:
        # Very light colours can't carry white text; darken the first.
        return tuple(int(c * 0.55) for c in parsed[0])  # type: ignore[return-value]
    return FALLBACK_OPP


def _whitecaps_is_home(match: MatchState) -> bool:
    name = match.home_name.lower()
    return "whitecaps" in name or "vancouver" in name


async def _fetch(session: aiohttp.ClientSession, url: str) -> bytes | None:
    if not url:
        return None
    try:
        async with session.get(url) as response:
            response.raise_for_status()
            return await response.read()
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logger.warning("Crest download failed for %s: %s", url, exc)
        return None


def _initials(name: str) -> str:
    words = [w for w in name.split() if w.lower() not in ("fc", "sc", "cf", "the")]
    return "".join(w[0] for w in words[:3]).upper() or name[:3].upper()


def _vfont(name: str, size: int, style: str = "Bold") -> ImageFont.FreeTypeFont:
    """A weight of one of the variable Southsiders fonts (Big Shoulders, Work Sans)."""
    font = ImageFont.truetype(str(FONTS / name), size)
    try:
        font.set_variation_by_name(style)
    except (OSError, ValueError, AttributeError):
        pass
    return font


def _bc_place(size: tuple[int, int], color: tuple[int, int, int, int]) -> Image.Image:
    """Faint line drawing of BC Place from above: the oval bowl, the ring of
    masts around the roof, cables running in to the oval roof opening, and
    the pitch inside."""
    import math

    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = w / 2, h * 0.60
    outer = (w * 0.56, h * 0.42)       # roof rim
    inner = (w * 0.25, h * 0.15)       # roof opening
    wall = h * 0.20                    # facade height below the rim

    def pt(rx: float, ry: float, deg: float, dy: float = 0.0) -> tuple[float, float]:
        a = math.radians(deg)
        return cx + math.cos(a) * rx, cy + math.sin(a) * ry + dy

    # Facade: rim, base, and the vertical ribs between (front half only).
    d.ellipse((cx - outer[0], cy - outer[1], cx + outer[0], cy + outer[1]), outline=color, width=3)
    d.arc((cx - outer[0], cy - outer[1] + wall, cx + outer[0], cy + outer[1] + wall), 0, 180, fill=color, width=3)
    for deg in range(0, 181, 10):
        d.line((pt(*outer, deg), pt(*outer, deg, wall)), fill=color, width=2)
    # Roof opening and the cables that carry the roof.
    d.ellipse((cx - inner[0], cy - inner[1], cx + inner[0], cy + inner[1]), outline=color, width=3)
    masts = 36
    for k in range(masts):
        deg = k * 360 / masts
        base = pt(*outer, deg)
        top = (base[0], base[1] - h * 0.07)          # mast rising above the rim
        d.line((base, top), fill=color, width=3)
        d.line((top, pt(*inner, deg)), fill=color, width=2)   # cable to the opening
        d.line((base, pt(*inner, deg)), fill=color, width=1)  # roof panel seam
    # Pitch seen through the opening.
    px, py = inner[0] * 0.72, inner[1] * 0.62
    d.rectangle((cx - px, cy - py, cx + px, cy + py), outline=color, width=2)
    d.line((cx, cy - py, cx, cy + py), fill=color, width=2)
    d.ellipse((cx - 26, cy - 12, cx + 26, cy + 12), outline=color, width=2)
    return layer


def _stadium_layer(size: tuple[int, int], color: tuple[int, int, int], opacity: float) -> Image.Image:
    """BC Place line art (Wyatt's interior drawing) tinted one colour.

    Falls back to the simple drawn outline if the asset is missing."""
    try:
        lines = Image.open(STADIUM_ART).convert("L")
    except OSError:
        return _bc_place(size, color + (int(255 * opacity),))
    if lines.size != size:
        lines = lines.resize(size, Image.LANCZOS)
    layer = Image.new("RGBA", size, color + (0,))
    layer.putalpha(lines.point(lambda v: int(v * opacity)))
    return layer


def _grain(size: tuple[int, int], strength: int = 10) -> Image.Image:
    """Light print grain, like the halftone texture on the club posts."""
    import random

    rng = random.Random(1999)
    w, h = size
    small = Image.new("L", (w // 2, h // 2))
    small.putdata([128 + rng.randint(-strength, strength) for _ in range((w // 2) * (h // 2))])
    small = small.resize(size, Image.NEAREST)
    return Image.merge("RGBA", (small, small, small, Image.new("L", size, 26)))


def _crest_cutout(raw: bytes | None, label: str, ring: tuple[int, int, int], size: int) -> Image.Image:
    """The crest on its own (no disc), or a lettered disc if the PNG is missing."""
    logo = None
    if raw:
        try:
            logo = Image.open(io.BytesIO(raw)).convert("RGBA")
        except OSError:
            logo = None
    if logo is not None:
        bbox = logo.getbbox()
        if bbox:
            logo = logo.crop(bbox)
        logo.thumbnail((size, size), Image.LANCZOS)
        return logo
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    d.ellipse((8, 8, size - 8, size - 8), fill=WHITE + (255,), outline=ring + (255,), width=8)
    d.text((size / 2, size / 2), label, font=_font("Anton-Regular.ttf", size // 3), fill=ring + (255,), anchor="mm")
    return tile


def _place(img: Image.Image, crest: Image.Image, cx: int, cy: int, glow: tuple[int, int, int, int] | None) -> None:
    """Paste a crest centred on (cx, cy) with a soft shadow and optional halo."""
    pad = 40
    canvas = Image.new("RGBA", (crest.width + pad * 2, crest.height + pad * 2), (0, 0, 0, 0))
    alpha = crest.getchannel("A")
    if glow is not None:
        halo = Image.new("RGBA", canvas.size, glow[:3] + (0,))
        halo.putalpha(Image.new("L", canvas.size, 0))
        mask = Image.new("L", canvas.size, 0)
        mask.paste(alpha, (pad, pad))
        mask = mask.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(14))
        halo.putalpha(mask.point(lambda v: v * glow[3] // 255))
        canvas.alpha_composite(halo)
    shadow_mask = Image.new("L", canvas.size, 0)
    shadow_mask.paste(alpha, (pad + 6, pad + 12))
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow.putalpha(shadow_mask.filter(ImageFilter.GaussianBlur(10)).point(lambda v: v * 110 // 255))
    canvas.alpha_composite(shadow)
    canvas.alpha_composite(crest, (pad, pad))
    img.alpha_composite(canvas, (cx - canvas.width // 2, cy - canvas.height // 2))


def _tracked_width(text: str, font: ImageFont.FreeTypeFont, tracking: float) -> float:
    return sum(font.getlength(ch) for ch in text) + tracking * max(0, len(text) - 1)


def _tracked(
    d: ImageDraw.ImageDraw, x: float, y: float, text: str, font: ImageFont.FreeTypeFont,
    fill: tuple[int, ...], tracking: float, align: str = "left",
) -> None:
    """Letter-spaced text, like the monospace labels on the club posts."""
    if align == "right":
        x -= _tracked_width(text, font, tracking)
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill, anchor="lm")
        x += font.getlength(ch) + tracking


def _dotted(d: ImageDraw.ImageDraw, x0: float, x1: float, y: float, color: tuple[int, ...]) -> None:
    x = x0
    while x < x1:
        d.line((x, y, min(x + 3, x1), y), fill=color, width=2)
        x += 7


def _team_bar(
    d: ImageDraw.ImageDraw, cx: float, y: float, colors: tuple[tuple[int, int, int], ...],
    keyline: tuple[int, int, int] | None = None,
) -> None:
    """The two-tone team-colour bar the club posts put under team names.

    ``keyline`` draws a thin outline so a team colour stays visible when the
    bar sits on that same colour (the opponent's half of the banner)."""
    width, height = 300, 10
    x0 = cx - width / 2
    step = width / len(colors)
    if keyline is not None:
        d.rectangle((x0 - 3, y - 3, x0 + width + 3, y + height + 3), fill=keyline + (255,))
    for i, c in enumerate(colors):
        d.rectangle((x0 + i * step, y, x0 + (i + 1) * step, y + height), fill=c + (255,))


def compose(
    match: MatchState,
    wc_crest: bytes | None,
    opp_crest: bytes | None,
) -> bytes:
    """Draw the banner and return PNG bytes. Pure: no network.

    Broadcast-style split: Whitecaps on Southsiders light blue at left,
    opponent on their own colour at right, a steep diagonal between them and
    a faint BC Place drawing behind. Team names sit over two-tone colour
    bars. Along the bottom, a Southsiders navy band in the style of their
    posts: compass roundel, blackletter "Match Day", and date, kickoff and
    venue in spaced monospace over dotted rules.
    """
    wc_home = _whitecaps_is_home(match)
    opp_name = match.away_name if wc_home else match.home_name
    # Official club colours where we have them; ESPN's otherwise.
    opp_primary, opp_alt = team_colours(
        opp_name,
        match.away_color if wc_home else match.home_color,
        match.away_alt_color if wc_home else match.home_alt_color,
    )
    opp_rgb = opponent_color(opp_primary, opp_alt)
    alt_rgb = _hex(opp_alt)

    art_h = BAND_Y
    img = Image.new("RGBA", (W, H), SS_SKY + (255,))

    # Opponent side, split on a steep diagonal (top right to bottom left).
    top_x, bottom_x = int(W * 0.64), int(W * 0.36)
    right_mask = Image.new("L", (W, art_h), 0)
    ImageDraw.Draw(right_mask).polygon([(top_x, 0), (W, 0), (W, art_h), (bottom_x, art_h)], fill=255)
    img.paste(Image.new("RGBA", (W, art_h), opp_rgb + (255,)), (0, 0), right_mask)

    # BC Place drawing: navy on the light-blue side, white on the colour side.
    blank = Image.new("RGBA", (W, art_h), (0, 0, 0, 0))
    left_mask = right_mask.point(lambda v: 255 - v)
    img.alpha_composite(Image.composite(_stadium_layer((W, art_h), SS_INK, 0.30), blank, left_mask))
    img.alpha_composite(Image.composite(_stadium_layer((W, art_h), WHITE, 0.34), blank, right_mask))

    # Crests, then team names over colour bars.
    crest_size = 290
    cy = int(art_h * 0.40)
    lx, rx = int(W * 0.24), int(W * 0.77)
    opp_abbr = (match.away_abbr if wc_home else match.home_abbr) or _initials(opp_name)
    wc_tile = _crest_cutout(wc_crest, "VAN", SS_INK, crest_size)
    opp_tile = _crest_cutout(opp_crest, opp_abbr.upper()[:4], opp_rgb if _luma(opp_rgb) < 0.6 else SS_INK, crest_size)
    _place(img, wc_tile, lx, cy, glow=None)
    # A soft light halo keeps a dark crest readable on its own dark colour.
    _place(img, opp_tile, rx, cy, glow=(255, 255, 255, 70))

    d = ImageDraw.Draw(img)
    name_font = _vfont("WorkSans.ttf", 40, "Medium")
    name_y = int(art_h * 0.83)
    opp_label = _SHORT_LABELS.get(opp_name, opp_name).upper()
    while name_font.getlength(opp_label) > 380 and name_font.size > 24:
        name_font = _vfont("WorkSans.ttf", name_font.size - 2, "Medium")
    d.text((lx, name_y), "WHITECAPS", font=_vfont("WorkSans.ttf", 40, "Medium"), fill=SS_INK + (255,), anchor="mm")
    d.text((rx, name_y), opp_label, font=name_font, fill=WHITE + (255,), anchor="mm")
    _team_bar(d, lx, name_y + 30, (SS_INK, WHITE))
    # White plus their second colour. With no distinct second colour from
    # ESPN, white plus their primary; the keyline keeps the primary visible
    # on their own background.
    # A white (or near-white) second colour is pointless beside the white
    # half, so their main colour is used instead: San Jose's ESPN second
    # colour is ffffff, which made the bar all white.
    usable = alt_rgb and _distance(alt_rgb, opp_rgb) > 60 and _distance(alt_rgb, WHITE) > 60
    second = alt_rgb if usable else opp_rgb
    _team_bar(d, rx, name_y + 30, (WHITE, second), keyline=WHITE)

    # Southsiders band.
    d.rectangle((0, BAND_Y, W, H), fill=SS_NAVY + (255,))
    band_top, band_h = BAND_Y, H - BAND_Y
    try:
        roundel = Image.open(ROUNDEL).convert("RGBA")
        roundel.thumbnail((band_h - 36, band_h - 36), Image.LANCZOS)
        img.alpha_composite(roundel, (40, band_top + (band_h - roundel.height) // 2))
        text_x = 40 + roundel.width + 28
    except OSError:
        text_x = 44
    d = ImageDraw.Draw(img)
    col_x0, col_x1 = 790, W - 44
    kicker = (match.headline or "Major League Soccer").upper()
    mono = _font("IBMPlexMono-Medium.ttf", 16)
    while _tracked_width(kicker, mono, 4) > col_x0 - text_x - 40 and mono.size > 11:
        mono = _font("IBMPlexMono-Medium.ttf", mono.size - 1)
    _tracked(d, text_x + 2, band_top + 36, kicker, mono, SS_SKY + (255,), tracking=4)
    d.text((text_x, band_top + 92), "Match Day", font=_font("UnifrakturMaguntia.ttf", 70),
           fill=SS_OFFWHITE + (255,), anchor="lm")

    # Details, right-hand column, poster style: label left, value right.
    if match.starts_at is not None:
        local = match.starts_at.astimezone(PT)
        when = f"{local.strftime('%a %b').upper()} {local.day}, {local.strftime('%I:%M %p').lstrip('0')} K.O."
    else:
        when = "KICKOFF TBC"
    rows = [("DATE/TIME", when), ("VENUE", (match.venue or "TBC").upper())]
    label_font = _font("IBMPlexMono-Regular.ttf", 15)
    value_font = _font("IBMPlexMono-Medium.ttf", 22)
    for i, (label, value) in enumerate(rows):
        y = band_top + 38 + i * 50
        while _tracked_width(value, value_font, 1.5) > col_x1 - col_x0 - 130 and value_font.size > 14:
            value_font = _font("IBMPlexMono-Medium.ttf", value_font.size - 1)
        _tracked(d, col_x0, y, label, label_font, SS_SKY + (255,), tracking=2)
        _tracked(d, col_x1, y, value, value_font, SS_OFFWHITE + (255,), tracking=1.5, align="right")
        _dotted(d, col_x0, col_x1, y + 22, SS_SKY + (120,))
    _tracked(d, col_x1, H - 24, "VANCOUVERSOUTHSIDERS.CA", _font("IBMPlexMono-Regular.ttf", 13),
             SS_SKY + (200,), tracking=4, align="right")

    img.alpha_composite(_grain((W, H)))
    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


async def render_banner(match: MatchState) -> bytes | None:
    """Download both crests and draw the banner. Returns None on any failure."""
    wc_home = _whitecaps_is_home(match)
    wc_logo = match.home_logo if wc_home else match.away_logo
    opp_logo = match.away_logo if wc_home else match.home_logo
    try:
        async with aiohttp.ClientSession(timeout=LOGO_TIMEOUT) as session:
            wc_raw, opp_raw = await asyncio.gather(_fetch(session, wc_logo), _fetch(session, opp_logo))
        return await asyncio.to_thread(compose, match, wc_raw, opp_raw)
    except Exception:  # noqa: BLE001 - a banner must never block the thread opener
        logger.warning("Match-day banner failed; posting without it", exc_info=True)
        return None
