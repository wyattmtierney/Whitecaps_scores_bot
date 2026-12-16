"""Offline matchday artwork. Callers supply resolved data, never API credentials."""
from __future__ import annotations

import asyncio
import io
import logging
from functools import lru_cache
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import discord
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from whitecaps_bot.apifootball import MatchState, TeamLineup
from whitecaps_bot.lineup import Palette, WHITECAPS, arrange, display_names
from whitecaps_bot.competition import is_mls_cup
from whitecaps_bot.club_colours import team_colours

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
            # Cover the portrait card with a centre crop; do not stretch the stadium.
            mask = ImageOps.fit(source.convert("L"), size, method=Image.Resampling.LANCZOS)
        im.paste(SKY, (0, 0, *size), mask.point(lambda alpha: int(alpha * .20)))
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
        im.save(result, format="PNG", compress_level=3)
        return result.getvalue()


def _short_club(name):
    return {
        "Vancouver Whitecaps": "Whitecaps", "Vancouver Whitecaps FC": "Whitecaps",
        "San Jose Earthquakes": "San Jose", "Seattle Sounders FC": "Seattle",
        "Portland Timbers": "Portland", "Los Angeles Football Club": "LAFC",
    }.get(name, name)


def _art_teams(match):
    """The approved layouts are in Whitecaps-first order, including away matches."""
    home = "whitecaps" in match.home_name.lower() or match.home_name.lower() == "vancouver"
    opponent = match.away_name if home else match.home_name
    main, secondary = team_colours(
        opponent, match.away_color if home else match.home_color,
        match.away_alt_color if home else match.home_alt_color,
    )
    def colour(value, fallback):
        value = value.lstrip("#")
        return f"#{value}" if re.fullmatch(r"[0-9a-fA-F]{6}", value) else fallback
    if opponent == "San Jose Earthquakes":
        main, secondary = "0054b3", "000000"
    return home, _short_club(opponent), (colour(main, "#0054b3"), colour(secondary, "#090c17"))


def _mark(im, x, y, size):
    with Image.open(ASSETS / "southsiders-roundel.png") as source:
        badge = ImageOps.contain(source.convert("RGBA"), (size, size))
    im.paste(badge, (x, y), badge)


@lru_cache(maxsize=64)
def _heavy(size):
    font = ImageFont.truetype(str(ASSETS / "fonts" / SANS), size)
    font.set_variation_by_name("Black")
    return font


def _ink(d, box, text, *, face="heavy", align="left", colour=CREAM):
    """Fit actual glyph bounds inside the supplied rectangle."""
    x, y, w, h = box
    get_font = _heavy if face == "heavy" else lambda n: _font(face, n)
    if not text:
        return
    lo, hi = 1, max(12, h * 2)
    while hi > lo:
        size = (lo + hi + 1) // 2
        x0, y0, x1, y1 = d.textbbox((0, 0), text, font=get_font(size))
        if x1-x0 <= w and y1-y0 <= h:
            lo = size
        else:
            hi = size-1
    font = get_font(lo)
    x0, y0, x1, y1 = d.textbbox((0, 0), text, font=font)
    pad = (w - (x1 - x0)) / 2 if align == "center" else 0
    d.text((x+pad-x0, y+(h-(y1-y0))/2-y0), text, font=font, fill=colour)


def _duo(d, x, y, width, height, colours):
    mid = x + width // 2
    d.rectangle((x, y, mid - 1, y + height - 1), fill=colours[0])
    d.rectangle((mid, y, x + width - 1, y + height - 1), fill=colours[1])


ICE = "#f1faff"
CHAMPIONS_LABEL = "Whitecaps • MLS Cup Champions"
BLOCK = "Anton-Regular.ttf"


