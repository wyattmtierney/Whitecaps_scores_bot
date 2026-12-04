"""Starting XI graphic: the Whitecaps lineup laid out on a pitch.

Built from ESPN's roster data, so it doesn't depend on the club's social
posts. Players are placed by formation row (keeper at the bottom, forwards at
the top) and ordered left to right by ESPN's position codes (LB, CD-L, CD-R,
RB...). ESPN's codes don't pin every player exactly, so treat the layout as a
team sheet, not a tactics board.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter

from whitecaps_bot.apifootball import LineupPlayer, MatchState, TeamLineup
from whitecaps_bot.banner import (
    ROUNDEL,
    SS_INK,
    SS_NAVY,
    SS_OFFWHITE,
    SS_SKY,
    WHITE,
    _dotted,
    _font,
    _grain,
    _hex,
    _luma,
    _tracked,
    _tracked_width,
    _vfont,
)

PT = ZoneInfo("America/Vancouver")
W, H = 1080, 1350                       # 4:5, sized for phones
HEADER_H = 250
FOOTER_Y = 1236
PITCH = (56, HEADER_H + 22, W - 56, FOOTER_Y - 24)   # left, top, right, bottom
PITCH_FILL = (0x22, 0x23, 0x49)         # a step lighter than the poster navy
PITCH_STRIPE = (0x25, 0x27, 0x4E)
_SHORT = {
    "Vancouver Whitecaps": "Whitecaps", "San Jose Earthquakes": "San Jose",
    "Seattle Sounders FC": "Seattle", "Real Salt Lake": "RSL",
}


@dataclass(frozen=True)
class Palette:
    """A team's colours on the shared Southsiders navy."""
    accent: tuple[int, int, int]                 # team name, readable on navy
    bar: tuple[tuple[int, int, int], ...]        # the two-tone team-colour bar
    disc: tuple[int, int, int]                   # outfield marker fill
    number: tuple[int, int, int]                 # shirt number on that fill
    ring: tuple[int, int, int]                   # marker outline


# Whitecaps: off-white discs, light-blue rings. Opponents get discs in their
# own colour (palette_for), so the two lineups can't be mistaken.
WHITECAPS = Palette(accent=SS_SKY, bar=(SS_SKY, WHITE), disc=SS_OFFWHITE, number=SS_INK, ring=SS_SKY)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def palette_for(color: tuple[int, int, int], alternate: str = "") -> Palette:
    """Accents from a team's colours, lifted until they read on navy."""
    accent = color
    for _ in range(6):
        if _luma(accent) >= 0.32:
            break
        accent = _mix(accent, WHITE, 0.25)
    alt = _hex(alternate)
    # A second colour too dark to see on navy (black, deep navy) becomes white.
    second = alt if alt and alt != color and _luma(alt) >= 0.12 else WHITE
    # Discs in the team's own colour. Very dark colours are lifted a little so
    # the disc still separates from the navy pitch; the ring does the rest.
    disc = color if _luma(color) >= 0.08 else _mix(color, WHITE, 0.2)
    number = WHITE if _luma(disc) < 0.55 else SS_INK
    return Palette(accent=accent, bar=(color, second), disc=disc, number=number, ring=second)


# ── Arranging players ───────────────────────────────────────────────────────

def _group(position: str) -> int:
    """0 keeper, 1 defence, 2 midfield, 3 attack."""
    p = position.upper()
    if p.startswith("G"):
        return 0
    # Midfield first: "DM" starts with "D" but is a midfielder.
    if p.startswith(("DM", "CM", "AM", "LM", "RM", "M")):
        return 2
    if p.startswith(("CD", "CB", "D", "LB", "RB", "SW", "LWB", "RWB")):
        return 1
    if p.startswith(("F", "CF", "ST", "S-", "LW", "RW")) or p == "S":
        return 3
    return 2


def _depth(position: str) -> int:
    """Order inside a group from deepest to most advanced (DM, CM, AM...)."""
    p = position.upper()
    if p.startswith(("DM", "LWB", "RWB")):
        return 0
    if p.startswith(("AM", "LW", "RW")):
        return 2
    return 1


def _side(position: str) -> int:
    """Left-to-right order inside a row: -2 wide left ... +2 wide right."""
    p = position.upper()
    if p in ("LB", "LWB", "LM", "LW"):
        return -2
    if p in ("RB", "RWB", "RM", "RW"):
        return 2
    if p.endswith("-L"):
        return -1
    if p.endswith("-R"):
        return 1
    return 0


