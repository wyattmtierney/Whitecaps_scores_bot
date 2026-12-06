"""Starting XI: ESPN parsing, layout, timing and posting."""
import asyncio
import io
from datetime import datetime, timedelta, timezone

from PIL import Image

from whitecaps_bot.apifootball import LineupPlayer, MatchState, TeamLineup
from whitecaps_bot.espn import EspnClient
from whitecaps_bot.lineup import arrange, compose, display_names
from whitecaps_bot.tracker import LINEUP_POLL, LINEUP_TITLE, MatchTracker, compute_poll_delay

KICKOFF = datetime(2026, 12, 6, 3, 30, tzinfo=timezone.utc)
WC, SEA = "Vancouver Whitecaps", "Seattle Sounders FC"


def _match(state="PRE", elapsed=None):
    return MatchState(
        fixture_id=401, home_name=WC, away_name=SEA, home_goals=None, away_goals=None,
        elapsed=elapsed, short_status=state, long_status="", starts_at=KICKOFF,
        venue="BC Place", away_color="5d9741",
    )


def _espn_roster(team, home_away, formation, codes, starters=11):
    return {
        "homeAway": home_away,
        "team": {"displayName": team},
        "formation": formation,
        "roster": [
            {
                "starter": i < starters,
                "jersey": str(i + 1),
                "formationPlace": str(i + 1) if i < starters else "0",
                "athlete": {"displayName": f"{team.split()[0]} Player{i + 1}", "shortName": f"P. Player{i + 1}"},
                "position": {"abbreviation": code},
            }
            for i, code in enumerate(codes)
        ],
    }


CODES_4231 = ["G", "LB", "CD-L", "CD-R", "RB", "DM", "CM", "AM-L", "AM", "AM-R", "F", "M", "D"]
CODES_442 = ["G", "LB", "CD-L", "CD-R", "RB", "LM", "CM-L", "CM-R", "RM", "CF-L", "CF-R"]


def _payload():
    return {"rosters": [
        _espn_roster(WC, "home", "4-2-3-1", CODES_4231),
        _espn_roster(SEA, "away", "4-4-2", CODES_442),
    ]}


def test_parse_lineups_reads_both_teams_starters_and_bench():
    lineups = EspnClient.parse_lineups(_payload())
    wc, sea = lineups
    assert (wc.team_name, wc.formation, len(wc.starters), len(wc.bench)) == (WC, "4-2-3-1", 11, 2)
    assert (sea.team_name, sea.formation, len(sea.starters), len(sea.bench)) == (SEA, "4-4-2", 11, 0)
    assert wc.starters[0].position == "G" and wc.starters[0].formation_place == 1
    assert wc.bench[0].formation_place is None


def test_parse_lineups_handles_missing_or_odd_data():
    assert EspnClient.parse_lineups({}) == []
    odd = {"rosters": [{"team": {"displayName": WC}, "formation": {"name": "3-5-2"},
                        "roster": [{"athlete": {}}, "junk", {"athlete": {"displayName": "A B"}, "formationPlace": "x"}]}]}
    (lu,) = EspnClient.parse_lineups(odd)
    assert lu.formation == "3-5-2" and len(lu.bench) == 1 and lu.bench[0].formation_place is None


def test_arrange_follows_formation_and_sides():
    wc = EspnClient.parse_lineups(_payload())[0]
    rows = [[p.position for p in r] for r in arrange(wc)]
    assert rows == [["G"], ["LB", "CD-L", "CD-R", "RB"], ["DM", "CM"], ["AM-L", "AM", "AM-R"], ["F"]]


def test_arrange_without_formation_groups_by_position():
    wc = EspnClient.parse_lineups(_payload())[0]
    rows = arrange(TeamLineup(wc.team_name, "home", "", wc.starters, ()))
    assert [len(r) for r in rows] == [1, 4, 5, 1]


def test_surname_clash_falls_back_to_short_name():
    a = LineupPlayer("Ryan Gauld", "R. Gauld", "25", "AM", 10, True)
    b = LineupPlayer("Kyle Gauld", "K. Gauld", "8", "CM", 8, True)
    c = LineupPlayer("Brian White", "B. White", "24", "F", 9, True)
    assert display_names([a, b, c]) == {"Ryan Gauld": "R. Gauld", "Kyle Gauld": "K. Gauld", "Brian White": "White"}


def test_graphic_is_portrait_png():
    wc = EspnClient.parse_lineups(_payload())[0]
    img = Image.open(io.BytesIO(compose(wc, _match())))
    assert img.format == "PNG" and img.size == (1080, 1350)


def test_message_has_both_teams_whitecaps_first():
    embeds, files = MatchTracker.build_lineup_message(EspnClient.parse_lineups(_payload()), _match())
    assert [e.title for e in embeds] == [LINEUP_TITLE, "Seattle XI"]
    assert [f.filename for f in files] == ["lineup-whitecaps.png", "lineup-opponent.png"]
    assert "**Formation** 4-2-3-1" in embeds[0].description
    assert "**Bench**" in embeds[0].description
    assert embeds[1].color.value == 0x005595            # Sounder Blue, from the club table


