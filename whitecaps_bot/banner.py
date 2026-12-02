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

W, H = 1200, 600
NAVY = (0, 36, 93)            # Whitecaps navy #00245D
SKY = (157, 194, 234)         # Whitecaps light blue #9DC2EA
WHITE = (255, 255, 255)
FALLBACK_OPP = (58, 63, 71)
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


def opponent_color(primary: str, alternate: str) -> tuple[int, int, int]:
    """The opponent's colour for their half: readable under white text and
    clearly different from Whitecaps navy."""
    for raw in (primary, alternate):
        rgb = _hex(raw)
        if rgb is None:
            continue
        if _distance(rgb, NAVY) < 90:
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


def compose(
    match: MatchState,
    wc_crest: bytes | None,
    opp_crest: bytes | None,
) -> bytes:
    """Draw the banner and return PNG bytes. Pure: no network."""
    wc_home = _whitecaps_is_home(match)
    opp_name = match.away_name if wc_home else match.home_name
    opp_rgb = opponent_color(
        match.away_color if wc_home else match.home_color,
        match.away_alt_color if wc_home else match.home_alt_color,
    )

    img = Image.new("RGBA", (W, H), NAVY + (255,))
    d = ImageDraw.Draw(img)

    # Middle band: navy left, opponent right, split on a diagonal with a
    # light-blue seam. Header and kickoff sit on solid strips above and below
    # so the seam never runs through text.
    top_h, bottom_y = 92, 412
    mid = W // 2
    slant = 70
    d.polygon([(mid + slant, top_h), (W, top_h), (W, bottom_y), (mid - slant, bottom_y)], fill=opp_rgb + (255,))
    d.line([(mid + slant, top_h), (mid - slant, bottom_y)], fill=SKY + (255,), width=10)
    d.rectangle((0, 0, W, top_h), fill=HEADER)
    d.rectangle((0, bottom_y, W, H), fill=FOOTER_BAND)
    d.rectangle((0, top_h - 4, W, top_h), fill=SKY + (255,))
    d.rectangle((0, bottom_y, W, bottom_y + 4), fill=SKY + (255,))

    # Round name across the top.
    headline = (match.headline or "MLS Match Day").upper()
    d.text((W / 2, top_h / 2 - 2), headline, font=_font("DMSans.ttf", 30, weight=700), fill=SKY + (255,), anchor="mm")

    # Crests, centred in each half of the middle band.
    cy = (top_h + bottom_y) // 2
    wc_tile = _crest(wc_crest, "VAN", NAVY)
    opp_abbr = (match.away_abbr if wc_home else match.home_abbr) or _initials(opp_name)
    opp_tile = _crest(opp_crest, opp_abbr.upper()[:4], opp_rgb if _luma(opp_rgb) < 0.6 else NAVY)
    img.alpha_composite(wc_tile, (mid // 2 - wc_tile.width // 2 - 30, cy - wc_tile.height // 2))
    img.alpha_composite(opp_tile, (mid + mid // 2 - opp_tile.width // 2 + 30, cy - opp_tile.height // 2))

    # "VS" (home) or "AT" (away) in a badge on the seam.
    d = ImageDraw.Draw(img)
    r = 64
    d.ellipse((mid - r, cy - r, mid + r, cy + r), fill=NAVY + (255,), outline=SKY + (255,), width=6)
    d.text((mid, cy - 2), "VS" if wc_home else "AT", font=_font("Anton-Regular.ttf", 58), fill=WHITE + (255,), anchor="mm")

    # Kickoff, big, and venue under it.
    if match.starts_at is not None:
        local = match.starts_at.astimezone(PT)
        hour = local.strftime("%I").lstrip("0")
        when = f"{local.strftime('%a %b').upper()} {local.day}  \u2022  {hour}:{local.strftime('%M %p')} PT"
    else:
        when = "KICKOFF TBC"
    d.text((W / 2, 488), when, font=_font("Anton-Regular.ttf", 70), fill=WHITE + (255,), anchor="mm")
    if match.venue:
        d.text((W / 2, 556), match.venue, font=_font("DMSans.ttf", 28, weight=500),
               fill=(205, 220, 240, 255), anchor="mm")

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
