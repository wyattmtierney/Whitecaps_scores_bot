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
from whitecaps_bot.banner import NAVY, SKY, WHITE, _font

PT = ZoneInfo("America/Vancouver")
_SHORT = {"Vancouver Whitecaps": "Whitecaps"}
W, H = 1080, 1350                       # 4:5, sized for phones
HEADER_H = 200
FOOTER_Y = 1262
PITCH = (60, HEADER_H + 30, W - 60, FOOTER_Y - 26)   # left, top, right, bottom


@dataclass(frozen=True)
class Palette:
    header: tuple[int, int, int]
    pitch: tuple[int, int, int]
    stripe: tuple[int, int, int]
    footer: tuple[int, int, int]
    accent: tuple[int, int, int]      # lines, kicker text, keeper marker
    ink: tuple[int, int, int]         # shirt numbers


WHITECAPS = Palette(
    header=(0, 24, 66), pitch=(0, 30, 78), stripe=(0, 34, 86), footer=(0, 17, 46),
    accent=SKY, ink=NAVY,
)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def palette_for(color: tuple[int, int, int]) -> Palette:
    """A dark, readable palette from a team's colour."""
    black, white = (0, 0, 0), (255, 255, 255)
    return Palette(
        header=_mix(color, black, 0.62),
        pitch=_mix(color, black, 0.5),
        stripe=_mix(color, black, 0.44),
        footer=_mix(color, black, 0.74),
        accent=_mix(color, white, 0.6),
        ink=_mix(color, black, 0.55),
    )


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

def _pitch(d: ImageDraw.ImageDraw, pal: Palette) -> None:
    left, top, right, bottom = PITCH
    d.rounded_rectangle(PITCH, radius=18, fill=pal.pitch)
    line = pal.accent + (150,)
    # Mown stripes.
    stripe_h = (bottom - top) / 10
    for i in range(0, 10, 2):
        y0 = top + i * stripe_h
        d.rectangle((left + 3, y0, right - 3, y0 + stripe_h), fill=pal.stripe)
    w = 4
    d.rounded_rectangle(PITCH, radius=18, outline=line, width=w)
    mid_y = (top + bottom) / 2
    cx = (left + right) / 2
    d.line((left, mid_y, right, mid_y), fill=line, width=w)
    d.ellipse((cx - 110, mid_y - 110, cx + 110, mid_y + 110), outline=line, width=w)
    for y_edge, sign in ((bottom, -1), (top, 1)):
        box_w, box_h, six_w, six_h = 520, 170, 240, 62
        y_far = y_edge + sign * box_h
        d.rectangle((cx - box_w / 2, min(y_edge, y_far), cx + box_w / 2, max(y_edge, y_far)), outline=line, width=w)
        y_six = y_edge + sign * six_h
        d.rectangle((cx - six_w / 2, min(y_edge, y_six), cx + six_w / 2, max(y_edge, y_six)), outline=line, width=w)


def _marker(img: Image.Image, x: float, y: float, number: str, name: str, keeper: bool, pal: Palette) -> None:
    r = 46
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((x - r + 3, y - r + 8, x + r + 3, y + r + 8), fill=(0, 0, 0, 120))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(6)))
    d = ImageDraw.Draw(img)
    fill = pal.accent if keeper else WHITE
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill + (255,), outline=pal.ink + (255,), width=4)
    d.text((x, y + 1), number or "–", font=_font("Anton-Regular.ttf", 46), fill=pal.ink + (255,), anchor="mm")

    font = _font("DMSans.ttf", 27, weight=700)
    label = name
    while font.getlength(label) > 196 and len(label) > 4:
        label = label[:-2] + "…"
    tw = font.getlength(label)
    d.rounded_rectangle((x - tw / 2 - 12, y + r + 8, x + tw / 2 + 12, y + r + 46), radius=19, fill=(0, 15, 40, 225))
    d.text((x, y + r + 27), label, font=font, fill=WHITE + (255,), anchor="mm")


def compose(lineup: TeamLineup, match: MatchState, pal: Palette = WHITECAPS) -> bytes:
    """Draw one team's Starting XI graphic and return PNG bytes. Pure: no network."""
    img = Image.new("RGBA", (W, H), pal.footer + (255,))
    d = ImageDraw.Draw(img)

    # Header: team name, STARTING XI, formation.
    d.rectangle((0, 0, W, HEADER_H), fill=pal.header)
    d.rectangle((0, HEADER_H - 4, W, HEADER_H), fill=pal.accent)
    kicker = (lineup.team_name or "Starting lineup").upper()
    d.text((64, 58), kicker, font=_font("DMSans.ttf", 28, weight=700), fill=pal.accent, anchor="lm")
    d.text((60, 132), "STARTING XI", font=_font("Anton-Regular.ttf", 92), fill=WHITE, anchor="lm")
    if lineup.formation:
        font = _font("Anton-Regular.ttf", 54)
        tw = font.getlength(lineup.formation)
        x1 = W - 60
        d.rounded_rectangle((x1 - tw - 44, 92, x1, 172), radius=40, fill=pal.pitch, outline=pal.accent, width=4)
        d.text((x1 - 22 - tw / 2, 132), lineup.formation, font=font, fill=WHITE, anchor="mm")

    _pitch(d, pal)

    # Players, keeper at the bottom.
    rows = arrange(lineup)
    names = display_names(list(lineup.starters))
    left, top, right, bottom = PITCH
    first_y, last_y = bottom - 120, top + 105
    step = (first_y - last_y) / max(1, len(rows) - 1)
    for i, row in enumerate(rows):
        y = first_y - i * step
        gap = min((right - left - 80) / max(1, len(row)), 236)
        x0 = (left + right) / 2 - gap * (len(row) - 1) / 2
        for j, player in enumerate(row):
            _marker(img, x0 + j * gap, y, player.jersey, names[player.name], keeper=(i == 0), pal=pal)

    # Footer: opponent and kickoff.
    d = ImageDraw.Draw(img)
    home = _SHORT.get(match.home_name, match.home_name)
    away = _SHORT.get(match.away_name, match.away_name)
    parts = [f"{home} vs {away}"]
    if match.starts_at is not None:
        local = match.starts_at.astimezone(PT)
        parts.append(f"{local.strftime('%a %b')} {local.day}, {local.strftime('%I:%M %p').lstrip('0')} PT")
    d.text((W / 2, (FOOTER_Y + H) / 2), "  •  ".join(parts), font=_font("DMSans.ttf", 28, weight=600),
           fill=(205, 220, 240), anchor="mm")

    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()
