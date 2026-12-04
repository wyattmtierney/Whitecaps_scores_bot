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

logger = logging.getLogger("whitecaps_bot.banner")

FONTS = Path(__file__).parent / "assets" / "fonts"
PT = ZoneInfo("America/Vancouver")

W, H = 1280, 720
BAND_Y = 590                  # Southsiders band along the bottom
NAVY = (0, 36, 93)            # Whitecaps navy #00245D
SKY = (157, 194, 234)         # Whitecaps light blue #9DC2EA
WHITE = (255, 255, 255)
FALLBACK_OPP = (58, 63, 71)
# Vancouver Southsiders brand.
SS_NAVY = (0x1A, 0x23, 0x40)
SS_SKY = (0x7A, 0xB3, 0xD4)
SS_GOLD = (0xB8, 0x98, 0x2A)
SS_OFFWHITE = (0xF5, 0xF5, 0xF0)
CREST = 210
HEADER = (0, 24, 66, 255)
FOOTER_BAND = (0, 17, 46, 255)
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


def opponent_color(primary: str, alternate: str, avoid_navy: bool = True) -> tuple[int, int, int]:
    """The opponent's colour: dark enough for white lines and text.

    ``avoid_navy`` skips colours close to Whitecaps navy, for layouts that
    put navy right beside the opponent (the lineup graphics). The banner's
    Whitecaps side is off-white, so it passes False and keeps a blue
    opponent's real colour."""
    for raw in (primary, alternate):
        rgb = _hex(raw)
        if rgb is None:
            continue
        if avoid_navy and _distance(rgb, NAVY) < 90:
            continue  # too close to our side, the split would disappear
        if _luma(rgb) > 0.6:
            # Very light colours (white, yellow) can't carry white text; darken.
            rgb = tuple(int(c * 0.55) for c in rgb)  # type: ignore[assignment]
        return rgb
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


