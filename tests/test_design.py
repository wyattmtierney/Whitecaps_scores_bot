"""MLS Cup detection and theme selection.

Fixtures mirror live ESPN payloads checked 2026-12-16: the 2026 final
(New England at Vancouver) has season slug "mls-cup", type 13830 and no
competition note; earlier rounds have playoff slugs and must never
trigger the cup treatment.
"""
from dataclasses import replace
from datetime import datetime, timezone

from whitecaps_bot.apifootball import MatchState
from whitecaps_bot.design import MLS_CUP, STANDARD, competition_label, is_mls_cup_final, theme_for
from whitecaps_bot.espn import EspnClient
from whitecaps_bot.tracker import MLS_CUP_GOLD, MatchTracker

BASE = MatchState(
    fixture_id=1, home_name="Vancouver Whitecaps", away_name="New England Revolution",
    home_goals=None, away_goals=None, elapsed=None, short_status="PRE",
    long_status="Scheduled", starts_at=datetime(2026, 12, 19, 2, 0, tzinfo=timezone.utc),
    venue="BC Place",
)


def test_espn_slug_detects_the_final_without_a_headline():
    match = replace(BASE, competition_slug="mls-cup", competition_type=13830, headline="")
    assert is_mls_cup_final(match)
    assert theme_for(match) is MLS_CUP
    assert competition_label(match) == "MLS Cup Final"


def test_playoff_rounds_do_not_trigger_the_cup_treatment():
    for slug in ("western-conference-playoffs---round-one",
                 "western-conference-playoffs---semifinals",
                 "western-conference-playoffs---final",
                 "regular-season"):
        match = replace(BASE, competition_slug=slug)
        assert not is_mls_cup_final(match), slug
        assert theme_for(match) is STANDARD, slug


def test_playoff_rounds_still_get_a_label():
    match = replace(BASE, competition_slug="western-conference-playoffs---semifinals")
    assert competition_label(match) == "Western Conference Semifinals"


def test_headline_fallback_is_exact_not_playoffs():
    assert is_mls_cup_final(replace(BASE, headline="MLS Cup"))
    assert is_mls_cup_final(replace(BASE, headline="MLS Cup Final"))
    assert not is_mls_cup_final(replace(BASE, headline="MLS Cup Playoffs"))


def test_api_football_fallback():
    assert is_mls_cup_final(replace(BASE, competition_name="MLS Cup", competition_round="Final"))
    assert is_mls_cup_final(replace(BASE, competition_name="Major League Soccer",
                                     competition_round="Final"))
    assert not is_mls_cup_final(replace(BASE, competition_name="Major League Soccer",
                                         competition_round="Semi-finals"))


def test_env_override(monkeypatch):
    monkeypatch.setenv("WHITECAPS_MATCH_THEME", "mls-cup")
    assert theme_for(BASE) is MLS_CUP
    monkeypatch.setenv("WHITECAPS_MATCH_THEME", "standard")
    assert theme_for(replace(BASE, competition_slug="mls-cup")) is STANDARD


def test_espn_extraction_carries_season_slug():
    event = {
        "id": "123", "date": "2026-12-19T02:00Z",
        "season": {"year": 2026, "type": 13830, "slug": "mls-cup"},
        "status": {"type": {"state": "pre", "shortDetail": "12/18"}},
        "competitions": [{
            "venue": {"fullName": "BC Place"}, "notes": [],
            "competitors": [
                {"homeAway": "home", "team": {"id": "9727", "displayName": "Vancouver Whitecaps"}},
                {"homeAway": "away", "team": {"id": "189", "displayName": "New England Revolution"}},
            ],
        }],
    }
    client = EspnClient.__new__(EspnClient)
    client.team_id, client.team_name = "9727", "vancouver whitecaps"
    match = client._extract_match(event)
    assert match.competition_slug == "mls-cup"
    assert match.competition_type == 13830
    assert is_mls_cup_final(match)


def test_cup_embeds_are_gold_and_champions():
    cup = replace(BASE, competition_slug="mls-cup")
    prematch = MatchTracker.build_prematch_embed(cup)
    assert prematch.title.startswith("MLS Cup Final:")
    assert prematch.author.name == "MLS Cup Final"
    assert prematch.color.value == MLS_CUP_GOLD
    final = MatchTracker.build_final_embed(
        replace(cup, home_goals=2, away_goals=1, short_status="POST"))
    assert "Champions" in final.title
    assert final.color.value == MLS_CUP_GOLD
    # A cup loss is not dressed up as a celebration.
    loss = MatchTracker.build_final_embed(
        replace(cup, home_goals=1, away_goals=2, short_status="POST"))
    assert "Champions" not in loss.title
