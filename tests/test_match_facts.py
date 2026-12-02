"""Before kickoff post: head-to-head, odds and availability from ESPN's summary."""
import asyncio
from datetime import datetime, timezone

from whitecaps_bot.apifootball import MatchFacts, MatchState
from whitecaps_bot.espn import EspnClient
from whitecaps_bot.tracker import MatchTracker

WC, SEA = "Vancouver Whitecaps", "Seattle Sounders FC"


def _match(home=WC, away=SEA):
    return MatchState(
        fixture_id=401, home_name=home, away_name=away, home_goals=None, away_goals=None,
        elapsed=None, short_status="PRE", long_status="",
        starts_at=datetime(2026, 12, 6, 3, 30, tzinfo=timezone.utc),
    )


def _header(home=WC, away=SEA):
    return {"competitions": [{"competitors": [
        {"homeAway": "home", "team": {"displayName": home}},
        {"homeAway": "away", "team": {"displayName": away}},
    ]}]}


def _h2h(perspective, events):
    return [{"team": {"displayName": perspective}, "events": events}]


def _ev(date, score, result, at_vs, opp, league="MLS"):
    return {"gameDate": date, "score": score, "gameResult": result, "atVs": at_vs,
            "opponent": {"displayName": opp}, "leagueAbbreviation": league}


def test_h2h_from_whitecaps_side_orients_score_by_result():
    payload = {"headToHeadGames": _h2h(WC, [
        _ev("2026-11-01T22:00Z", "1-2", "W", "vs", SEA),   # ESPN listed loser first; still a 2-1 win
        _ev("2026-07-12T02:30Z", "1-1", "D", "@", SEA),
        _ev("2026-04-04T22:00Z", "0-3", "L", "@", SEA),
    ])}
    games = EspnClient.parse_match_facts(payload).h2h
    assert [(g.result, g.wc_goals, g.opp_goals, g.at_vs) for g in games] == [
        ("W", 2, 1, "vs"), ("D", 1, 1, "at"), ("L", 0, 3, "at"),
    ]
    assert games[0].date == "Nov 1, 2026" and games[0].opponent == SEA and games[0].competition == "MLS"


def test_h2h_listed_from_opponent_side_is_flipped():
    payload = {"headToHeadGames": _h2h(SEA, [_ev("2026-11-01T22:00Z", "2-1", "W", "@", WC)])}
    (g,) = EspnClient.parse_match_facts(payload).h2h
    # Seattle won away at Vancouver: Whitecaps lost 1-2 at home.
    assert (g.result, g.wc_goals, g.opp_goals, g.at_vs, g.opponent) == ("L", 1, 2, "vs", SEA)


def test_h2h_keeps_last_five_and_skips_junk():
    events = [_ev(f"2026-0{i}-01T00:00Z", "1-0", "W", "vs", SEA) for i in range(1, 8)]
    events.insert(2, {"score": "garbage"})
    assert len(EspnClient.parse_match_facts({"headToHeadGames": _h2h(WC, events)}).h2h) == 5


def test_odds_assign_home_and_away_to_the_right_team():
    line = {"provider": {"name": "DraftKings"}, "homeTeamOdds": {"moneyLine": 125},
            "awayTeamOdds": {"moneyLine": 205}, "drawOdds": {"moneyLine": 240}, "overUnder": 2.5}
    home = EspnClient.parse_match_facts({"header": _header(), "odds": [line]}).odds
    away = EspnClient.parse_match_facts({"header": _header(SEA, WC), "odds": [line]}).odds
    assert (home.whitecaps, home.draw, home.opponent, home.over_under, home.provider) == (
        "+125", "+240", "+205", "2.5", "DraftKings")
    assert (away.whitecaps, away.opponent) == ("+205", "+125")