def _crest(raw: bytes | None, label: str, ring: tuple[int, int, int]) -> Image.Image:
    """A crest on a white disc, or the team's initials if the PNG is missing."""
    size = CREST + 60
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((14, 22, size - 14, size - 6), fill=(0, 0, 0, 110))
    tile.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))
    d = ImageDraw.Draw(tile)
    d.ellipse((10, 10, size - 10, size - 10), fill=WHITE + (255,))
    d.ellipse((10, 10, size - 10, size - 10), outline=ring + (255,), width=6)

    logo = None
    if raw:
        try:
            logo = Image.open(io.BytesIO(raw)).convert("RGBA")
        except OSError:
            logo = None
    if logo is not None:
        logo.thumbnail((CREST - 40, CREST - 40), Image.LANCZOS)
        tile.alpha_composite(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    else:
        font = _font("Anton-Regular.ttf", 96)
        d.text((size / 2, size / 2), label, font=font, fill=ring + (255,), anchor="mm")
    return tile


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


def _stadium(size: tuple[int, int], color: tuple[int, int, int, int]) -> Image.Image:
    """Faint line drawing of a stadium bowl and pitch, like a broadcast graphic."""
    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = w / 2, h * 1.55            # the bowl's centre sits below the frame
    # Tiers of seating: concentric arcs.
    radii = [h * f for f in (0.95, 1.08, 1.2, 1.3, 1.42, 1.5)]
    for r in radii:
        d.arc((cx - r * 1.25, cy - r, cx + r * 1.25, cy + r), 180, 360, fill=color, width=3)
    # Aisles: radial lines between the inner and outer tier.
    import math
    for k in range(-16, 17):
        a = math.radians(270 + k * 5.4)
        r0, r1 = radii[0], radii[3]
        d.line((cx + math.cos(a) * r0 * 1.25, cy + math.sin(a) * r0,
                cx + math.cos(a) * r1 * 1.25, cy + math.sin(a) * r1), fill=color, width=2)
    # Roof truss: zigzag between the two outer arcs.
    ra, rb = radii[4], radii[5]
    for k in range(-30, 30):
        a1, a2 = math.radians(270 + k * 2.9), math.radians(270 + (k + 0.5) * 2.9)
        d.line((cx + math.cos(a1) * ra * 1.25, cy + math.sin(a1) * ra,
                cx + math.cos(a2) * rb * 1.25, cy + math.sin(a2) * rb), fill=color, width=3)
        a3 = math.radians(270 + (k + 1) * 2.9)
        d.line((cx + math.cos(a2) * rb * 1.25, cy + math.sin(a2) * rb,
                cx + math.cos(a3) * ra * 1.25, cy + math.sin(a3) * ra), fill=color, width=3)
    # Pitch in perspective along the bottom.
    top_y, bot_y = h * 0.62, h * 1.02
    tl, tr, bl, br = (w * 0.24, top_y), (w * 0.76, top_y), (w * 0.02, bot_y), (w * 0.98, bot_y)
    d.line((tl, tr, br, bl, tl), fill=color, width=3)
    d.line(((w * 0.5, top_y), (w * 0.5, bot_y)), fill=color, width=3)
    d.ellipse((w * 0.5 - 90, (top_y + bot_y) / 2 - 34, w * 0.5 + 90, (top_y + bot_y) / 2 + 34), outline=color, width=3)
    return layer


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


def compose(
    match: MatchState,
    wc_crest: bytes | None,
    opp_crest: bytes | None,
) -> bytes:
    """Draw the banner and return PNG bytes. Pure: no network.

    Broadcast-style split: Whitecaps crest on off-white at left, opponent
    crest on their colour at right, a steep diagonal between them and a faint
    stadium drawing behind both. Along the bottom, a Southsiders navy band
    with a gold rule carries the round, kickoff and venue.
    """
    wc_home = _whitecaps_is_home(match)
    opp_name = match.away_name if wc_home else match.home_name
    opp_rgb = opponent_color(
        match.away_color if wc_home else match.home_color,
        match.away_alt_color if wc_home else match.home_alt_color,
        avoid_navy=False,
    )

    art_h = BAND_Y
    img = Image.new("RGBA", (W, H), SS_OFFWHITE + (255,))

    # Right side: opponent colour, split on a steep diagonal (top right to
    # bottom left), as in TV match graphics.
    top_x, bottom_x = int(W * 0.64), int(W * 0.34)
    right_mask = Image.new("L", (W, art_h), 0)
    ImageDraw.Draw(right_mask).polygon([(top_x, 0), (W, 0), (W, art_h), (bottom_x, art_h)], fill=255)
    right = Image.new("RGBA", (W, art_h), opp_rgb + (255,))
    img.paste(right, (0, 0), right_mask)

    # Stadium line drawing: navy on the light side, white on the colour side.
    left_lines = _stadium((W, art_h), SS_NAVY + (46,))
    right_lines = _stadium((W, art_h), WHITE + (60,))
    left_mask = right_mask.point(lambda v: 255 - v)
    blank = Image.new("RGBA", (W, art_h), (0, 0, 0, 0))
    img.alpha_composite(Image.composite(left_lines, blank, left_mask))
    img.alpha_composite(Image.composite(right_lines, blank, right_mask))

    # Centre-spot mark where the diagonal crosses the middle.
    d = ImageDraw.Draw(img)
    mx, my = (top_x + bottom_x) // 2, art_h // 2
    d.ellipse((mx - 20, my - 20, mx + 20, my + 20), outline=(255, 255, 255, 230), width=3)
    d.line((mx, my - 34, mx, my + 34), fill=(255, 255, 255, 230), width=3)

    # Crests.
    crest_size = 330
    cy = art_h // 2 - 6
    opp_abbr = (match.away_abbr if wc_home else match.home_abbr) or _initials(opp_name)
    wc_tile = _crest_cutout(wc_crest, "VAN", SS_NAVY, crest_size)
    opp_tile = _crest_cutout(opp_crest, opp_abbr.upper()[:4], opp_rgb if _luma(opp_rgb) < 0.6 else SS_NAVY, crest_size)
    _place(img, wc_tile, int(W * 0.25), cy, glow=None)
    # A soft light halo keeps a dark crest readable on its own dark colour.
    _place(img, opp_tile, int(W * 0.76), cy, glow=(255, 255, 255, 70))

    # Southsiders band.
    d = ImageDraw.Draw(img)
    d.rectangle((0, BAND_Y, W, H), fill=SS_NAVY + (255,))
    d.rectangle((0, BAND_Y, W, BAND_Y + 6), fill=SS_GOLD + (255,))
    band_mid = (BAND_Y + 6 + H) / 2
    d.text((44, band_mid - 14), "Southsiders", font=_font("UnifrakturMaguntia.ttf", 60),
           fill=SS_OFFWHITE + (255,), anchor="lm")
    d.text((47, band_mid + 34), "SECTION 254  \u2022  SINCE 1999", font=_vfont("WorkSans.ttf", 16, "SemiBold"),
           fill=SS_SKY + (255,), anchor="lm")

    kicker = (match.headline or "Match Day").upper()
    if match.starts_at is not None:
        local = match.starts_at.astimezone(PT)
        when = f"{local.strftime('%a %b').upper()} {local.day}  \u2022  {local.strftime('%I:%M %p').lstrip('0')} PT"
    else:
        when = "KICKOFF TBC"
    if match.venue:
        when += f"  \u2022  {match.venue.upper()}"
    right_x = W - 44
    d.text((right_x, band_mid - 26), kicker, font=_vfont("WorkSans.ttf", 21, "Bold"), fill=SS_GOLD + (255,), anchor="rm")
    big = _vfont("BigShouldersDisplay.ttf", 54, "Bold")
    while big.getlength(when) > W - 420 and big.size > 34:
        big = _vfont("BigShouldersDisplay.ttf", big.size - 2, "Bold")
    d.text((right_x, band_mid + 20), when, font=big, fill=SS_OFFWHITE + (255,), anchor="rm")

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