@lru_cache(maxsize=6)
def _plate(size, cup):
    """Cache only the static print layers. Each post draws on its own copy."""
    w, h = size
    if cup:
        with Image.open(ASSETS / "cup-terrace.jpg") as art:
            base = ImageOps.fit(art.convert("RGB"), size, method=Image.Resampling.LANCZOS)
        # Leave the roof and scarves bright around the live data.
        shade = Image.new("L", (1, h))
        shade.putdata([int(180 * max(0, min(1, (y-730)/180, (1100-y)/95)))
                       if y < 1180 else min(240, (y-1180)*2) for y in range(h)])
        base.paste("#061629", (0, 0, w, h), shade.resize(size))
        return base
    base = Image.new("RGB", size, NAVY)
    with Image.open(ASSETS / "bc-place-lines.png") as source:
        mask = ImageOps.fit(source.convert("L"), size, method=Image.Resampling.LANCZOS)
    # Keep the roof and terraces bright, with a quieter band behind the score.
    strength = Image.new("L", (1, h))
    strength.putdata([int(32 + 53 * (2*y/h-1)**2) for y in range(h)])
    mask = ImageChops.multiply(mask, strength.resize(size))
    base.paste(SKY, (0, 0, w, h), mask)
    d = ImageDraw.Draw(base)
    colour = SKY
    for x in range(0, w, 24):
        top = 0 if x % 48 else 12
        d.rectangle((x, top, x+23, top+11), fill=colour)
    return base


def _sheet(size, cup):
    im = _plate(size, cup).copy()
    return im, ImageDraw.Draw(im), SKY


def _title(im, box, value, cup):
    x, y, w, h = box
    mask = Image.new("L", (w, h))
    _ink(ImageDraw.Draw(mask), (0, 0, w, h), value, face=DISPLAY, align="center", colour=255)
    im.paste("#030818", (x+4, y+7, x+w+4, y+h+7), mask)
    im.paste(ICE if cup else CREAM, (x, y, x+w, y+h), mask)


def _cup_sheet():
    im, d, _ = _sheet((1080, 1350), True)
    d.ellipse((444, 55, 636, 247), fill=NAVY)
    _mark(im, 450, 61, 180)
    _text(d, (540, 1298), "VANCOUVER SOUTHSIDERS", 35, 900, MONO, ICE, "mm")
    return im, d


def _cup_matchday(opponent, home, stamp, venue):
    im, d = _cup_sheet()
    _title(im, (150, 343, 780, 104), "Match Day", True)
    _ink(d, (54, 456, 972, 244), "MLS CUP FINAL", face=BLOCK, align="center", colour=ICE)
    _cup_teams(d, opponent, 750)
    _text(d, (540, 784), "VS" if home else "AT", 42, 90, MONO, SKY, "mm")
    _ink(d, (110, 859, 860, 47), stamp, face=MONO, align="center", colour=ICE)
    _ink(d, (110, 932, 860, 39), venue.upper(), face=MONO, align="center", colour=SKY)
    return _png(im)


def _cup_teams(d, opponent, y):
    for x, name in [(60, "Whitecaps"), (600, opponent)]:
        _ink(d, (x, y, 420, 64), name.upper(), face=BLOCK, align="center", colour=ICE)


def _cup_score(match, opponent, title, phase, detail, scores, caption):
    im, d = _cup_sheet()
    champions = detail == CHAMPIONS_LABEL
    _text(d, (540, 351), f"MLS CUP FINAL   /   {phase}", 42, 936, MONO, SKY, "mm")
    _title(im, (54, 402, 972, 145), "Champions" if champions else title, True)
    if None in scores:
        label = "Score unavailable" if match.state == "post" else "Score updating"
        _text(d, (540, 683), label, 88, 914, anchor="mm")
    else:
        for x, value in zip((60, 600), scores):
            _ink(d, (x, 578, 420, 220), str(value), face=BLOCK, align="center", colour=ICE)
        d.rectangle((489, 677, 591, 696), fill=SKY)
    _cup_teams(d, opponent, 823)
    lines = [v for v in ("" if champions else detail, caption) if v]
    for i, line in enumerate(lines):
        _ink(d, (92, 924 + i*65, 896, 48 if i == 0 else 35), line.upper(),
             face=BLOCK if i == 0 else MONO, align="center", colour=ICE)
    return _png(im)


def _edition(match, cup):
    return "MLS CUP FINAL" if cup else (match.headline or match.stage or match.competition or "MATCHDAY").upper()


