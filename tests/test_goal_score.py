"""Goal posts must show the right score even when ESPN's scoreboard lags its goal feed.

Replays the RSL playoff match (27 Nov 2026): the goal feed listed Sabbi's 57'
goal about 10 seconds before the scoreboard moved from 0-0 to 0-1.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from whitecaps_bot.apifootball import KeyEvent, MatchState
from whitecaps_bot.config import Settings

KICKOFF = datetime.now(timezone.utc) - timedelta(minutes=60)
FID = 401933725
HOME, AWAY = "Real Salt Lake", "Vancouver Whitecaps"


def _match(goals, elapsed=57, status="IN"):
    return MatchState(
        fixture_id=FID, home_name=HOME, away_name=AWAY,
        home_goals=goals[0], away_goals=goals[1], elapsed=elapsed,
        short_status=status, long_status="Second Half", starts_at=KICKOFF,
    )


def _goal(player, minute, team=AWAY, kind="goal"):
    return KeyEvent(
        fixture_id=FID, event_type=kind, elapsed=minute, team_name=team,
        player_name=player, detail="", text="Goal",
    )


class FakeThread:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append(kwargs.get("embed") or (args[0] if args else None))


class FakeApi:
    def __init__(self):
        self.match = None
        self.events = []

    async def get_current_or_next_whitecaps_fixture(self, team_id):
        return self.match

    async def get_key_events(self, fixture_id):
        return list(self.events)


def _bot():
    from whitecaps_bot.bot import WhitecapsBot

    settings = Settings(
        discord_token="x", discord_guild_id=None, channel_id=None, forum_channel_id=None,
        api_football_key=None, espn_team_id="9727", espn_team_name=AWAY,
        whitecaps_team_id=1603, poll_interval_seconds=30,
    )
    bot = WhitecapsBot(settings)
    bot.api = FakeApi()
    thread = FakeThread()
    bot.tracker.reset_for_new_fixture(FID, KICKOFF)
    bot.tracker.match_thread_id = 4242
    bot.tracker.last_state = "in"
    bot.tracker.last_score = (0, 0)
    bot.tracker.last_score_post_time = datetime.now(timezone.utc)
    bot.get_channel = lambda channel_id: thread if channel_id == 4242 else None
    return bot, thread


def _goal_posts(thread):
    titles = ("GOOOAL", "Own Goal")
    return [e for e in thread.sent if e is not None and any(t in (e.title or "") for t in titles)]


def _run(coro):
    return asyncio.run(coro)


def test_goal_feed_ahead_of_scoreboard_posts_correct_score():
    async def scenario():
        bot, thread = _bot()
        # Tick 1: goal in the feed, scoreboard still 0-0 (what happened vs RSL).
        bot.api.match, bot.api.events = _match((0, 0)), [_goal("Emmanuel Sabbi", 57)]
        await bot._update_once()
        # Tick 2: scoreboard catches up.
        bot.api.match = _match((0, 1), elapsed=58)
        await bot._update_once()
        return thread

    thread = _run(scenario())
    goals = _goal_posts(thread)
    assert len(goals) == 1, "scoreboard catching up must not post a second goal"
    assert "`0` — `1`" in goals[0].description
    assert "`0` — `0`" not in goals[0].description


def test_scoreboard_already_updated_uses_it():
    async def scenario():
        bot, thread = _bot()
        bot.api.match, bot.api.events = _match((0, 1)), [_goal("Emmanuel Sabbi", 57)]
        await bot._update_once()
        return thread

    goals = _goal_posts(_run(scenario()))
    assert len(goals) == 1 and "`0` — `1`" in goals[0].description


def test_two_goals_in_one_poll_show_running_score():
    async def scenario():
        bot, thread = _bot()
        bot.api.match = _match((1, 1), elapsed=60)
        bot.api.events = [_goal("Emmanuel Sabbi", 57), _goal("Diego Luna", 59, team=HOME)]
        await bot._update_once()
        return thread

    goals = _goal_posts(_run(scenario()))
    assert "`0` — `1`" in goals[0].description
    assert "`1` — `1`" in goals[1].description


def test_goal_after_var_disallowed_goal_follows_scoreboard_down():
    async def scenario():
        bot, thread = _bot()
        bot.api.match, bot.api.events = _match((0, 1)), [_goal("Brian White", 30)]
        await bot._update_once()
        # VAR: goal chalked off, ESPN drops it from both feeds.
        bot.api.match, bot.api.events = _match((0, 0), elapsed=33), []
        await bot._update_once()
        # Later a real goal, feed ahead of scoreboard again.
        bot.api.match, bot.api.events = _match((0, 0), elapsed=70), [_goal("Brian White", 70)]
        await bot._update_once()
        return thread

    goals = _goal_posts(_run(scenario()))
    assert "`0` — `1`" in goals[-1].description, goals[-1].description


def test_own_goal_waits_for_scoreboard():
    async def scenario():
        bot, thread = _bot()
        og = _goal("Justen Glad", 40, team=HOME, kind="own_goal")
        bot.api.match, bot.api.events = _match((0, 0), elapsed=40), [og]
        await bot._update_once()
        held = len(_goal_posts(thread))
        bot.api.match = _match((0, 1), elapsed=41)
        await bot._update_once()
        return held, thread

    held, thread = _run(scenario())
    goals = _goal_posts(thread)
    assert held == 0, "own goal should wait while the scoreboard lags"
    assert len(goals) == 1 and "`0` — `1`" in goals[0].description


def test_own_goal_posts_without_score_after_hold_limit():
    from whitecaps_bot import bot as bot_module

    async def scenario():
        bot, thread = _bot()
        og = _goal("Justen Glad", 40, team=HOME, kind="own_goal")
        bot.api.match, bot.api.events = _match((0, 0), elapsed=40), [og]
        await bot._update_once()
        bot.tracker.held_goal_since[og.dedupe_key] -= bot_module.GOAL_HOLD_LIMIT
        await bot._update_once()
        return thread

    goals = _goal_posts(_run(scenario()))
    assert len(goals) == 1
    assert "Score updating" in goals[0].description


def test_timing_log_never_reuses_old_reading(caplog):
    async def scenario():
        bot, thread = _bot()
        # An old reading left over from a previous match.
        bot._score_change_seen_at = datetime.now(timezone.utc) - timedelta(days=5)
        bot.api.match, bot.api.events = _match((0, 0)), [_goal("Emmanuel Sabbi", 57)]
        with caplog.at_level("INFO", logger="whitecaps_bot"):
            await bot._update_once()
        return bot

    bot = _run(scenario())
    line = next(r.getMessage() for r in caplog.records if "Goal posted" in r.getMessage())
    assert "first seen" not in line
    assert "scoreboard still 0-0" in line
    assert bot._score_change_seen_at is None


def test_new_fixture_clears_score_state():
    bot, _ = _bot()
    bot.tracker.displayed_score = (2, 1)
    bot.tracker.reset_for_new_fixture(FID + 1, KICKOFF)
    assert bot.tracker.displayed_score == (0, 0)
    assert bot.tracker.held_goal_since == {}