def test_no_post_until_whitecaps_xi_is_complete():
    partial = {"rosters": [_espn_roster(WC, "home", "4-2-3-1", CODES_4231, starters=7)]}
    assert MatchTracker.build_lineup_message(EspnClient.parse_lineups(partial), _match()) is None
    assert MatchTracker.build_lineup_message([], _match()) is None


def test_whitecaps_only_when_opponent_missing():
    only_wc = {"rosters": [_espn_roster(WC, "home", "4-2-3-1", CODES_4231)]}
    embeds, files = MatchTracker.build_lineup_message(EspnClient.parse_lineups(only_wc), _match())
    assert len(embeds) == 1 and len(files) == 1


def test_lineup_window():
    due = MatchTracker.lineup_due
    assert not due(_match(), now=KICKOFF - timedelta(hours=2))
    assert due(_match(), now=KICKOFF - timedelta(minutes=80))
    assert due(_match("IN", elapsed=12))
    assert not due(_match("IN", elapsed=35))
    assert not due(_match("POST", elapsed=90))


def test_polls_every_two_minutes_while_waiting_for_lineups():
    now = KICKOFF - timedelta(minutes=75)
    waiting = compute_poll_delay(_match(), base_seconds=30, fulltime_posted=False, now=now, lineup_pending=True)
    done = compute_poll_delay(_match(), base_seconds=30, fulltime_posted=False, now=now, lineup_pending=False)
    assert waiting == LINEUP_POLL.total_seconds()
    assert done == 600


class _Thread:
    def __init__(self, history=()):
        self.sent = []
        self._history = list(history)

    async def send(self, **kwargs):
        self.sent.append(kwargs)

    def history(self, limit=50):
        async def gen():
            for m in self._history:
                yield m
        return gen()


def _bot(lineups):
    from whitecaps_bot.bot import WhitecapsBot
    from whitecaps_bot.config import Settings

    settings = Settings(
        discord_token="x", discord_guild_id=None, channel_id=None, forum_channel_id=None,
        api_football_key=None, espn_team_id="9727", espn_team_name=WC,
        whitecaps_team_id=1603, poll_interval_seconds=30,
    )
    bot = WhitecapsBot(settings)

    class Api:
        calls = 0

        async def get_lineups(self):
            Api.calls += 1
            return lineups

    bot.api = Api()
    bot._connection.user = type("U", (), {"id": 99})()
    return bot


def test_posts_once_then_stops_looking():
    bot = _bot(EspnClient.parse_lineups(_payload()))
    thread = _Thread()
    asyncio.run(bot._maybe_post_lineups(thread, _match()))
    assert len(thread.sent) == 1 and bot.tracker.lineup_posted
    assert len(thread.sent[0]["files"]) == 2


def test_waits_quietly_while_espn_has_no_lineup():
    bot = _bot([])
    thread = _Thread()
    asyncio.run(bot._maybe_post_lineups(thread, _match()))
    assert thread.sent == [] and not bot.tracker.lineup_posted


def test_restart_does_not_post_lineup_twice():
    import discord

    old = type("M", (), {"author": type("A", (), {"id": 99})(), "embeds": [discord.Embed(title=LINEUP_TITLE)]})()
    bot = _bot(EspnClient.parse_lineups(_payload()))
    thread = _Thread(history=[old])
    asyncio.run(bot._maybe_post_lineups(thread, _match()))
    assert thread.sent == [] and bot.tracker.lineup_posted


def test_new_fixture_resets_lineup_flag():
    tracker = MatchTracker()
    tracker.lineup_posted = True
    tracker.reset_for_new_fixture(999, KICKOFF)
    assert tracker.lineup_posted is False


def test_southsiders_style_and_team_accents():
    from whitecaps_bot import banner
    from whitecaps_bot.lineup import WHITECAPS, palette_for

    img = Image.open(io.BytesIO(compose(EspnClient.parse_lineups(_payload())[0], _match()))).convert("RGB")
    assert all(abs(a - b) <= 24 for a, b in zip(img.getpixel((20, 20)), banner.SS_NAVY))   # navy base
    assert WHITECAPS.bar == (banner.SS_SKY, banner.WHITE)
    sj = palette_for((0x1A, 0x56, 0xC8), "000000")
    assert sj.bar == ((0x1A, 0x56, 0xC8), banner.WHITE)      # black second colour -> white
    rsl = palette_for((0xB3, 0x08, 0x38), "f1c400")
    assert rsl.bar == ((0xB3, 0x08, 0x38), (0xF1, 0xC4, 0x00))
    dark = palette_for((0x10, 0x10, 0x20))
    assert banner._luma(dark.accent) >= 0.32                 # lifted so it reads on navy


