"""Match-day opener: banner image, prediction poll, copy."""
import asyncio
import io
from datetime import datetime, timedelta, timezone

from PIL import Image

from whitecaps_bot import banner
from whitecaps_bot.apifootball import MatchState
from whitecaps_bot.tracker import BANNER_FILENAME, MatchTracker

KICKOFF = datetime(2026, 12, 6, 3, 30, tzinfo=timezone.utc)


def _match(home="Vancouver Whitecaps", away="Seattle Sounders FC", **kw):
    base = dict(
        fixture_id=1, home_name=home, away_name=away, home_goals=None, away_goals=None,
        elapsed=None, short_status="PRE", long_status="", starts_at=KICKOFF,
        venue="BC Place", broadcasts=("Apple TV",),
        home_logo="https://example.test/van.png", away_logo="https://example.test/sea.png",
        home_color="00245d", away_color="5d9741", headline="Western Conference Semifinal",
    )
    base.update(kw)
    return MatchState(**base)


def _png(color=(200, 30, 60, 255)):
    img = Image.new("RGBA", (500, 500), (0, 0, 0, 0))
    img.paste(color, (100, 100, 400, 400))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _near(rgb, target, tol=12):
    return all(abs(a - b) <= tol for a, b in zip(rgb, target))


def _side_colour(img, box):
    """Typical background colour of a patch: the median, which the faint
    stadium lines and grain don't move far."""
    from PIL import ImageStat
    return tuple(int(v) for v in ImageStat.Stat(img.crop(box)).median)


LEFT_PATCH, RIGHT_PATCH = (0, 0, 120, 60), (1160, 0, 1280, 60)


def test_banner_is_a_1280x720_png_with_and_without_crests():
    for crests in ((_png(), _png()), (None, None), (b"not a png", None)):
        img = Image.open(io.BytesIO(banner.compose(_match(), *crests)))
        assert img.format == "PNG" and img.size == (1280, 720)


def test_banner_halves_and_southsiders_band():
    # A non-MLS opponent (Canadian Championship), so ESPN's colour is used.
    img = Image.open(io.BytesIO(banner.compose(_match(away="Pacific FC"), None, None))).convert("RGB")
    # Top corners sit clear of the crests; allow for the drawing and grain.
    assert _near(_side_colour(img, LEFT_PATCH), banner.SS_SKY, tol=30)              # Whitecaps side
    assert _near(_side_colour(img, RIGHT_PATCH), (0x5D, 0x97, 0x41), tol=30)        # ESPN colour
    # Southsiders band: navy, no gold anywhere in it.
    band = img.crop((0, banner.BAND_Y, 1280, 720))
    assert _near(band.getpixel((640, 150)), banner.SS_NAVY, tol=24)
    gold = (0xB8, 0x98, 0x2A)
    assert not any(_near(px, gold, tol=30) for px in band.getdata())


def test_banner_uses_the_southsiders_roundel():
    assert banner.ROUNDEL.exists()
    mark = Image.open(banner.ROUNDEL)
    assert mark.mode == "RGBA" and mark.getchannel("A").getextrema()[0] == 0


def test_whitecaps_stay_on_the_left_when_away():
    away = _match(home="Real Salt Lake", away="Vancouver Whitecaps", home_color="b30838", away_color="00245d")
    img = Image.open(io.BytesIO(banner.compose(away, None, None))).convert("RGB")
    assert _near(_side_colour(img, LEFT_PATCH), banner.SS_SKY, tol=30)
    assert _near(_side_colour(img, RIGHT_PATCH), (0xB3, 0x08, 0x38), tol=30)


def test_banner_keeps_a_navy_blue_opponent_colour():
    # The Whitecaps side is light blue, not navy, so a blue opponent keeps its blue.
    blue = _match(away="Pacific FC", away_color="0d4c92", away_alt_color="000000")
    img = Image.open(io.BytesIO(banner.compose(blue, None, None))).convert("RGB")
    assert _near(_side_colour(img, RIGHT_PATCH), (0x0D, 0x4C, 0x92), tol=30)


def test_opponent_colour_keeps_blues_and_avoids_pale_colours():
    # San Jose as ESPN lists them: blue primary, white alternate -> blue.
    assert banner.opponent_color("003da6", "ffffff") == (0x00, 0x3D, 0xA6)
    # A navy-like blue is kept (it used to be rejected and turned grey).
    assert banner.opponent_color("002a5c", "e31b23") == (0x00, 0x2A, 0x5C)
    # White primary: use the alternate before darkening anything.
    assert banner.opponent_color("ffffff", "d81022") == (0xD8, 0x10, 0x22)
    # Both light: darkened so white text still reads.
    assert banner._luma(banner.opponent_color("ffffff", "")) < 0.6
    # Nothing usable: neutral grey.
    assert banner.opponent_color("", "") == banner.FALLBACK_OPP