def _formation_rows(formation: str, outfield: int) -> list[int] | None:
    parts = [int(n) for n in re.findall(r"\d", formation or "")]
    if parts and sum(parts) == outfield and all(n > 0 for n in parts):
        return parts
    return None


def arrange(lineup: TeamLineup) -> list[list[LineupPlayer]]:
    """Rows from the keeper up, each ordered left to right."""
    players = list(lineup.starters)
    keepers = [p for p in players if _group(p.position) == 0]
    if not keepers and players:
        # No position codes: ESPN's formation place 1 is the keeper.
        keepers = [min(players, key=lambda p: p.formation_place or 99)]
    keeper = keepers[0] if keepers else None
    outfield = [p for p in players if p is not keeper]
    outfield.sort(key=lambda p: (_group(p.position), _depth(p.position), p.formation_place or 99))

    sizes = _formation_rows(lineup.formation, len(outfield))
    rows: list[list[LineupPlayer]] = []
    if sizes:
        i = 0
        for n in sizes:
            rows.append(outfield[i:i + n])
            i += n
    else:
        for g in (1, 2, 3):
            row = [p for p in outfield if _group(p.position) == g]
            if row:
                rows.append(row)
    rows = [sorted(r, key=lambda p: (_side(p.position), p.formation_place or 99)) for r in rows]
    return ([[keeper]] if keeper else []) + rows


def display_names(players: list[LineupPlayer]) -> dict[str, str]:
    """Surname for each player, or ESPN's short name where surnames clash."""
    def surname(p: LineupPlayer) -> str:
        words = [w for w in p.name.split() if w.rstrip(".").lower() not in ("jr", "sr", "ii", "iii")]
        return words[-1] if words else p.name

    counts: dict[str, int] = {}
    for p in players:
        counts[surname(p)] = counts.get(surname(p), 0) + 1
    return {p.name: (surname(p) if counts[surname(p)] == 1 else p.short_name) for p in players}


# ── Drawing ─────────────────────────────────────────────────────────────────

def _pitch(img: Image.Image) -> None:
    left, top, right, bottom = PITCH
    d = ImageDraw.Draw(img)
    d.rectangle(PITCH, fill=PITCH_FILL)
    stripe_h = (bottom - top) / 10
    for i in range(0, 10, 2):
        y0 = top + i * stripe_h
        d.rectangle((left, y0, right, y0 + stripe_h), fill=PITCH_STRIPE)
    line = SS_SKY + (110,)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    w = 3
    ld.rectangle(PITCH, outline=line, width=w)
    mid_y, cx = (top + bottom) / 2, (left + right) / 2
    ld.line((left, mid_y, right, mid_y), fill=line, width=w)
    ld.ellipse((cx - 105, mid_y - 105, cx + 105, mid_y + 105), outline=line, width=w)
    for y_edge, sign in ((bottom, -1), (top, 1)):
        for bw, bh in ((520, 165), (240, 60)):
            y_far = y_edge + sign * bh
            ld.rectangle((cx - bw / 2, min(y_edge, y_far), cx + bw / 2, max(y_edge, y_far)), outline=line, width=w)
    img.alpha_composite(layer)


def _readable_on(color: tuple[int, int, int]) -> tuple[int, int, int]:
    return WHITE if _luma(color) < 0.55 else SS_INK


def _marker(img: Image.Image, x: float, y: float, number: str, name: str, keeper: bool, pal: Palette) -> None:
    r = 42
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((x - r + 2, y - r + 7, x + r + 2, y + r + 7), fill=(0, 0, 0, 130))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(6)))
    d = ImageDraw.Draw(img)
    # Keepers swap disc and ring colours so they stand out from their team.
    fill, ring, ink = (pal.ring, pal.disc, _readable_on(pal.ring)) if keeper else (pal.disc, pal.ring, pal.number)
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill + (255,), outline=ring + (255,), width=5)
    d.text((x, y + 1), number or "\u2013", font=_font("IBMPlexMono-Medium.ttf", 36), fill=ink + (255,), anchor="mm")

    font = _vfont("WorkSans.ttf", 22, "SemiBold")
    label = name.upper()
    tracking = 1.5
    while _tracked_width(label, font, tracking) > 200 and len(label) > 4:
        label = label[:-2] + "\u2026"
    tw = _tracked_width(label, font, tracking)
    d.rounded_rectangle((x - tw / 2 - 12, y + r + 9, x + tw / 2 + 12, y + r + 43), radius=6, fill=SS_NAVY + (235,))
    _tracked(d, x - tw / 2, y + r + 26, label, font, SS_OFFWHITE + (255,), tracking)