def test_odds_accept_nested_and_string_shapes():
    line = {"provider": {"name": "ESPN BET"},
            "homeTeamOdds": {"current": {"moneyLine": {"american": "-110"}}},
            "awayTeamOdds": {"moneyLine": "EVEN"}, "drawOdds": {"moneyLine": "+260"}}
    odds = EspnClient.parse_match_facts({"header": _header(), "pickcenter": [line]}).odds
    assert (odds.whitecaps, odds.opponent, odds.draw) == ("-110", "+100", "+260")


def test_odds_missing_or_incomplete_is_none():
    assert EspnClient.parse_match_facts({}).odds is None
    half = {"homeTeamOdds": {"moneyLine": 120}, "awayTeamOdds": {}}
    assert EspnClient.parse_match_facts({"odds": [half]}).odds is None


def test_availability_lists_players_and_teams_with_none():
    payload = {"injuries": [
        {"team": {"displayName": WC}, "injuries": [
            {"athlete": {"displayName": "Ryan Gauld"}, "status": "Out", "details": {"type": "Knee"}},
            {"athlete": {"displayName": "Brian White"}, "status": "Questionable"},
        ]},
        {"team": {"displayName": SEA}, "injuries": []},
    ]}
    facts = EspnClient.parse_match_facts(payload)
    assert [(a.player, a.status, a.detail) for a in facts.absences] == [
        ("Ryan Gauld", "Out", "Knee"), ("Brian White", "Questionable", ""),
    ]
    assert facts.absences_reported == (WC, SEA)


def test_embed_shows_only_sections_espn_provided():
    payload = {"headToHeadGames": _h2h(WC, [_ev("2026-11-01T22:00Z", "2-1", "W", "vs", SEA)])}
    embed = MatchTracker.build_facts_embed(EspnClient.parse_match_facts(payload), _match())
    assert [f.name for f in embed.fields] == ["Head to head"]
    assert "Last 1: **W** (1W 0D 0L)" in embed.fields[0].value
    assert "vs Seattle **2–1** W (MLS)" in embed.fields[0].value


def test_embed_full():
    payload = {
        "header": _header(),
        "headToHeadGames": _h2h(WC, [_ev("2026-11-01T22:00Z", "2-1", "W", "vs", SEA)]),
        "odds": [{"provider": {"name": "DraftKings"}, "homeTeamOdds": {"moneyLine": 125},
                  "awayTeamOdds": {"moneyLine": 205}, "drawOdds": {"moneyLine": 240}, "overUnder": 2.5}],
        "injuries": [{"team": {"displayName": WC}, "injuries": [
            {"athlete": {"displayName": "Ryan Gauld"}, "status": "Out", "details": {"type": "Knee"}}]},
            {"team": {"displayName": SEA}, "injuries": []}],
    }
    embed = MatchTracker.build_facts_embed(EspnClient.parse_match_facts(payload), _match())
    fields = {f.name: f.value for f in embed.fields}
    assert fields["Odds (DraftKings)"].startswith("Whitecaps **+125** · Draw **+240** · Seattle **+205**")
    assert "Total goals line: 2.5" in fields["Odds (DraftKings)"]
    assert fields["Availability"] == "**Whitecaps** Ryan Gauld (Out, Knee)\n**Seattle** None reported"


def test_nothing_from_espn_means_no_post():
    assert MatchTracker.build_facts_embed(MatchFacts(), _match()) is None


def test_facts_failure_never_breaks_thread():
    from whitecaps_bot.bot import WhitecapsBot
    from whitecaps_bot.config import Settings

    bot = WhitecapsBot(Settings(
        discord_token="x", discord_guild_id=None, channel_id=None, forum_channel_id=None,
        api_football_key=None, espn_team_id="9727", espn_team_name=WC,
        whitecaps_team_id=1603, poll_interval_seconds=30,
    ))

    class Boom:
        async def get_match_facts(self, match):
            raise RuntimeError("ESPN down")

    class Thread:
        sent = []

        async def send(self, **kw):
            self.sent.append(kw)

    bot.api = Boom()
    assert asyncio.run(bot._post_match_facts(Thread(), _match())) is False
    assert Thread.sent == []