def test_render_banner_survives_crest_download_failure(monkeypatch):
    async def boom(session, url):
        return None

    monkeypatch.setattr(banner, "_fetch", boom)
    png = asyncio.run(banner.render_banner(_match()))
    assert png and Image.open(io.BytesIO(png)).size == (1280, 720)


def test_render_banner_returns_none_instead_of_raising(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("font missing")

    async def no_crest(session, url):
        return None

    monkeypatch.setattr(banner, "_fetch", no_crest)
    monkeypatch.setattr(banner, "compose", broken)
    assert asyncio.run(banner.render_banner(_match())) is None


def test_opener_uses_banner_and_round_name():
    embed = MatchTracker.build_prematch_embed(_match(), banner=True)
    assert embed.image.url == f"attachment://{BANNER_FILENAME}"
    # Forum list previews use the thumbnail; keep the opponent crest there.
    assert embed.thumbnail.url == "https://example.test/sea.png"
    assert embed.author.name == "Western Conference Semifinal"  # available without the image
    assert embed.description.startswith("Home at BC Place. Scarves up.")


def test_round_name_shown_in_text_when_banner_missing():
    embed = MatchTracker.build_prematch_embed(_match(), banner=False)
    assert embed.author.name == "Western Conference Semifinal"
    assert "poll" in embed.description


def test_opener_without_banner_keeps_crest_thumbnail():
    embed = MatchTracker.build_prematch_embed(_match(headline=""), banner=False)
    assert not embed.image.url
    assert embed.thumbnail.url == "https://example.test/sea.png"
    assert not embed.author.name  # regular-season match: no round name


def test_away_opener_copy():
    embed = MatchTracker.build_prematch_embed(
        _match(home="Real Salt Lake", away="Vancouver Whitecaps", venue="America First Field")
    )
    assert embed.title == "Match day: Whitecaps at Real Salt Lake"
    assert embed.description.startswith("On the road at America First Field.")


def test_poll_closes_about_an_hour_before_kickoff_and_names_the_opponent():
    # Thread opens 12h before kickoff: 11h poll, closes 1h before.
    poll = MatchTracker.build_prediction_poll(_match(), now=KICKOFF - timedelta(hours=12))
    assert poll.duration == timedelta(hours=11)
    assert [a.text for a in poll.answers] == ["Whitecaps win", "Draw", "Seattle win"]


def test_poll_close_lands_within_half_an_hour_of_target():
    for minutes_before in (150, 200, 389, 431, 719, 725):
        now = KICKOFF - timedelta(minutes=minutes_before)
        closes = now + MatchTracker.build_prediction_poll(_match(), now=now).duration
        gap = KICKOFF - closes
        assert timedelta(minutes=30) <= gap <= timedelta(minutes=90), (minutes_before, gap)


def test_poll_duration_is_within_discord_limits():
    late = MatchTracker.build_prediction_poll(_match(), now=KICKOFF + timedelta(minutes=5))
    early = MatchTracker.build_prediction_poll(_match(), now=KICKOFF - timedelta(days=60))
    assert late.duration == timedelta(hours=1)
    assert early.duration == timedelta(hours=768)


def test_poll_failure_does_not_break_thread():
    class NoPolls:
        async def send(self, **kwargs):
            import discord
            raise discord.HTTPException(type("R", (), {"status": 403, "reason": "Forbidden"})(), "Missing Permissions")

    asyncio.run(MatchTracker()._send_prediction_poll(NoPolls(), _match()))


def test_preview_posts_every_post_type_in_order(monkeypatch):
    from whitecaps_bot import bot as bot_module
    from whitecaps_bot.config import Settings

    async def fake_banner(match):
        return banner.compose(match, None, None)

    monkeypatch.setattr(bot_module, "render_banner", fake_banner)

    class Channel:
        def __init__(self):
            self.sent = []

        async def send(self, content=None, **kwargs):
            self.sent.append((content, kwargs))

    settings = Settings(
        discord_token="x", discord_guild_id=None, channel_id=None, forum_channel_id=None,
        api_football_key=None, espn_team_id="9727", espn_team_name="Vancouver Whitecaps",
        whitecaps_team_id=1603, poll_interval_seconds=30,
    )
    from whitecaps_bot.apifootball import MatchFacts

    class NoFactsApi:
        async def get_match_facts(self, match):
            return MatchFacts()

    channel = Channel()
    for match in (_match(), _match(home="Real Salt Lake", away="Vancouver Whitecaps")):
        channel.sent.clear()
        bot = bot_module.WhitecapsBot(settings)
        bot.api = NoFactsApi()
        asyncio.run(bot.post_preview(channel, match))
        sent = list(channel.sent)
        assert sent.pop(0)[0].startswith("**Preview")
        opener = sent.pop(0)[1]
        assert opener["file"].filename == BANNER_FILENAME
        poll = sent.pop(0)[1]["poll"]
        assert poll.duration == timedelta(hours=1)
        # ESPN had nothing, so the preview says so and shows sample facts.
        assert "ESPN has no head-to-head" in sent.pop(0)[0]
        assert sent.pop(0)[1]["embed"].title == "\U0001f4ca Before kickoff"
        lineup = sent.pop(0)[1]
        assert [f.filename for f in lineup["files"]] == ["lineup-whitecaps.png", "lineup-opponent.png"]
        assert lineup["embeds"][0].title == "\U0001f4cb Starting XI"
        titles = [kw["embed"].title for _, kw in sent]
        assert titles[0].startswith("▶")
        assert titles[1] == "⚽ GOOOAL! Whitecaps lead 1–0"
        assert "Yellow card" in titles[2]
        assert titles[3].startswith("⏸") and "Whitecaps lead 1–0" in titles[3]
        assert titles[4].endswith("score. Level at 1–1")
        assert "Substitution" in titles[5]
        assert titles[6] == "⚽ GOOOAL! Whitecaps lead 2–1"
        assert titles[7] == "\U0001f3c1 Full time. Whitecaps win 2–1"


def test_bc_place_drawing_is_used_and_has_a_fallback(monkeypatch, tmp_path):
    art = Image.open(banner.STADIUM_ART)
    assert art.mode == "L" and art.size == (1280, banner.BAND_Y)
    # Missing asset: the drawn outline stands in, and the banner still renders.
    monkeypatch.setattr(banner, "STADIUM_ART", tmp_path / "missing.png")
    img = Image.open(io.BytesIO(banner.compose(_match(), None, None)))
    assert img.size == (1280, 720)


def _bar_colours(img, cx, y):
    """Colours along the middle of a team bar (left quarter, right quarter)."""
    return img.getpixel((int(cx - 75), int(y + 5))), img.getpixel((int(cx + 75), int(y + 5)))


def test_opponent_bar_is_white_plus_their_second_colour():
    W = 1280
    name_y = int(banner.BAND_Y * 0.83)
    rx = int(W * 0.77)
    # Non-MLS opponents, so ESPN's colours are used: green and blue.
    sea = _match(away="Pacific FC", away_color="5d9741", away_alt_color="005595")
    img = Image.open(io.BytesIO(banner.compose(sea, None, None))).convert("RGB")
    left, right = _bar_colours(img, rx, name_y + 30)
    assert _near(left, banner.WHITE, tol=26) and _near(right, (0x00, 0x55, 0x95), tol=26)
    # No usable second colour: white + their primary, never a single white stripe.
    sj = _match(away="Cavalry FC", away_color="1a56c8", away_alt_color="")
    img = Image.open(io.BytesIO(banner.compose(sj, None, None))).convert("RGB")
    left, right = _bar_colours(img, rx, name_y + 30)
    assert _near(left, banner.WHITE, tol=26) and _near(right, (0x1A, 0x56, 0xC8), tol=26)
    # Keyline: white just below the primary half so it shows on its own colour.
    assert _near(img.getpixel((rx + 75, name_y + 30 + 12)), banner.WHITE, tol=26)



def test_san_jose_uses_official_colours_not_espn():
    """ESPN sends 003da6 / ffffff; the club table says black / blue (0067B1)."""
    name_y = int(banner.BAND_Y * 0.83)
    rx = int(1280 * 0.77)
    sj = _match(away="San Jose Earthquakes", away_color="003da6", away_alt_color="ffffff")
    img = Image.open(io.BytesIO(banner.compose(sj, None, None))).convert("RGB")
    assert _near(_side_colour(img, RIGHT_PATCH), (0, 0, 0), tol=30)
    left, right = _bar_colours(img, rx, name_y + 30)
    assert _near(left, banner.WHITE, tol=26)
    assert _near(right, (0x00, 0x67, 0xB1), tol=26), right
