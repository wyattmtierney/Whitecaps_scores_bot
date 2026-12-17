"""Offline replay through the same renderer and Discord paths as the bot."""
import asyncio
import io
from dataclasses import replace

from PIL import Image

from test_goal_score import AWAY, FID, HOME, _bot, _goal, _match
from whitecaps_bot import posters
from whitecaps_bot.bot import GOAL_HOLD_LIMIT, SAMPLE_MATCH, sample_lineups
from whitecaps_bot.espn import EspnClient
from whitecaps_bot.tracker import MatchTracker


class RecordingMessage:
    def __init__(self, **kwargs):
        self.posts = [kwargs]

    async def edit(self, **kwargs):
        self.posts.append(kwargs)
        return self


class RecordingThread:
    def __init__(self):
        self.messages = []

    async def send(self, **kwargs):
        message = RecordingMessage(**kwargs)
        self.messages.append(message)
        return message


def _recording_bot():
    bot, _ = _bot()
    thread = RecordingThread()
    bot.get_channel = lambda _: thread
    return bot, thread


def test_each_artwork_is_a_real_offline_png():
    xi = sample_lineups(SAMPLE_MATCH)[0]
    live = _match((0, 1))
    final = replace(live, short_status="POST")
    for png, size in (
        (posters.matchday(SAMPLE_MATCH), (1280, 720)),
        (posters.starting_xi(xi), (1080, 1350)),
        (posters.starting_xi(replace(xi, formation="")), (1080, 1350)),
        (posters.score_card(live, "Goal", "Emmanuel Sabbi", (0, 1), 57), (1080, 1350)),
        (posters.full_time(final, "Whitecaps win"), (1080, 1350)),
    ):
        image = Image.open(io.BytesIO(png))
        assert image.format == "PNG" and image.size == size
        image.verify()



def test_stadium_background_covers_the_card_without_changing_plain_canvases(tmp_path, monkeypatch):
    # A solid landscape test asset makes any letterboxing show up as plain navy.
    Image.new("L", (160, 70), 255).save(tmp_path / "bc-place-lines.png")
    monkeypatch.setattr(posters, "ASSETS", tmp_path)

    size = (108, 135)
    with_stadium, _ = posters._canvas(size, stadium=True)
    plain, _ = posters._canvas(size)
    for point in ((0, 11), (107, 11), (54, 67), (0, 134), (107, 134)):
        assert with_stadium.getpixel(point) != plain.getpixel(point)
    assert with_stadium.getpixel((0, 0)) == plain.getpixel((0, 0))


def test_later_scorer_replaces_fallback_not_a_second_post():
    async def replay():
        bot, thread = _recording_bot()
        bot.api.match = _match((0, 1), elapsed=57)
        await bot._update_once()
        original = thread.messages[0]
        assert "Scorer to follow" in original.posts[0]["embed"].description
        assert original.posts[0]["file"].description.startswith("Score Change")
        bot.api.events = [_goal("Emmanuel Sabbi", 57)]
        await bot._update_once()
        await bot._update_once()
        assert thread.messages == [original]
        assert len(original.posts) == 2
        assert "Emmanuel Sabbi" in original.posts[1]["embed"].description
        assert "**0–1**" in original.posts[1]["embed"].description
        assert original.posts[1]["attachments"][0].filename == "match-score.png"

        # ESPN keeps returning the first goal. That must not hide a later
        # scoreboard-only goal by the other team.
        bot.api.match = _match((1, 1), elapsed=73)
        await bot._update_once()
        assert len(thread.messages) == 2
        assert "Scorer to follow" in thread.messages[1].posts[0]["embed"].description

        # A later scorer for the opposing side edits only that second message.
        bot.api.events.append(_goal("Diego Luna", 73, team=HOME))
        await bot._update_once()
        assert len(thread.messages) == 2
        assert "Diego Luna" in thread.messages[1].posts[1]["embed"].description
        await bot.close()

    asyncio.run(replay())


def test_delayed_own_goal_score_edits_existing_post():
    async def replay():
        bot, thread = _recording_bot()
        own_goal = _goal("Justen Glad", 57, team=HOME, kind="own_goal")
        bot.api.events = [own_goal]
        bot.api.match = _match((0, 0), elapsed=57)
        await bot._update_once()
        assert not thread.messages
        bot.tracker.held_goal_since[own_goal.dedupe_key] -= GOAL_HOLD_LIMIT
        await bot._update_once()
        assert "Score updating" in thread.messages[0].posts[0]["embed"].description
        bot.api.match = _match((0, 1), elapsed=58)
        await bot._update_once()
        assert len(thread.messages) == 1
        assert "**0–1**" in thread.messages[0].posts[1]["embed"].description
        await bot.close()

    asyncio.run(replay())