def test_opponent_discs_are_in_their_own_colour():
    from whitecaps_bot import banner
    from whitecaps_bot.lineup import WHITECAPS, palette_for

    sj = palette_for((0x1A, 0x56, 0xC8), "000000")
    assert sj.disc == (0x1A, 0x56, 0xC8) and sj.number == banner.WHITE and sj.ring == banner.WHITE
    assert WHITECAPS.disc == banner.SS_OFFWHITE and WHITECAPS.ring == banner.SS_SKY
    # On the rendered graphic, an opponent outfield disc centre is their colour.
    sea_xi = EspnClient.parse_lineups(_payload())[1]
    img = Image.open(io.BytesIO(compose(sea_xi, _match(), palette_for((0x5D, 0x97, 0x41))))).convert("RGB")
    from whitecaps_bot.lineup import PITCH, arrange
    rows = arrange(sea_xi)
    left, top, right, bottom = PITCH
    first_y, last_y = bottom - 118, top + 92
    y = first_y - 1 * (first_y - last_y) / (len(rows) - 1)        # back four
    gap = min((right - left - 80) / 4, 232)
    x = (left + right) / 2 - gap * 1.5
    px = img.getpixel((int(x) - 22, int(y) - 22))               # inside the disc, off the number
    assert all(abs(a - b) <= 26 for a, b in zip(px, (0x5D, 0x97, 0x41))), px



def test_opponent_xi_uses_its_club_palette_and_preserves_named_text():
    from dataclasses import replace

    match = replace(_match(), away_name="San Jose Earthquakes", away_color="003da6", away_alt_color="ffffff")
    payload = {"rosters": [
        _espn_roster(WC, "home", "4-2-3-1", CODES_4231),
        _espn_roster("San Jose Earthquakes", "away", "4-4-2", CODES_442),
    ]}
    lineups = EspnClient.parse_lineups(payload)
    embeds, files = MatchTracker.build_lineup_message(lineups, match)
    assert embeds[1].color.value == 0x000001
    assert "**Starters**" in embeds[1].description
    assert all(player.name in embeds[1].description for player in lineups[1].starters)
    assert files[1].description == "Starting XI poster for San Jose Earthquakes."
    whitecaps, opponent = [Image.open(file.fp) for file in files]
    assert whitecaps.getpixel((5, 5)) != opponent.getpixel((5, 5))
    assert opponent.getpixel((5, 5)) == (0, 0, 0)
    assert opponent.getpixel((800, 5)) == (0, 103, 177)
    from whitecaps_bot.posters import lineup_club_palette
    assert opponent.getpixel((540, 1077)) == lineup_club_palette("000000", "0067B1").ring
    assert opponent.getpixel((540, 1092)) == (0, 0, 0)
    assert whitecaps.getpixel((540, 1077)) != opponent.getpixel((540, 1077))


def test_xi_numbers_choose_high_contrast_on_light_and_dark_team_fills():
    from whitecaps_bot.posters import _lineup_number_colour

    assert _lineup_number_colour((0, 0, 0)) == "#ffffff"
    assert _lineup_number_colour((240, 238, 222)) == "#000000"
    assert _lineup_number_colour((0, 103, 177)) == "#ffffff"



def test_club_accent_is_lifted_only_enough_to_read_on_navy():
    from whitecaps_bot.posters import _lineup_luminance, _lineup_text_accent

    for colour in ((0, 103, 177), (0, 0, 0), (0, 225, 0), (255, 255, 255)):
        accent = _lineup_text_accent(colour)
        assert (_lineup_luminance(accent) + .05) / (_lineup_luminance((17, 23, 43)) + .05) >= 4.5



def test_away_xi_preserves_a_light_opponent_primary_and_exact_team_strips():
    from dataclasses import replace

    match = replace(_match(), home_name="Inter Miami CF", away_name=WC,
                    home_color="ffffff", home_alt_color="ffffff")
    payload = {"rosters": [
        _espn_roster("Inter Miami CF", "home", "", CODES_442),
        _espn_roster(WC, "away", "4-2-3-1", CODES_4231),
    ]}
    lineups = EspnClient.parse_lineups(payload)
    embeds, files = MatchTracker.build_lineup_message(lineups, match)
    assert embeds[0].title == LINEUP_TITLE
    opponent = Image.open(files[1].fp)
    assert opponent.getpixel((5, 5)) == (247, 181, 205)  # pink Miami primary, not an ESPN fallback
    assert opponent.getpixel((800, 5)) == (35, 31, 32)
    assert all(player.name in embeds[1].description for player in lineups[0].starters)


def test_dark_club_outline_is_visible_without_changing_official_strip():
    from whitecaps_bot.posters import _lineup_luminance, lineup_club_palette

    pal = lineup_club_palette("000000", "002455")
    assert pal.bar == ((0, 0, 0), (0, 36, 85))
    navy = _lineup_luminance((17, 23, 43))
    assert (_lineup_luminance(pal.ring) + .05) / (navy + .05) >= 3
