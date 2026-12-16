"""Southsiders visual system: themes and MLS Cup detection.

One design family, two treatments:

- ``standard`` — deep navy, cream blackletter, Whitecaps sky, BC Place line
  art, tracked mono labels, two-tone club bars, compass roundel.
- ``mls_cup`` — the same family elevated for the final: gold foil accents,
  a double keyline frame, a trophy mark, and a tissue-mosaic tile field in
  the Southsiders' mosaic colours (royal blue, white, black, gold).

Detection is automatic and layered, most reliable signal first:

1. ESPN season slug / type. Verified live 2026-12-16 for the 2026 final
   (New England at Vancouver, BC Place): ``season.slug == "mls-cup"``,
   ``season.type == 13830``, and *no* competition note at all — the old
   headline-only path would have posted the final as a plain match.
   Playoff rounds carry different slugs (``...-playoffs---semifinals``,
   ``...-playoffs---final`` for the conference final), so an exact slug
   match cannot fire early.
2. API-Football league name / round ("MLS Cup", or MLS + "Final").
3. Headline text, exact "MLS Cup" / "MLS Cup Final" only — never
   "MLS Cup Playoffs", which is the whole postseason.

Manual override, for the day a provider's metadata fails: set
``WHITECAPS_MATCH_THEME=mls-cup`` (force the cup treatment) or
``=standard`` (force it off) in the environment. Unset means auto.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

# Southsiders palette (sampled from the approved posters / club posts).
NAVY = "#10162b"        # poster background
NAVY_DEEP = "#0a0f22"   # vignette / frame ground
CREAM = "#f5ead2"       # headline cream
SKY = "#9dc2ea"         # Whitecaps light blue
RULE = "#677e9c"        # hairlines on navy
GOLD = "#c9a227"        # MLS Cup gold
GOLD_LIGHT = "#ecd27a"  # foil highlight
GOLD_DEEP = "#8a6d14"   # foil shadow
MOSAIC = ("#1d4fa1", "#f2f0e6", "#14161c", GOLD)  # royal / white / black / gold

ESPN_MLS_CUP_SLUG = "mls-cup"
ESPN_MLS_CUP_TYPE = 13830


@dataclass(frozen=True)
class Theme:
    name: str               # "standard" | "mls_cup"
    accent: str             # kickers, rules, status pill
    accent_bright: str
    frame: bool             # double keyline frame (cup only)
    trophy: bool            # trophy mark (cup only)
    mosaic: bool            # tissue-mosaic tile field (cup only)
    embed_colour: int       # Discord embed sidebar for non-score posts
    kicker: str             # default competition kicker

    @property
    def is_cup(self) -> bool:
        return self.name == "mls_cup"


STANDARD = Theme(
    name="standard", accent=SKY, accent_bright="#c7ddf5",
    frame=False, trophy=False, mosaic=False,
    embed_colour=0x002F6C, kicker="MATCHDAY",
)
MLS_CUP = Theme(
    name="mls_cup", accent=GOLD, accent_bright=GOLD_LIGHT,
    frame=True, trophy=True, mosaic=True,
    embed_colour=0xC9A227, kicker="MLS CUP FINAL",
)


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def is_mls_cup_final(match) -> bool:
    """True only for the MLS Cup Final itself, never earlier playoff rounds."""
    slug = _norm(getattr(match, "competition_slug", "")).replace(" ", "-")
    if slug == ESPN_MLS_CUP_SLUG:
        return True
    if getattr(match, "competition_type", None) == ESPN_MLS_CUP_TYPE and slug in ("", ESPN_MLS_CUP_SLUG):
        return True
    name = _norm(getattr(match, "competition_name", ""))
    round_name = _norm(getattr(match, "competition_round", ""))
    if name in ("mls cup", "mls cup final"):
        return True
    if name in ("major league soccer", "mls") and round_name in ("final", "mls cup final"):
        return True
    headline = _norm(getattr(match, "headline", ""))
    return headline in ("mls cup", "mls cup final")


def theme_for(match) -> Theme:
    """The treatment for a match, honouring the manual env override."""
    override = os.environ.get("WHITECAPS_MATCH_THEME", "").strip().lower()
    if override in ("mls-cup", "mls_cup", "cup"):
        return MLS_CUP
    if override in ("standard", "regular"):
        return STANDARD
    return MLS_CUP if is_mls_cup_final(match) else STANDARD


def competition_label(match) -> str:
    """Human competition label for kickers/authors, e.g. "MLS Cup Final".

    Falls back to a humanised ESPN slug for playoff rounds ESPN sends no
    note for (semifinal / conference final), so those posts are labelled
    too. Regular-season slugs stay unlabelled.
    """
    if is_mls_cup_final(match):
        return "MLS Cup Final"
    headline = (getattr(match, "headline", "") or "").strip()
    if headline:
        return headline
    slug = (getattr(match, "competition_slug", "") or "").strip()
    if "playoffs" in slug:
        tail = slug.rsplit("---", 1)[-1].replace("-", " ").title()
        side = "Western" if "western" in slug else "Eastern" if "eastern" in slug else ""
        return " ".join(p for p in (side, "Conference", tail) if p).strip()
    return ""
