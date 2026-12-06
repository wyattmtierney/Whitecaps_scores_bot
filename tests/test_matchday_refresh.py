import asyncio
import io
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from whitecaps_bot.bot import SAMPLE_MATCH
from whitecaps_bot import tracker as module

KICKOFF = datetime(2026, 12, 6, 16, 30, tzinfo=module.PST)
MATCH = replace(
    SAMPLE_MATCH, away_name="San Jose Earthquakes",
    away_logo="https://a.espncdn.com/example-crest.png", starts_at=KICKOFF,
)
OLD = "San Jose Earthquakes @ Vancouver Whitecaps - December 6, 2026"
NEW = f"Match Day: {OLD}"
BANNER_URL = "https://cdn.discordapp.com/attachments/3/6/matchday.png"


def setup_forum_messages(thread):
    author = SimpleNamespace(id=7)
    crest = SimpleNamespace(filename=module.FORUM_CREST_FILENAME)
    embed = module.MatchTracker.build_prematch_embed(MATCH)
    embed.set_thumbnail(url="attachment://opponent-crest.png")
    embed.set_image(url=BANNER_URL + "?ex=123")
    opener = SimpleNamespace(id=3, author=author, embeds=[embed], attachments=[crest],
                             jump_url="https://discord.com/channels/1/3/3")

    async def edit(**kwargs):
        opener.embeds = kwargs["embeds"]
        return opener

    opener.edit = AsyncMock(side_effect=edit)
    reply = SimpleNamespace(id=4, author=author, attachments=[
        SimpleNamespace(filename=module.BANNER_FILENAME, url=BANNER_URL + "?ex=123&hm=456"),
    ])
    thread.send.return_value = reply
    thread.fetch_message = AsyncMock(return_value=opener)
    thread.opener = opener

    async def history(**kwargs):
        yield opener
        yield reply

    thread.history = history


def test_replacement_title_is_specific_to_one_match_and_stable_live():
    title = module.MatchTracker.build_thread_title
    assert title(MATCH) == NEW
    assert title(replace(MATCH, short_status="IN")) == NEW
    assert title(replace(MATCH, away_name="San Jose")) == NEW
    assert title(replace(MATCH, starts_at=KICKOFF + timedelta(days=1))) == (
        "San Jose Earthquakes @ Vancouver Whitecaps - December 7, 2026"
    )
    assert title(replace(MATCH, away_name="Real Salt Lake")) == (
        "Real Salt Lake @ Vancouver Whitecaps - December 6, 2026"
    )


def test_new_forum_thread_keeps_old_thread_and_is_recovered_after_restart(monkeypatch):
    crest = module.discord.File(io.BytesIO(b"crest"), filename=module.FORUM_CREST_FILENAME)
    monkeypatch.setattr(module, "render_banner", AsyncMock(return_value=b"offline fixture"))
    monkeypatch.setattr(module, "_forum_crest_file", AsyncMock(return_value=crest))
    old = SimpleNamespace(id=2, name=OLD, send=AsyncMock(), edit=AsyncMock())
    new = SimpleNamespace(id=3, name=NEW, archived=False, send=AsyncMock())
    setup_forum_messages(new)
    current = module.MatchTracker()
    rebooted = module.MatchTracker()
    monkeypatch.setattr(current, "_send_prediction_poll", AsyncMock())
    monkeypatch.setattr(rebooted, "_send_prediction_poll", AsyncMock())

    class Forum:
        threads = [old]
        create_thread = AsyncMock(return_value=SimpleNamespace(thread=new))

        async def archived_threads(self, **kwargs):
            for entry in []:
                yield entry

    monkeypatch.setattr(module.discord, "ForumChannel", Forum)
    forum = Forum()
    bot = SimpleNamespace(get_channel=lambda _: forum, user=SimpleNamespace(id=7))

    async def scenario():
        assert await current.ensure_match_thread(bot, MATCH, 1, None) is new
        forum.threads.append(new)
        assert await rebooted.ensure_match_thread(bot, MATCH, 1, None) is new

    asyncio.run(scenario())
    forum.create_thread.assert_awaited_once()
    kwargs = forum.create_thread.await_args.kwargs
    assert kwargs["name"] == NEW
    assert kwargs["file"] is crest
    assert kwargs["embed"].image.url is None
    assert kwargs["embed"].thumbnail.url == "attachment://opponent-crest.png"
    current._send_prediction_poll.assert_awaited_once_with(new, MATCH)
    rebooted._send_prediction_poll.assert_not_awaited()
    new.send.assert_awaited_once()
    assert new.send.await_args.kwargs["file"].filename == module.BANNER_FILENAME
    edit = new.opener.edit.await_args.kwargs
    assert edit["embeds"][0].image.url is None
    assert edit["embeds"][0].thumbnail.url == "attachment://opponent-crest.png"
    assert [x.filename for x in edit["attachments"]] == ["opponent-crest.png"]
    assert current.match_thread_id == rebooted.match_thread_id == new.id
    assert rebooted.reused_match_thread
    old.send.assert_not_awaited()
    old.edit.assert_not_awaited()



def test_existing_thread_removes_only_the_opener_banner():
    thread = SimpleNamespace(id=3, archived=False, send=AsyncMock())
    setup_forum_messages(thread)
    tracker = module.MatchTracker()
    bot = SimpleNamespace(user=SimpleNamespace(id=7))

    async def scenario():
        await tracker._remove_banner_from_opener(thread, bot)
        await tracker._remove_banner_from_opener(thread, bot)

    asyncio.run(scenario())
    thread.send.assert_not_awaited()
    thread.opener.edit.assert_awaited_once()
    assert thread.opener.embeds[0].image.url is None
    assert thread.opener.embeds[0].thumbnail.url == "attachment://opponent-crest.png"