def test_render_failure_keeps_lineup_text_and_live_messages(monkeypatch):
    def no_image(*args):
        raise OSError("missing assets")

    monkeypatch.setattr(posters, "starting_xi", no_image)
    monkeypatch.setattr(posters, "matchday", no_image)
    monkeypatch.setattr(posters, "score_card", no_image)
    monkeypatch.setattr(posters, "full_time", no_image)

    async def replay():
        assert await posters.render_banner(SAMPLE_MATCH) is None
        embeds, files = MatchTracker.build_lineup_message(sample_lineups(SAMPLE_MATCH), SAMPLE_MATCH)
        assert not files
        assert "Yohei Takaoka (1)" in embeds[0].description
        assert embeds[0].image.url is None

        bot, thread = _recording_bot()
        bot.api.match = _match((0, 1))
        bot.api.events = [_goal("Emmanuel Sabbi", 57)]
        await bot._update_once()
        bot.api.match = _match((0, 1), elapsed=90, status="POST")
        await bot._update_once()
        goal, final = [msg.posts[0] for msg in thread.messages]
        for post in (goal, final):
            assert "file" not in post
            assert "**0–1**" in post["embed"].description
        await bot.close()

    asyncio.run(replay())


def _summary(state, score, penalties, detail=""):
    competitors = []
    for side, goals, kicks in zip(("home", "away"), score, penalties):
        team = {"homeAway": side}
        if goals is not None:
            team["score"] = str(goals)
        if kicks is not None:
            team["shootoutScore"] = kicks
        competitors.append(team)
    return {"header": {"id": str(FID), "competitions": [{
        "status": {"type": {"state": state, "detail": detail}},
        "competitors": competitors,
    }]}}


def test_finished_summary_separates_shootout_score_and_preserves_missing_scores():
    details = EspnClient.live_update_from_summary(_summary("post", (1, 1), (3, 4), "Final/PK"), str(FID))
    embed = MatchTracker.build_final_embed(replace(_match((0, 0)), **details))
    assert "Whitecaps win on penalties" in embed.title
    assert f"{HOME} **1–1** {AWAY}" in embed.description
    assert f"Penalties: {HOME} 3–4 {AWAY}" in embed.description

    details = EspnClient.live_update_from_summary(_summary("post", (None, None), (None, None)), str(FID))
    embed = MatchTracker.build_final_embed(replace(_match((2, 0)), **details))
    assert "score unavailable" in embed.title and "0–0" not in embed.description

    details = EspnClient.live_update_from_summary(_summary("post", (1, 1), (None, None), "Shootout"), str(FID))
    embed = MatchTracker.build_final_embed(replace(_match((0, 0)), **details))
    assert "result unavailable" in embed.title and "draw" not in embed.title.lower()


def test_shootout_kick_is_not_parsed_as_a_match_goal():
    play = {"type": {"text": "Penalty - Scored"}, "period": {"number": 5}}
    assert EspnClient._classify_play(play) is None
    assert EspnClient._classify_play({**play, "period": {"number": 1}}) == "penalty_goal"



def test_approved_layout_is_whitecaps_first_even_on_the_road():
    from unittest.mock import patch

    m = replace(_match((1, 2), status="POST"), venue="America First Field")
    with patch.object(posters, "_ink", wraps=posters._ink) as ink:
        posters.full_time(m, "Whitecaps win 2–1")
        calls = {tuple(call.args[1]): call.args[2] for call in ink.call_args_list}
    assert calls[(105, 439, 362, 319)] == "2"
    assert calls[(613, 439, 362, 319)] == "1"
    assert calls[(84, 794, 409, 51)] == "Whitecaps"
    assert calls[(587, 794, 409, 51)] == HOME
    assert calls[(90, 1018, 900, 23)] == " ".join("AMERICA FIRST FIELD")


def test_approved_result_can_show_separate_whitecaps_first_shootout():
    from unittest.mock import patch

    m = replace(_match((1, 1), status="POST"), home_shootout=3, away_shootout=4)
    with patch.object(posters, "_ink", wraps=posters._ink) as ink:
        posters.full_time(m, "Whitecaps win on penalties")
        calls = {tuple(call.args[1]): call.args[2] for call in ink.call_args_list}
    assert calls[(105, 439, 362, 319)] == "1"
    assert calls[(613, 439, 362, 319)] == "1"
    assert calls[(90, 1062, 900, 24)] == "PENALTIES  4–3"