def compose(lineup: TeamLineup, match: MatchState, pal: Palette = WHITECAPS) -> bytes:
    """Draw one team's Starting XI in the Southsiders post style. Pure: no network."""
    img = Image.new("RGBA", (W, H), SS_NAVY + (255,))
    d = ImageDraw.Draw(img)

    # Header: team in spaced mono, blackletter "Starting XI", formation row.
    team = (lineup.team_name or "Starting lineup").upper()
    _tracked(d, 58, 56, team, _font("IBMPlexMono-Medium.ttf", 20), pal.accent + (255,), tracking=5)
    d.text((54, 138), "Starting XI", font=_font("UnifrakturMaguntia.ttf", 104), fill=SS_OFFWHITE + (255,), anchor="lm")
    if lineup.formation:
        x1, y = W - 58, 138
        value_font = _font("IBMPlexMono-Medium.ttf", 34)
        _tracked(d, x1, y + 2, lineup.formation, value_font, SS_OFFWHITE + (255,), tracking=3, align="right")
        _tracked(d, x1, y - 40, "FORMATION", _font("IBMPlexMono-Regular.ttf", 15), SS_SKY + (255,), tracking=3,
                 align="right")
        _dotted(d, x1 - 200, x1, y + 34, SS_SKY + (120,))
    # Two-tone team bar under the header, as on the club posts.
    bar_y, bar_w = HEADER_H - 30, W - 116
    step = bar_w / len(pal.bar)
    for i, c in enumerate(pal.bar):
        d.rectangle((58 + i * step, bar_y, 58 + (i + 1) * step, bar_y + 10), fill=c + (255,))

    _pitch(img)

    # Players, keeper at the bottom.
    rows = arrange(lineup)
    names = display_names(list(lineup.starters))
    left, top, right, bottom = PITCH
    first_y, last_y = bottom - 118, top + 92
    step_y = (first_y - last_y) / max(1, len(rows) - 1)
    for i, row in enumerate(rows):
        y = first_y - i * step_y
        gap = min((right - left - 80) / max(1, len(row)), 232)
        x0 = (left + right) / 2 - gap * (len(row) - 1) / 2
        for j, player in enumerate(row):
            _marker(img, x0 + j * gap, y, player.jersey, names[player.name], keeper=(i == 0), pal=pal)

    # Footer: roundel, fixture over a dotted rule, site.
    d = ImageDraw.Draw(img)
    try:
        roundel = Image.open(ROUNDEL).convert("RGBA")
        roundel.thumbnail((74, 74), Image.LANCZOS)
        img.alpha_composite(roundel, (56, FOOTER_Y + (H - FOOTER_Y - roundel.height) // 2))
        text_x = 56 + roundel.width + 22
    except OSError:
        text_x = 56
    home = _SHORT.get(match.home_name, match.home_name).upper()
    away = _SHORT.get(match.away_name, match.away_name).upper()
    fixture = f"{home} VS {away}"
    if match.starts_at is not None:
        local = match.starts_at.astimezone(PT)
        fixture += f"   {local.strftime('%a %b').upper()} {local.day}, {local.strftime('%I:%M %p').lstrip('0')}"
    fixture_font = _font("IBMPlexMono-Medium.ttf", 18)
    while _tracked_width(fixture, fixture_font, 2) > W - 56 - text_x and fixture_font.size > 12:
        fixture_font = _font("IBMPlexMono-Medium.ttf", fixture_font.size - 1)
    y = FOOTER_Y + 40
    _tracked(d, text_x, y, fixture, fixture_font, SS_OFFWHITE + (255,), tracking=2)
    _dotted(d, text_x, W - 56, y + 22, SS_SKY + (120,))
    _tracked(d, W - 56, y + 48, "VANCOUVERSOUTHSIDERS.CA", _font("IBMPlexMono-Regular.ttf", 13), SS_SKY + (200,),
             tracking=4, align="right")

    img.alpha_composite(_grain((W, H)))
    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()