def matchday(match: MatchState) -> bytes:
    cup = is_mls_cup(match)
    home, opponent, colours = _art_teams(match)
    stamp = "KICKOFF TBD"
    if match.starts_at:
        local = match.starts_at.astimezone(PT)
        stamp = f"{local:%a %b} {local.day}   /   {local.strftime('%I:%M %p').lstrip('0')} PT".upper()
    if cup:
        return _cup_matchday(opponent, home, stamp, match.venue)
    im, d, accent = _sheet((1280, 720), cup)
    _mark(im, 78, 61, 80)
    _text(d, (180, 101), "VANCOUVER SOUTHSIDERS", 32, 496, MONO)
    _text(d, (1200, 101), _edition(match, cup), 38, 525, MONO, accent, "rm")
    _title(im, (80, 164, 1120, 211), "Match Day", cup)
    for x, team, pair in [(80, "Whitecaps", (SKY, CREAM)), (750, opponent, colours)]:
        _ink(d, (x, 415, 450, 78), team.upper(), face=BLOCK, align="center")
        _duo(d, x, 520, 450, 14, pair)
    _text(d, (640, 457), "VS" if home else "AT", 48, 110, MONO, accent, "mm")
    _text(d, (640, 615), "   /   ".join(filter(None, (stamp, match.venue.upper()))),
          44, 1110, MONO, CREAM, "mm")
    return _png(im)


def full_time(match: MatchState, verdict: str, sample: bool = False) -> bytes:
    label = re.sub(r" [0-9]+[–-][0-9]+$", "", verdict)
    if sample:
        label = "Sample result"
    elif is_mls_cup(match) and match.state == "post":
        result = ((match.home_shootout, match.away_shootout) if match.has_shootout
                  else (match.home_goals, match.away_goals))
        home, _, _ = _art_teams(match)
        if None not in result and result[0] != result[1] and (result[0] > result[1]) == home:
            label = CHAMPIONS_LABEL
    return score_card(match, "Full Time", label, (match.home_goals, match.away_goals))


def _lineup_luminance(rgb: tuple[int, int, int]) -> float:
    def linear(channel: int) -> float:
        srgb = channel / 255
        return srgb / 12.92 if srgb <= .04045 else ((srgb + .055) / 1.055) ** 2.4
    return sum(coef * linear(channel) for coef, channel in zip((.2126, .7152, .0722), rgb))


def _lineup_number_colour(rgb: tuple[int, int, int]) -> str:
    luminance = _lineup_luminance(rgb)
    return "#ffffff" if 1.05 / (luminance + .05) >= (luminance + .05) / .05 else "#000000"


