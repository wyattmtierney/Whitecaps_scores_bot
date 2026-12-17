"""Conservative MLS Cup selection from provider labels, independent of season."""
import re
from dataclasses import replace


def _normal(value):
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def is_mls_cup(match):
    if not match or not any(_normal(team) in {
        "vancouver whitecaps", "vancouver whitecaps fc", "whitecaps fc",
        "whitecaps", "vancouver", "vancouver whitecaps fc canada",
    } for team in (match.home_name, match.away_name)):
        return False
    labels = [_normal(s) for s in (match.competition_name, match.competition_round, match.headline, *match.round_notes)]
    context = " ".join(labels)
    if re.search(r"\b(conference|east|west|eastern|western|semi|semifinals?|quarter|quarterfinals?|"
                 r"wild card|round of|round one|first round|regular season|next pro|leagues cup|"
                 r"canadian championship|concacaf|champions cup|all star|friendly)\b", context):
        return False
    if any(re.search(r"\bmls cup final\b", s) for s in labels):
        return True
    # ESPN sometimes calls the round simply “MLS Cup”. Playoffs alone are ambiguous.
    if any(re.fullmatch(r"(?:\d{4} )?(?:mls cup playoffs |mls )?mls cup(?: \d{4})?", s) for s in labels):
        return True
    league = re.search(r"\b(mls|major league soccer|usa 1)\b", context)
    return bool(league and any(re.search(r"\bfinal$", s) for s in labels))


def espn_context(event, comp):
    def name(value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("displayName") or value.get("slug")
        return value if isinstance(value, str) else ""

    notes = tuple(n["headline"] for n in comp.get("notes") or []
                  if isinstance(n, dict) and isinstance(n.get("headline"), str))
    league = (name(event.get("league")) or name(comp.get("league"))
              or name(event.get("leagueName")) or name(event.get("leagueAbbreviation")))
    rounds = tuple(filter(None, (name(source.get(key)) for source in (comp, event)
                                 for key in ("round", "stage", "group"))))
    stage = rounds[0] if rounds else ""
    season = event.get("season") or {}
    slug = name(season.get("slug")) if isinstance(season, dict) else ""
    notes += rounds[1:] + tuple(filter(None, (slug, name(comp.get("altGameNote")))))
    return {key: value for key, value in dict(competition_name=league, competition_round=stage, round_notes=notes).items()
            if value}


def retain_cup_context(match, previous):
    """Only called for a fixture the tracker has already matched across providers."""
    from whitecaps_bot.design import is_mls_cup_final
    if not previous or not is_mls_cup_final(previous) or is_mls_cup_final(match):
        return match
    # Carry evidence, not a forced theme. A contradictory round still vetoes it.
    return replace(match, round_notes=(*match.round_notes, "MLS Cup Final"))
