import asyncio
from dataclasses import replace
from unittest.mock import patch

import pytest

from test_goal_score import _match
from test_posters import _recording_bot
from whitecaps_bot import posters
from whitecaps_bot.apifootball import ApiFootballClient
from whitecaps_bot.competition import is_mls_cup, retain_cup_context
from whitecaps_bot.espn import EspnClient
from whitecaps_bot.tracker import MatchTracker


@pytest.mark.parametrize("league,stage,expected", [
    ("MLS", "Final", True), ("Major League Soccer", "Play-offs - Final", True),
    ("", "2037 MLS Cup Playoffs - MLS Cup", True), ("", "MLS Cup Final presented by Audi", True),
    ("", "MLS Cup Playoffs", False), ("", "Final", False),
    ("MLS", "Western Conference Final", False), ("MLS Cup Playoffs", "East Final", False),
    ("MLS", "Semi-Final", False), ("MLS", "Quarterfinal", False),
    ("Canadian Championship", "Final", False), ("Leagues Cup", "Final", False),
    ("MLS Next Pro", "Final", False), ("MLS", "Regular Season", False),
    ("MLS", "Conference Semifinals", False), ("MLS", "", False),
])
def test_stage_selection(league, stage, expected):
    match = ApiFootballClient._to_match_state({
        "fixture": {"id": 7}, "league": {"name": league, "round": stage},
        "teams": {"away": {"name": "Vancouver Whitecaps FC"}},
    })
    assert is_mls_cup(match) is expected
    assert not is_mls_cup(replace(match, away_name="Toronto FC"))


def test_espn_notes_and_sparse_fallback():
    event = {"id": "1", "competitions": [{"competitors": [
        {"homeAway": "home", "team": {"displayName": "Vancouver Whitecaps", "id": "9727"}},
        {"homeAway": "away", "team": {"displayName": "New York City FC"}},
    ], "notes": [{"headline": "Playoffs"}, {"headline": "MLS Cup Final"}]}]}
    match = EspnClient(team_id="9727", team_name="Vancouver Whitecaps")._extract_match(event)
    assert is_mls_cup(match)
    sparse = replace(match, fixture_id=2, round_notes=(), headline="")
    assert is_mls_cup(retain_cup_context(sparse, match))
    assert not is_mls_cup(retain_cup_context(replace(sparse, competition_round="Conference Final"), match))


def test_knockout_replay_only_one_post_per_phase():
    async def replay():
        bot, thread = _recording_bot()
        for status in ("ET", "ET", "P", "P"):
            bot.api.match = replace(_match((0, 0), status=status), headline="MLS Cup Final")
            await bot._update_once()
        assert [m.posts[0]["embed"].title for m in thread.messages] == ["Extra Time", "Penalties"]
        assert all(m.posts[0]["file"].filename == "match-score.png" for m in thread.messages)
        await bot.close()
    asyncio.run(replay())


@pytest.mark.parametrize("pens,sample,champions", [
    ((3, 4), False, True), ((3, 4), True, False), ((4, 3), False, False),
    ((None, 3), False, False), ((3, 3), False, False),
])
def test_champions_only_after_confirmed_result(pens, sample, champions):
    match = replace(_match((1, 1), status="PEN"), headline="MLS Cup Final",
                    home_shootout=pens[0], away_shootout=pens[1])
    with patch.object(posters, "_ink", wraps=posters._ink) as render:
        posters.full_time(match, MatchTracker.final_details(match)[0], sample)
        assert any(c.args[2] == "MLS CUP CHAMPIONS" for c in render.call_args_list) is champions


def test_summary_can_supply_missing_round():
    from test_posters import _summary, FID
    payload = _summary("in", (0, 0), (None, None))
    payload["header"]["league"] = {"slug": "usa.1"}
    payload["header"]["competitions"][0]["round"] = {"displayName": "Final"}
    update = EspnClient.live_update_from_summary(payload, str(FID))
    assert is_mls_cup(replace(_match((0, 0)), **update))


def test_cup_matchday_keeps_original_banner_dimensions():
    import io
    from PIL import Image

    match = replace(_match((0, 0)), headline="MLS Cup Final")
    with Image.open(io.BytesIO(posters.matchday(match))) as poster:
        assert poster.size == (1280, 720)
        poster.verify()


@pytest.mark.parametrize("slug,note,expected", [
    ("mls-cup", "", True), ("", "MLS, MLS Cup", True),
    ("mls-cup-playoffs", "MLS, Western Conference Final", False),
])
def test_espn_empty_headlines(slug, note, expected):
    from whitecaps_bot.competition import espn_context
    data = espn_context({"season": {"slug": slug}}, {"notes": [], "altGameNote": note})
    assert is_mls_cup(replace(_match((0, 0)), **data)) is expected
