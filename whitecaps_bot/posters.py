"""Offline matchday artwork. Callers supply resolved data, never API credentials."""
from __future__ import annotations

import asyncio
import io
import logging
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

from whitecaps_bot.apifootball import MatchState, TeamLineup
from whitecaps_bot.lineup import arrange, display_names

ASSETS = Path(__file__).parent / "assets"
NAVY, CREAM, SKY, RULE = "#11172b", "#f5ead2", "#acd3f4", "#677e9c"
SANS, DISPLAY, MONO = "WorkSans.ttf", "UnifrakturMaguntia.ttf", "IBMPlexMono-Medium.ttf"
PT = ZoneInfo("America/Vancouver")
logger = logging.getLogger(__name__)


@lru_cache(maxsize=96)
def _font(face, size):
    font = ImageFont.truetype(str(ASSETS / "fonts" / face), size)
    if face == SANS:
        font.set_variation_by_name("Bold")
    return font


def _text(draw, xy, value, size, width, face=SANS, color=CREAM, anchor="lm"):
    while size > 18 and draw.textlength(value, font=_font(face, size)) > width:
        size -= 2
    # Bound extreme provider inputs without drawing over neighbouring columns.
    while value and draw.textlength(value, font=_font(face, size)) > width:
        value = value[:-2].rstrip("…") + "…" if len(value) > 2 else ""
    draw.text(xy, value, font=_font(face, size), fill=color, anchor=anchor)


def _canvas(size, stadium=False):
    im = Image.new("RGB", size, NAVY)
    if stadium:
        with Image.open(ASSETS / "bc-place-lines.png") as source:
            mask = ImageOps.contain(source.convert("L"), (size[0], int(size[1] * .72)))
        outline = Image.new("RGBA", mask.size, SKY)
        outline.putalpha(mask.point(lambda alpha: int(alpha * .25)))
        im.paste(outline, (size[0] - outline.width, size[1] - outline.height), outline)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, size[0], 10), fill=SKY)
    return im, d


def _footer(im, d):
    w, h = im.size
    d.line((64, h - 92, w - 64, h - 92), fill=RULE, width=2)
    with Image.open(ASSETS / "southsiders-roundel.png") as source:
        badge = ImageOps.contain(source.convert("RGBA"), (52, 52))
    im.paste(badge, (64, h - 74), badge)
    _text(d, (132, h - 47), "VANCOUVER SOUTHSIDERS", 25, w - 198, MONO)


def _png(im):
    with io.BytesIO() as result:
        im.save(result, format="PNG")
        return result.getvalue()


def matchday(match: MatchState) -> bytes:
    im, d = _canvas((1280, 720), stadium="whitecaps" in match.home_name.lower())
    _text(d, (64, 68), (match.headline or "VANCOUVER SOUTHSIDERS").upper(), 31, 1152, MONO, SKY)
    _text(d, (64, 163), "Matchday", 119, 1152, DISPLAY)
    d.line((64, 239, 1216, 239), fill=SKY, width=3)
    _text(d, (64, 309), match.home_name, 71, 1152)
    _text(d, (64, 396), f"vs {match.away_name}", 63, 1152)
    if match.starts_at:
        local = match.starts_at.astimezone(PT)
        stamp = f"{local:%a %b} {local.day}  /  {local.strftime('%I:%M %p').lstrip('0')} PT"
        _text(d, (64, 501), stamp, 41, 1152, SANS, SKY)
    if match.venue:
        _text(d, (64, 565), match.venue, 31, 1152, MONO)
    _footer(im, d)
    return _png(im)


def starting_xi(lineup: TeamLineup) -> bytes:
    im, d = _canvas((1080, 1350))
    _text(d, (64, 84), lineup.team_name.upper(), 35, 952, MONO, SKY)
    _text(d, (64, 181), "Starting XI", 121, 952, DISPLAY)
    formation = lineup.formation.strip()
    parts = formation.split("-")
    valid = all(p.isascii() and p.isdigit() and 0 < int(p) <= 10 for p in parts)
    if valid and sum(map(int, parts)) == 10 and len(parts) > 1:
        _text(d, (1016, 266), formation, 34, 220, MONO, SKY, "rm")
        d.rectangle((64, 325, 1016, 1197), outline=RULE, width=3)
        d.line((64, 761, 1016, 761), fill=RULE, width=3)
        d.ellipse((475, 696, 605, 826), outline=RULE, width=3)
        d.rectangle((310, 325, 770, 451), outline=RULE, width=3)
        d.rectangle((310, 1071, 770, 1197), outline=RULE, width=3)
        for y in (413, 761, 1109):
            d.ellipse((536, y-4, 544, y+4), fill=RULE)
        groups = list(reversed(arrange(lineup)))
        names = display_names(list(lineup.starters))
        for index, row in enumerate(groups):
            y = 375 + index * 730 / max(1, len(groups) - 1)
            cell = 952 / len(row)
            for col, player in enumerate(row):
                x = 64 + (col + .5) * cell
                d.ellipse((x-28, y-28, x+28, y+28), fill=SKY)
                _text(d, (x, y), player.jersey or "?", 32, 48, SANS, NAVY, "mm")
                label = names.get(player.name) or player.name
                half_label = min(cell/2-4, d.textlength(label, font=_font(SANS, 38))/2+8)
                d.rounded_rectangle((x-half_label, y+35, x+half_label, y+79), radius=6, fill=NAVY)
                _text(d, (x, y+57), label, 38, cell-18, SANS, CREAM, "mm")
    else:
        _text(d, (64, 275), "FORMATION NOT AVAILABLE", 28, 952, MONO, SKY)
        for index, player in enumerate(lineup.starters):
            y = 350 + index * 81
            _text(d, (64, y), player.jersey or "?", 38, 70, MONO, SKY)
            _text(d, (152, y), player.name, 43, 864)
            d.line((64, y+34, 1016, y+34), fill=RULE, width=2)
    _footer(im, d)
    return _png(im)


def score_card(match: MatchState, title: str, detail: str, score, minute=None, note="") -> bytes:
    im, d = _canvas((1080, 1350), stadium=True)
    kicker = "MATCHDAY / RESULT" if match.state == "post" else "MATCHDAY / LIVE"
    if minute is not None:
        kicker += f"   /   {minute}′"
    _text(d, (64, 84), kicker, 34, 952, MONO, SKY)
    _text(d, (64, 204), title, 136, 952, DISPLAY)
    d.line((64, 312, 1016, 312), fill=SKY, width=3)
    if detail:
        _text(d, (64, 401), detail, 61, 952)
    home, away = score if score is not None else (None, None)
    if home is not None and away is not None:
        _text(d, (290, 669), str(home), 254, 395, anchor="mm")
        _text(d, (540, 669), "–", 96, 95, color=SKY, anchor="mm")
        _text(d, (790, 669), str(away), 254, 395, anchor="mm")
    else:
        _text(d, (540, 669), "Score unavailable" if match.state == "post" else "Score updating",
              73, 952, anchor="mm")
    _text(d, (290, 883), match.home_name, 49, 426, anchor="mm")
    _text(d, (790, 883), match.away_name, 49, 426, anchor="mm")
    d.line((77, 953, 503, 953), fill=SKY, width=5)
    d.line((577, 953, 1003, 953), fill=SKY, width=5)
    if note:
        _text(d, (64, 1066), note, 38, 952, MONO)
    _footer(im, d)
    return _png(im)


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