def _lineup_on_navy(rgb: tuple[int, int, int], minimum: float) -> tuple[int, int, int]:
    background = _lineup_luminance((17, 23, 43))
    while (_lineup_luminance(rgb) + .05) / (background + .05) < minimum:
        rgb = tuple((3 * channel + 255) // 4 for channel in rgb)
    return rgb


def _lineup_text_accent(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    # Brighten only the text accent, not the official club strip.
    return _lineup_on_navy(rgb, 4.5)


def lineup_club_palette(primary: str, secondary: str) -> Palette:
    """Use exact club colours on large swatches; adjust only small visible roles."""
    def parse(value):
        value = value.lstrip("#")
        return tuple(bytes.fromhex(value)) if re.fullmatch(r"[0-9A-Fa-f]{6}", value) else None

    primary_rgb, secondary_rgb = parse(primary), parse(secondary)
    base = primary_rgb or secondary_rgb or (165, 170, 180)
    trim = secondary_rgb or (243, 241, 235)
    accent = max((base, trim), key=lambda rgb: max(rgb) - min(rgb))
    # On a dark shirt disc, lift the outline so it separates from the pitch.
    ring = trim
    if (_lineup_luminance(base) + .05) / (_lineup_luminance((17, 23, 43)) + .05) < 3:
        ring = _lineup_on_navy(trim if trim != base else accent, 3)
    number = tuple(bytes.fromhex(_lineup_number_colour(base)[1:]))
    return Palette(accent=accent, bar=(base, trim), disc=base, number=number, ring=ring)


def starting_xi(lineup: TeamLineup, palette: Palette = WHITECAPS, match: MatchState | None = None) -> bytes:
    cup = is_mls_cup(match)
    im, d, _ = _sheet((1080, 1350), cup)
    if cup:
        im = Image.blend(im, Image.new("RGB", im.size, NAVY), .69)
        d = ImageDraw.Draw(im)
    accent = _lineup_text_accent(palette.accent)
    number = _lineup_number_colour(palette.disc)
    _duo(d, 0, 0, 1080, 24, palette.bar)
    _text(d, (64, 84), lineup.team_name.upper(), 35, 952, MONO, accent)
    d.line((64, 240, 1016, 240), fill=accent, width=3)
    _title(im, (64, 127, 515, 100), "Starting XI", cup)
    if cup:
        _text(d, (1016, 178), "MLS CUP FINAL", 41, 410, MONO, ICE, "rm")
    formation = lineup.formation.strip()
    parts = formation.split("-")
    valid = all(p.isascii() and p.isdigit() and 0 < int(p) <= 10 for p in parts)
    if valid and sum(map(int, parts)) == 10 and len(parts) > 1:
        _text(d, (1016, 273), formation, 34, 220, MONO, accent, "rm")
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
                d.ellipse((x-30, y-30, x+30, y+30), fill=palette.disc, outline=palette.ring, width=5)
                _text(d, (x, y), player.jersey or "?", 32, 48, SANS, number, "mm")
                label = names.get(player.name) or player.name
                half_label = min(cell/2-4, d.textlength(label, font=_font(SANS, 38))/2+8)
                d.rounded_rectangle((x-half_label, y+35, x+half_label, y+79), radius=6, fill=NAVY)
                _text(d, (x, y+57), label, 38, cell-18, SANS, CREAM, "mm")
    else:
        _text(d, (64, 275), "FORMATION NOT AVAILABLE", 28, 952, MONO, accent)
        for index, player in enumerate(lineup.starters):
            y = 350 + index * 81
            _text(d, (64, y), player.jersey or "?", 38, 70, MONO, accent)
            _text(d, (152, y), player.name, 43, 864)
            d.line((64, y+34, 1016, y+34), fill=RULE, width=2)
    _footer(im, d)
    return _png(im)


def knockout_phase(match):
    if match.has_shootout:
        return "Penalties"
    elif match.short_status in {"ET", "AET"} or re.search(r"extra time|\bA?ET\b", match.long_status, re.I):
        return "Extra Time"
    return ""


def score_card(match: MatchState, title: str, detail: str, score, minute=None, note="") -> bytes:
    cup = is_mls_cup(match)
    home, opponent, colours = _art_teams(match)
    phase = "RESULT" if match.state == "post" else "LIVE"
    knockout = knockout_phase(match)
    if knockout and knockout != title:
        phase = knockout.upper()
    if minute is not None and not match.has_shootout:
        phase += f"  /  {minute}′"
    if not detail and title in {"Kickoff", "Half Time", "Score Update", "Extra Time", "Penalties"}:
        detail = match.venue
    scores = score if score is not None else (None, None)
    if not home:
        scores = scores[::-1]
    pens = (match.home_shootout, match.away_shootout)
    if None not in pens:
        left, right = pens if home else pens[::-1]
        note = f"PENALTIES  {left}–{right}"
    caption = note or ("" if detail == match.venue else match.venue.upper())
    if cup:
        return _cup_score(match, opponent, title, phase, detail, scores, caption)
    im, d, accent = _sheet((1080, 1350), cup)
    _text(d, (80, 98), _edition(match, cup), 39, 510, MONO, accent)
    _text(d, (1000, 98), phase, 39, 392, MONO, accent, "rm")
    d.line((80, 153, 1000, 153), fill=accent, width=3)
    _title(im, (76, 190, 928, 200), title, cup)
    _ink(d, (78, 433, 924, 66), detail.upper(), face=BLOCK, align="center", colour=accent)
    if None in scores:
        label = "Score unavailable" if match.state == "post" else "Score updating"
        _text(d, (540, 705), label, 88, 914, anchor="mm")
    else:
        for x, value in zip((80, 590), scores):
            _ink(d, (x, 547, 410, 315), str(value), face=BLOCK, align="center")
        d.rectangle((486, 692, 594, 716), fill=accent)
    for x, team, pair in [(80, "Whitecaps", (SKY, CREAM)), (590, opponent, colours)]:
        _ink(d, (x, 910, 410, 55), team.upper(), face=BLOCK, align="center")
        _duo(d, x, 997, 410, 16, pair)
    _ink(d, (80, 1080, 920, 43), caption, face=MONO, align="center", colour=accent)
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
