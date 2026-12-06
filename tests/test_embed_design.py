"""The embed design rules from the Dec 2026 design pass.

Score in the title, written from the Whitecaps side; no celebration for
opponent goals; minute in the author line; one footer; one colour rule.
"""
from datetime import datetime, timezone

from whitecaps_bot.apifootball import KeyEvent, MatchState
from whitecaps_bot.tracker import DRAW_GRAY, LOSS_RED, WHITECAPS_BLUE, WIN_GREEN, MatchTracker

HOME, AWAY = "Real Salt Lake", "Vancouver Whitecaps"


def _match(home_goals, away_goals, status="IN", home=HOME, away=AWAY):
    return MatchState(
        fixture_id=1, home_name=home, away_name=away,
        home_goals=home_goals, away_goals=away_goals, elapsed=57,
        short_status=status, long_status="Second Half",
        starts_at=datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc),
    )


def _goal(team, player="Emmanuel Sabbi", kind="goal", assist=""):
    return KeyEvent(
        fixture_id=1, event_type=kind, elapsed=57, team_name=team,
        player_name=player, detail=assist, text="",
    )


def test_whitecaps_goal_puts_score_in_title_from_whitecaps_side():
    embed = MatchTracker.build_key_event_embed(_goal(AWAY), _match(0, 1))
    assert embed.title == "⚽ GOOOAL! Whitecaps lead 1–0"
    assert embed.color.value == WIN_GREEN
    # Full scoreline keeps home-away order.
    assert "Real Salt Lake **0–1** Vancouver Whitecaps" in embed.description


def test_opponent_goal_is_not_celebrated():
    embed = MatchTracker.build_key_event_embed(_goal(HOME, "Diego Luna"), _match(1, 1))
    assert "GOOOAL" not in embed.title
    assert "⚽" not in embed.title
    assert embed.title == "Real Salt Lake score. Level at 1–1"
    assert embed.color.value == DRAW_GRAY


def test_trailing_state_reads_naturally():
    embed = MatchTracker.build_key_event_embed(_goal(HOME, "Diego Luna"), _match(2, 1))
    assert embed.title.endswith("Whitecaps trail 1–2")
    assert embed.color.value == LOSS_RED


def test_minute_sits_in_author_line_not_a_field():
    embed = MatchTracker.build_key_event_embed(_goal(AWAY), _match(0, 1))
    assert embed.author.name == "57'"
    assert not embed.fields


def test_one_short_footer():
    embed = MatchTracker.build_key_event_embed(_goal(AWAY), _match(0, 1))
    assert embed.footer.text == "Data: ESPN"


def test_at_most_one_emoji_in_titles():
    import unicodedata

    def emoji_count(text):
        return sum(1 for ch in text if unicodedata.category(ch) == "So")

    m = _match(0, 1)
    embeds = [
        MatchTracker.build_key_event_embed(_goal(AWAY), m),
        MatchTracker.build_key_event_embed(_goal(HOME, kind="yellow_card"), m),
        MatchTracker.build_kickoff_embed(m),
        MatchTracker.build_halftime_embed(m),
        MatchTracker.build_final_embed(_match(0, 1, status="POST")),
        MatchTracker.build_prematch_embed(m),
    ]
    for e in embeds:
        assert emoji_count(e.title) <= 1, e.title


def test_full_time_states_the_result():
    assert "Whitecaps win 1–0" in MatchTracker.build_final_embed(_match(0, 1, status="POST")).title
    assert "Whitecaps lose 0–2" in MatchTracker.build_final_embed(_match(2, 0, status="POST")).title
    assert "Level 1–1" in MatchTracker.build_final_embed(_match(1, 1, status="POST")).title


def test_fallback_goal_knows_who_scored_from_previous_score():
    ours = MatchTracker.build_score_embed(_match(0, 1), previous=(0, 0))
    theirs = MatchTracker.build_score_embed(_match(1, 1), previous=(0, 1))
    assert ours.title.startswith("⚽ GOOOAL!")
    assert theirs.title.startswith("Real Salt Lake score")
    assert "Scorer to follow" in ours.description


def test_prematch_says_home_or_away_in_plain_words():
    home = MatchTracker.build_prematch_embed(_match(None, None, status="STATUS_SCHEDULED", home=AWAY, away=HOME))
    away = MatchTracker.build_prematch_embed(_match(None, None, status="STATUS_SCHEDULED"))
    assert home.title == "Match day: Whitecaps vs Real Salt Lake"
    assert away.title == "Match day: Whitecaps at Real Salt Lake"
    assert home.color.value == WHITECAPS_BLUE
    assert "MATCH DAY" not in home.title
