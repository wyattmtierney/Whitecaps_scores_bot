"""Official MLS club colours, hard-coded so the bot doesn't depend on ESPN's.

ESPN's team colours are unreliable (San Jose came through as 003da6 / ffffff,
the Whitecaps as ffffff / 12284c) and missing entirely when data comes from
API-Football. Primary and secondary are the first two colours in the order
teamcolorcodes.com lists them (Dec 2026); Austin, Charlotte and Nashville
from teamcolorcodes.com club pages; St. Louis City and San Diego FC from
brandcolorcode.com, since teamcolorcodes.com has no page for them.

Clubs not listed here (Canadian Championship, Leagues Cup, CONCACAF
opponents) fall back to ESPN's colours.
"""
from __future__ import annotations

import re
import unicodedata

# (match words, primary, secondary). Every word must appear in the team's
# normalised name. More specific entries come before ones they could clash
# with (LAFC before LA Galaxy, NYCFC before Red Bulls, St. Louis before KC).
CLUBS: list[tuple[tuple[str, ...], str, str]] = [
    (("atlanta",), "80000A", "221F1F"),
    (("austin",), "00B140", "000000"),
    (("charlotte",), "000000", "1A85C8"),
    (("chicago",), "FF0000", "141946"),
    (("cincinnati",), "F05323", "263B80"),
    (("colorado",), "960A2C", "9CC2EA"),
    (("columbus",), "FEDD00", "000000"),
    (("d", "c", "united"), "EF3E42", "231F20"),
    (("dallas",), "E81F3E", "2A4076"),
    (("houston",), "101820", "FF6B00"),
    (("miami",), "F7B5CD", "231F20"),
    (("lafc",), "000000", "C39E6D"),
    (("los", "angeles", "fc"), "000000", "C39E6D"),
    (("galaxy",), "00245D", "0065A4"),
    (("minnesota",), "E4E5E6", "8CD2F4"),
    (("montreal",), "000000", "9EA1A2"),
    (("nashville",), "ECE83A", "1F1646"),
    (("new", "england"), "CE0E2D", "0A2240"),
    (("new", "york", "city"), "6CACE4", "041E42"),
    (("nycfc",), "6CACE4", "041E42"),
    (("red", "bulls"), "ED1E36", "23326A"),
    (("red", "bull"), "ED1E36", "23326A"),
    (("orlando",), "633492", "FDE192"),
    (("philadelphia",), "071B2C", "B19B69"),
    (("portland",), "00482B", "D69A00"),
    (("real", "salt", "lake"), "B30838", "013A81"),
    (("san", "diego"), "02152B", "697A7C"),
    (("san", "jose"), "000000", "0067B1"),
    (("seattle",), "005595", "5D9741"),
    (("st", "louis"), "DD004A", "001837"),
    (("sporting",), "91B0D5", "002F65"),
    (("kansas", "city"), "91B0D5", "002F65"),
    (("toronto",), "B81137", "000000"),
    (("vancouver",), "00245E", "9DC2EA"),
    (("whitecaps",), "00245E", "9DC2EA"),
]


def _words(name: str) -> set[str]:
    """Lower-case words without accents or punctuation: "CF Montréal" -> {cf, montreal}."""
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return set(re.findall(r"[a-z0-9]+", plain.lower()))


def lookup(name: str) -> tuple[str, str] | None:
    """(primary, secondary) hex for an MLS club, or None if it isn't one."""
    words = _words(name)
    if not words:
        return None
    for keys, primary, secondary in CLUBS:
        if all(k in words for k in keys):
            return primary, secondary
    return None


def team_colours(name: str, espn_primary: str = "", espn_alternate: str = "") -> tuple[str, str]:
    """The official colours for a known club, otherwise whatever ESPN gave."""
    known = lookup(name)
    if known is not None:
        return known
    return espn_primary or "", espn_alternate or ""
