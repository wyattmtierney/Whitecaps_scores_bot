import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from whitecaps_bot.bot import SAMPLE_MATCH
from whitecaps_bot import tracker as module

KICKOFF = datetime(2026, 12, 6, 16, 30, tzinfo=module.PST)
MATCH = replace(SAMPLE_MATCH, away_name="San Jose Earthquakes",
                away_logo="https://a.espncdn.com/i/teamlogos/soccer/500/191.png", starts_at=KICKOFF)
BOT = SimpleNamespace(user=SimpleNamespace(id=2))


def test_refresh_scoped_to_the_one_upcoming_fixture():
    now = KICKOFF - timedelta(hours=1)
    target = module.MatchTracker._banner_refresh_target
    assert target(MATCH, now)
    assert not target(MATCH, KICKOFF)
    assert not target(replace(MATCH, starts_at=KICKOFF + timedelta(days=1)), now)
    assert not target(replace(MATCH, away_name="Real Salt Lake"), now)
    assert not target(replace(MATCH, short_status="IN"), now)


def _fixtures(tracker, *, author=2, fresh=False, prior_reply=False):
    crest_attachment = SimpleNamespace(filename=module.FORUM_CREST_FILENAME)
    old = SimpleNamespace(filename=module.BANNER_FILENAME, description=None)
    embed = tracker.build_prematch_embed(MATCH, banner=True)
    opener = SimpleNamespace(
        id=2, author=SimpleNamespace(id=author), embeds=[embed],
        attachments=[crest_attachment] if fresh else [old],
        jump_url="https://discord.com/channels/1/2/2", edit=AsyncMock(),
    )

    async def history(**kwargs):
        if prior_reply:
            attachment = SimpleNamespace(filename=module.BANNER_FILENAME,
                                         description=module.BANNER_DESCRIPTION)
            yield SimpleNamespace(id=3, author=BOT.user, attachments=[attachment])

    thread = SimpleNamespace(id=2, archived=False, fetch_message=AsyncMock(return_value=opener),
                             send=AsyncMock(), history=history)
    return thread, opener


def _mock_render(monkeypatch, tracker):
    monkeypatch.setattr(tracker, "_banner_refresh_target", lambda match: True)
    monkeypatch.setattr(module, "render_banner", AsyncMock(return_value=b"offline fixture"))
    crest = module.discord.File(module.io.BytesIO(b"crest"), filename=module.FORUM_CREST_FILENAME)
    monkeypatch.setattr(module, "_forum_crest_file", AsyncMock(return_value=crest))
    return crest


def test_refresh_edits_starter_and_posts_banner_once(monkeypatch):
    tracker = module.MatchTracker()
    thread, opener = _fixtures(tracker)
    crest = _mock_render(monkeypatch, tracker)
    asyncio.run(tracker._refresh_existing_banner(thread, BOT, MATCH))
    thread.fetch_message.assert_awaited_once_with(thread.id)
    thread.send.assert_awaited_once()
    opener.edit.assert_awaited_once()
    edit = opener.edit.await_args.kwargs
    assert set(edit) == {"embeds", "attachments"}
    assert edit["embeds"][0].description == opener.embeds[0].description
    assert edit["embeds"][0].image.url == "attachment://opponent-crest.png"
    assert edit["embeds"][0].thumbnail.url is None
    assert edit["attachments"] == [crest]
    assert thread.send.await_args.kwargs["file"].description == module.BANNER_DESCRIPTION


def test_refresh_reuses_existing_banner_reply_after_failed_opener_edit(monkeypatch):
    tracker = module.MatchTracker()
    thread, opener = _fixtures(tracker, prior_reply=True)
    _mock_render(monkeypatch, tracker)
    asyncio.run(tracker._refresh_existing_banner(thread, BOT, MATCH))
    opener.edit.assert_awaited_once()
    thread.send.assert_not_awaited()
    module.render_banner.assert_not_awaited()


def test_refresh_does_not_edit_other_users_or_refresh_twice(monkeypatch):
    tracker = module.MatchTracker()
    _mock_render(monkeypatch, tracker)
    for opts in ({"author": 5}, {"fresh": True}):
        thread, opener = _fixtures(tracker, **opts)
        asyncio.run(tracker._refresh_existing_banner(thread, BOT, MATCH))
        opener.edit.assert_not_awaited()
        thread.send.assert_not_awaited()
    module.render_banner.assert_not_awaited()


def test_refresh_leaves_old_image_if_banner_render_fails(monkeypatch):
    tracker = module.MatchTracker()
    _mock_render(monkeypatch, tracker)
    module.render_banner.return_value = None
    thread, opener = _fixtures(tracker)
    asyncio.run(tracker._refresh_existing_banner(thread, BOT, MATCH))
    opener.edit.assert_not_awaited()
    thread.send.assert_not_awaited()


def test_new_forum_thread_puts_crest_in_opener_and_keeps_banner_and_poll(monkeypatch):
    tracker = module.MatchTracker()
    crest = _mock_render(monkeypatch, tracker)
    thread, _ = _fixtures(tracker)

    class Forum:
        create_thread = AsyncMock(return_value=SimpleNamespace(thread=thread))

    monkeypatch.setattr(module.discord, "ForumChannel", Forum)
    monkeypatch.setattr(tracker, "_find_existing_thread", AsyncMock(return_value=None))
    monkeypatch.setattr(tracker, "_send_prediction_poll", AsyncMock())
    forum = Forum()
    bot = SimpleNamespace(get_channel=lambda _: forum)

    assert asyncio.run(tracker.ensure_match_thread(bot, MATCH, 1, None)) is thread
    kwargs = forum.create_thread.await_args.kwargs
    assert kwargs["file"] is crest
    assert kwargs["embed"].image.url == "attachment://opponent-crest.png"
    assert thread.send.await_args.kwargs["file"].filename == module.BANNER_FILENAME
    tracker._send_prediction_poll.assert_awaited_once_with(thread, MATCH)
