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
from whitecaps_bot.design import theme_for, GOLD as CUP_GOLD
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
        im.save(result, format="PNG")
        return result.getvalue()


def _approved_canvas(filename):
    with Image.open(ASSETS / filename) as source:
        im = source.convert("RGB")
    return im, ImageDraw.Draw(im)


def _short_club(name):
    return {
        "Vancouver Whitecaps": "Whitecaps", "Vancouver Whitecaps FC": "Whitecaps",
        "San Jose Earthquakes": "San Jose", "Seattle Sounders FC": "Seattle",
        "Portland Timbers": "Portland", "Los Angeles Football Club": "LAFC",
    }.get(name, name)


def _art_teams(match):
    """The approved layouts are in Whitecaps-first order, including away matches."""
    home = "whitecaps" in match.home_name.lower()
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
    """Fit actual glyph bounds into the same slots as the approved mockups."""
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


def _matchup(d, opponent, separator):
    # Optically smaller “vs/at”, as in the approved matchup lockup.
    sizes = (70, 39, 70)
    words = ("Whitecaps", separator, opponent)
    for scale in range(100, 33, -2):
        fonts = [_heavy(max(10, size * scale // 100)) for size in sizes]
        lengths = [d.textlength(w, font=f) for w, f in zip(words, fonts)]
        if sum(lengths) + 32 <= 735:
            x = 42
            for word, font, length in zip(words, fonts, lengths):
                d.text((x, 385), word, font=font, fill=CREAM, anchor="ls")
                x += length + 16
            return
    _ink(d, (42, 331, 735, 69), " ".join(words))


def _duo(d, x, y, width, height, colours):
    mid = x + width // 2
    d.rectangle((x, y, mid - 1, y + height - 1), fill=colours[0])
    d.rectangle((mid, y, x + width - 1, y + height - 1), fill=colours[1])


# Median gold on the trophy handles in MLS's 2026 artwork. See README.



def _cup_mark(im, x, y, width):
    """Screen the official black-backed lockup onto the existing navy artwork."""
    with Image.open(ASSETS / "mls-cup.png") as source:
        mark = ImageOps.contain(source.convert("RGB"), (width, width), Image.Resampling.LANCZOS)
    area = (x, y, x + mark.width, y + mark.height)
    im.paste(ImageChops.screen(im.crop(area), mark), area)


def knockout_phase(match):
    if match.has_shootout:
        return "Penalties"
    if match.short_status in {"ET", "AET"} or re.search(r"extra time|\bA?ET\b", match.long_status, re.I):
        return "Extra Time"
    return ""


def matchday(match: MatchState) -> bytes:
    im, d = _approved_canvas("approved-matchday.jpg")
    home, opponent, colours = _art_teams(match)
    # Leave the mockup's original blackletter and stadium art baked into the
    # plate. Only event data (and the club accents) changes.
    if theme_for(match).is_cup:
        _cup_mark(im, 844, 65, 375)
        _ink(d, (49, 60, 745, 28), " ".join("MLS CUP FINAL"), face=MONO, colour=CUP_GOLD)
        d.line((44, 464, 778, 464), fill=CUP_GOLD, width=5)
    else:
        _ink(d, (49, 70, 745, 18), " ".join((match.headline or "MATCHDAY").upper()), face=MONO)
    _matchup(d, opponent, "vs" if home else "at")
    _duo(d, 44, 410, 366, 14, ("#82bfed", CREAM))
    _duo(d, 467, 410, 310, 14, colours)
    if match.starts_at:
        local = match.starts_at.astimezone(PT)
        stamp = f"{local.strftime('%I:%M %p').lstrip('0')} PT"
        _ink(d, (44, 492, 560, 78), stamp)
        date = f"{local:%a %b} {local.day}".upper()
        location = f"{date}  /  {match.venue.upper()}" if match.venue else date
    else:
        _ink(d, (44, 492, 670, 78), "Kickoff TBD")
        location = match.venue.upper()
    _ink(d, (49, 587, 760, 26), location, face=MONO)
    _mark(im, 44, 631, 61)
    return _png(im)


def full_time(match: MatchState, verdict: str, sample: bool = False) -> bytes:
    im, d = _approved_canvas("approved-fulltime.jpg")
    home, opponent, colours = _art_teams(match)
    scores = (match.home_goals, match.away_goals) if home else (match.away_goals, match.home_goals)
    # The original design has a separate header, outcome line and score.
    label = re.sub(r" [0-9]+[–-][0-9]+$", "", verdict)
    cup = theme_for(match).is_cup
    if cup:
        _cup_mark(im, 688, 1200, 325)
        result = ((match.home_shootout, match.away_shootout) if match.has_shootout
                  else (match.home_goals, match.away_goals))
        if (match.state == "post" and None not in result and result[0] != result[1]
                and (result[0] > result[1]) == home):
            label = "MLS Cup Champions"
    _ink(d, (95, 330, 890, 57), "SAMPLE RESULT" if sample else label.upper(),
         align="center", colour=CUP_GOLD if cup else CREAM)
    if None not in scores:
        _ink(d, (105, 439, 362, 319), str(scores[0]), align="center")
        d.rectangle((478, 584, 602, 600), fill=CREAM)
        _ink(d, (613, 439, 362, 319), str(scores[1]), align="center")
    else:
        _ink(d, (90, 464, 900, 265), "Score unavailable", align="center")
    _ink(d, (84, 794, 409, 51), "Whitecaps", face=SANS, align="center")
    _ink(d, (587, 794, 409, 51), opponent, face=SANS, align="center")
    _duo(d, 88, 874, 405, 17, ("#9bc6e8", CREAM))
    _duo(d, 589, 874, 405, 17, colours)
    competition = "MLS CUP FINAL" if cup else match.headline or "MATCH RESULT"
    _ink(d, (90, 958, 900, 26), " ".join(competition.upper()), face=MONO, align="center",
         colour=CUP_GOLD if cup else CREAM)
    _ink(d, (90, 1018, 900, 23), " ".join(match.venue.upper()), face=MONO, align="center")
    penalties = (match.home_shootout, match.away_shootout) if home else (match.away_shootout, match.home_shootout)
    if None not in penalties and penalties[0] != penalties[1]:
        _ink(d, (90, 1062, 900, 24), f"PENALTIES  {penalties[0]}–{penalties[1]}", face=MONO, align="center")
    _mark(im, 60, 1210, 92)
    return _png(im)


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
    im, d = _canvas((1080, 1350))
    accent = _lineup_text_accent(palette.accent)
    number = _lineup_number_colour(palette.disc)
    _duo(d, 0, 0, 1080, 18, palette.bar)
    _text(d, (64, 84), lineup.team_name.upper(), 35, 952, MONO, accent)
    d.line((64, 240, 1016, 240), fill=accent, width=3)
    _text(d, (64, 181), "Starting XI", 121, 952, DISPLAY)
    if theme_for(match).is_cup:
        _cup_mark(im, 734, 137, 282)
        d.line((64, 240, 1016, 240), fill=CUP_GOLD, width=4)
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


def score_card(match: MatchState, title: str, detail: str, score, minute=None, note="") -> bytes:
    im, d = _canvas((1080, 1350), stadium=True)
    kicker = "MATCHDAY / RESULT" if match.state == "post" else "MATCHDAY / LIVE"
    cup = theme_for(match).is_cup
    accent = CUP_GOLD if cup else SKY
    if cup:
        phase = knockout_phase(match) or ("RESULT" if match.state == "post" else "LIVE")
        kicker = f"MLS CUP FINAL / {phase.upper()}"
        d.rectangle((0, 0, 1080, 10), fill=accent)
        _cup_mark(im, 745, 56, 280)
        if None not in (match.home_shootout, match.away_shootout):
            note = f"PENALTIES  {match.home_shootout}–{match.away_shootout}"
    if minute is not None and not (cup and match.has_shootout):
        kicker += f"   /   {minute}′"
    _text(d, (64, 84), kicker, 34, 655 if cup else 952, MONO, accent)
    _text(d, (64, 204), title, 136, 665 if cup else 952, DISPLAY)
    d.line((64, 312, 1016, 312), fill=accent, width=3)
    if detail:
        _text(d, (64, 401), detail, 61, 952)
    home, away = score if score is not None else (None, None)
    if home is not None and away is not None:
        _text(d, (290, 669), str(home), 254, 395, anchor="mm")
        _text(d, (540, 669), "–", 96, 95, color=accent, anchor="mm")
        _text(d, (790, 669), str(away), 254, 395, anchor="mm")
    else:
        _text(d, (540, 669), "Score unavailable" if match.state == "post" else "Score updating",
              73, 952, anchor="mm")
    _text(d, (290, 883), match.home_name, 49, 426, anchor="mm")
    _text(d, (790, 883), match.away_name, 49, 426, anchor="mm")
    d.line((77, 953, 503, 953), fill=accent, width=5)
    d.line((577, 953, 1003, 953), fill=accent, width=5)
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
