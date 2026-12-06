from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import aiohttp
import discord

from whitecaps_bot import posters
from whitecaps_bot.apifootball import (
    CardEvent,
    KeyEvent,
    MatchFacts,
    MatchState,
    StandingsEntry,
    SubstitutionEvent,
    TeamLineup,
)
from whitecaps_bot.posters import render_banner
from whitecaps_bot.banner import LOGO_TIMEOUT, _fetch, opponent_color
from whitecaps_bot.club_colours import team_colours

PST = ZoneInfo("America/Vancouver")
logger = logging.getLogger("whitecaps_bot.tracker")

# Only create a thread if the match is within this window of kickoff.
THREAD_CREATION_WINDOW = timedelta(hours=12)

# Two fixtures from different data providers are the same match if their
# kickoff times are this close.
SAME_MATCH_TOLERANCE = timedelta(hours=3)

# Adaptive polling. Fast polling (POLL_INTERVAL_SECONDS, default 30s) is only
# needed around and during a match; the rest of the time the bot just needs to
# notice schedule changes and open the match thread on time.
FAST_POLL_LEAD = timedelta(minutes=30)      # switch to fast polling this long before kickoff
LIVE_POLL_LEAD = timedelta(minutes=5)       # switch to live (10s) polling this long before kickoff
MATCH_DAY_POLL = timedelta(minutes=10)      # inside the thread window, before fast polling
IDLE_POLL = timedelta(minutes=30)           # no match soon, or match finished and posted


def compute_poll_delay(
    match: MatchState | None,
    *,
    base_seconds: float,
    fulltime_posted: bool,
    live_seconds: float | None = None,
    now: datetime | None = None,
    lineup_pending: bool = False,
) -> float:
    """Seconds to wait before the next poll, based on where the match is.

    - Live, within 5 min of kickoff, overdue kickoff, or finished but full
      time not yet posted: live interval (default 10s via settings).
    - 5-30 min before kickoff: base interval (30s).
    - Inside the 12h thread window: every 10 min.
    - Further out: every 30 min, but waking exactly when the thread window
      opens so the match thread is still created on time.
    Never returns less than the live interval.
    """
    now = now or datetime.now(timezone.utc)
    base = timedelta(seconds=base_seconds)
    live = timedelta(seconds=live_seconds) if live_seconds is not None else base
    live = min(live, base)

    if match is None:
        delay = IDLE_POLL
    elif match.state == "in":
        delay = live
    elif match.state == "post":
        delay = IDLE_POLL if fulltime_posted else live
    elif match.starts_at is None:
        delay = MATCH_DAY_POLL
    else:
        until_kickoff = match.starts_at - now
        if until_kickoff <= LIVE_POLL_LEAD:
            delay = live
        elif until_kickoff <= FAST_POLL_LEAD:
            delay = min(base, until_kickoff - LIVE_POLL_LEAD)
        else:
            until_window = until_kickoff - THREAD_CREATION_WINDOW
            regular = MATCH_DAY_POLL if until_window <= timedelta(0) else IDLE_POLL
            if lineup_pending and until_kickoff <= LINEUP_WINDOW:
                # Lineups usually land 60-75 min before kickoff; look often.
                regular = min(regular, LINEUP_POLL)
            delay = min(regular, until_kickoff - FAST_POLL_LEAD)
            if until_window > timedelta(0):
                delay = min(delay, until_window)

    return max(delay, live).total_seconds()


WHITECAPS_BLUE = 0x002F6C
WHITECAPS_TEAL = 0x009CDE
WIN_GREEN = 0x2ECC71
LOSS_RED = 0xE74C3C
DRAW_GRAY = 0x95A5A6
YELLOW_CARD_COLOR = 0xFFCC00
RED_CARD_COLOR = 0xFF0000
FOOTER = "Data: ESPN"
BANNER_FILENAME = "matchday.png"
BANNER_DESCRIPTION = "Matchday poster with a line drawing of BC Place."
FORUM_CREST_FILENAME = "opponent-crest.png"
POLL_CLOSE_BEFORE_KICKOFF = timedelta(hours=1)
LINEUP_TITLE = "\U0001f4cb Starting XI"
LINEUP_WINDOW = timedelta(minutes=90)   # start looking for lineups this long before kickoff
LINEUP_POLL = timedelta(minutes=2)      # how often to look until they appear
LINEUP_LATE_LIMIT = 20                  # still post a missed lineup up to this minute
RED_CARD_LABEL = "\U0001f7e5 Red"
YELLOW_CARD_LABEL = "\U0001f7e8 Yellow"

# Short display names for MLS teams (keeps standings compact on mobile).
_SHORT_NAMES: dict[str, str] = {
    "Atlanta United FC": "Atlanta",
    "Austin FC": "Austin",
    "CF Montréal": "Montreal",
    "Charlotte FC": "Charlotte",
    "Chicago Fire FC": "Chicago",
    "Colorado Rapids": "Colorado",
    "Columbus Crew": "Columbus",
    "D.C. United": "D.C. United",
    "FC Cincinnati": "Cincinnati",
    "FC Dallas": "FC Dallas",
    "Houston Dynamo FC": "Houston",
    "Inter Miami CF": "Inter Miami",
    "LA Galaxy": "LA Galaxy",
    "Los Angeles FC": "LAFC",
    "Minnesota United FC": "Minnesota",
    "Nashville SC": "Nashville",
    "New England Revolution": "New England",
    "New York City FC": "NYCFC",
    "New York Red Bulls": "NY Red Bulls",
    "Orlando City SC": "Orlando",
    "Philadelphia Union": "Philadelphia",
    "Portland Timbers": "Portland",
    "Real Salt Lake": "Real Salt Lake",
    "San Diego FC": "San Diego",
    "San Jose Earthquakes": "San Jose",
    "Seattle Sounders FC": "Seattle",
    "Sporting Kansas City": "Sporting KC",
    "St. Louis City SC": "St. Louis",
    "Toronto FC": "Toronto",
    "Vancouver Whitecaps FC": "Whitecaps",
    "Vancouver Whitecaps": "Whitecaps",
}


def _abbrev(name: str) -> str:
    """Return a short team abbreviation from the team name."""
    words = [w for w in name.split() if w.lower() not in ("fc", "sc", "cf", "the")]
    if len(words) >= 2:
        return "".join(w[0] for w in words[-2:]).upper()
    return name[:3].upper()


def _opponent_crest(match: MatchState) -> tuple[str, str]:
    if _is_whitecaps(match.home_name):
        return match.away_name, match.away_logo
    return match.home_name, match.home_logo


async def _forum_crest_file(name: str, url: str) -> discord.File | None:
    """Offer the opponent crest as the forum opener's only image attachment."""
    source = urlparse(url)
    if source.scheme != "https" or source.hostname not in {
        "a.espncdn.com", "a1.espncdn.com", "a2.espncdn.com", "media.api-sports.io",
    }:
        return None
    async with aiohttp.ClientSession(timeout=LOGO_TIMEOUT) as http:
        art = await _fetch(http, url)
    if not art or len(art) > 1_000_000 or not art.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    return discord.File(io.BytesIO(art), filename=FORUM_CREST_FILENAME, description=f"{name} crest")


def _set_forum_crest(embed: discord.Embed, url: str, file: discord.File | None) -> None:
    embed.set_thumbnail(url=None)
    embed.set_image(url=f"attachment://{FORUM_CREST_FILENAME}" if file else (url or None))


def _banner_file(png: bytes) -> discord.File:
    return discord.File(io.BytesIO(png), filename=BANNER_FILENAME,
                        description=BANNER_DESCRIPTION)


def _is_whitecaps(name: str) -> bool:
    return "whitecaps" in name.lower() or "vancouver" in name.lower()


def _team_side(team_name: str, match: MatchState) -> str | None:
    """Return "home" or "away" for an event's team name, or None if unclear."""
    name = (team_name or "").casefold().strip()
    if not name:
        return None
    if name == (match.home_name or "").casefold().strip():
        return "home"
    if name == (match.away_name or "").casefold().strip():
        return "away"
    if _is_whitecaps(name):
        if _is_whitecaps(match.home_name or "") and not _is_whitecaps(match.away_name or ""):
            return "home"
        if _is_whitecaps(match.away_name or "") and not _is_whitecaps(match.home_name or ""):
            return "away"
    return None


class MatchTracker:
    def __init__(self):
        self.current_fixture_id: int | None = None
        self.current_starts_at: datetime | None = None
        self.match_thread_id: int | None = None
        self.refreshing_existing_opener = False
        # Score shown in the last goal post. ESPN's event feed can list a goal
        # before its scoreboard counts it, so goal posts build on this rather
        # than trusting whatever the scoreboard says at that moment.
        self.displayed_score: tuple[int, int] = (0, 0)
        # Own goals the scoreboard hasn't caught up to yet: dedupe key -> first seen.
        self.held_goal_since: dict[str, datetime] = {}
        # Starting XI post: done for this fixture, or found already in the thread.
        self.lineup_posted = False
        self.last_score: tuple[int | None, int | None] | None = None
        self.last_state: str | None = None
        self.last_score_post_time: datetime | None = None
        self.posted_event_keys: set[str] = set()
        self.halftime_posted: bool = False
        self.fulltime_posted: bool = False
        # Tracks fixture IDs that already have a forum thread (persists across resets)
        self._threads_created_for: set[int] = set()

    @staticmethod
    def build_thread_title(match: MatchState) -> str:
        if match.starts_at is None:
            date_text = "TBD"
        else:
            local_date = match.starts_at.astimezone(PST)
            date_text = local_date.strftime("%B %-d, %Y")

        if _is_whitecaps(match.home_name):
            return f"{match.away_name} @ Vancouver Whitecaps - {date_text}"
        return f"Vancouver Whitecaps @ {match.home_name} - {date_text}"

    # ── Embed design ────────────────────────────────────────────────────────
    # One system for every post:
    #   author line  = the minute, small, above the title (in-match posts only)
    #   title        = the headline; when the score changed, the score is in it
    #   description  = who, then the full scoreline in home–away order
    #   colour       = how the Whitecaps stand for score posts (lead / level /
    #                  trail), card colours for cards, navy for everything else
    #   one emoji at most, at the start of the title, as the post-type marker
    #   footer       = data source only; Discord shows the time

    @staticmethod
    def _finish(embed: discord.Embed, minute: int | None = None) -> discord.Embed:
        if minute is not None:
            embed.set_author(name=f"{minute}'")
        embed.set_footer(text=FOOTER)
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def _wc_perspective(match: MatchState, score: tuple[int | None, int | None]) -> tuple[int, int] | None:
        """(Whitecaps goals, opponent goals), or None if the score isn't known."""
        home, away = score
        if home is None or away is None:
            return None
        return (home, away) if _is_whitecaps(match.home_name) else (away, home)

    @staticmethod
    def _state_color(wc_opp: tuple[int, int] | None) -> int:
        if wc_opp is None:
            return WHITECAPS_BLUE
        wc, opp = wc_opp
        return WIN_GREEN if wc > opp else LOSS_RED if opp > wc else DRAW_GRAY

    @staticmethod
    def _state_phrase(wc_opp: tuple[int, int]) -> str:
        wc, opp = wc_opp
        if wc > opp:
            return f"Whitecaps lead {wc}\u2013{opp}"
        if opp > wc:
            return f"Whitecaps trail {wc}\u2013{opp}"
        return f"Level at {wc}\u2013{opp}"

    @staticmethod
    def _scoreline(match: MatchState, score: tuple[int | None, int | None] | None = None) -> str:
        home, away = score if score is not None else (match.home_goals, match.away_goals)
        if home is None or away is None:
            return f"{match.home_name} vs {match.away_name}"
        return f"{match.home_name} **{home}\u2013{away}** {match.away_name}"

    @staticmethod
    def _opponent(match: MatchState) -> str:
        name = match.away_name if _is_whitecaps(match.home_name) else match.home_name
        return _SHORT_NAMES.get(name, name)

    @classmethod
    def _goal_embed(
        cls,
        match: MatchState,
        score: tuple[int | None, int | None] | None,
        whitecaps_scored: bool | None,
        who: str,
        minute: int | None,
        own_goal: bool = False,
    ) -> discord.Embed:
        """Shared layout for every goal post."""
        wc_opp = cls._wc_perspective(match, score) if score is not None else None
        if own_goal:
            head = "Own goal"
        elif whitecaps_scored is False:
            head = f"{cls._opponent(match)} score"
        else:
            head = "\u26bd GOOOAL!"
        if wc_opp is not None:
            joiner = " " if head.endswith("!") else ". "
            title = f"{head}{joiner}{cls._state_phrase(wc_opp)}"
            body = f"{who}\n\n{cls._scoreline(match, score)}" if who else cls._scoreline(match, score)
        else:
            title = head
            body = f"{who}\n\n_Score updating\u2026_" if who else "_Score updating\u2026_"
        embed = discord.Embed(title=title, description=body, color=cls._state_color(wc_opp))
        return cls._finish(embed, minute)

    @staticmethod
    def build_prematch_embed(match: MatchState, banner: bool = False) -> discord.Embed:
        """Build the match-day thread opener.

        With ``banner=True`` the embed also shows the attached ``matchday.png``
        (see banner.py) as its large image.
        """
        home = _is_whitecaps(match.home_name)
        opp_name = match.away_name if home else match.home_name
        opp_logo = match.away_logo if home else match.home_logo
        # If name matching missed and we picked the Whitecaps logo, use the other one.
        if not opp_logo or _is_whitecaps(opp_name):
            opp_logo = match.home_logo if home else match.away_logo

        title = f"Match day: Whitecaps vs {opp_name}" if home else f"Match day: Whitecaps at {opp_name}"
        venue = match.venue or ("BC Place" if home else "")
        if home:
            opener = f"Home at {venue}. Scarves up." if venue else "Home match. Scarves up."
        else:
            opener = f"On the road at {venue}. Be loud from here." if venue else "On the road. Be loud from here."

        lines = [opener, ""]
        if match.starts_at:
            ts = int(match.starts_at.timestamp())
            lines.append(f"**Kickoff** <t:{ts}:F>, <t:{ts}:R>")
        if match.broadcasts:
            lines.append(f"**Watch** {' / '.join(match.broadcasts)}")
        lines.append("")
        lines.append("Call it in the poll below. **#VWFC**")

        embed = discord.Embed(title=title, description="\n".join(lines), color=WHITECAPS_BLUE)
        if match.headline:
            embed.set_author(name=match.headline)
        # The thumbnail is what the forum list shows next to each thread, so
        # it stays even when the banner is attached.
        if opp_logo:
            embed.set_thumbnail(url=opp_logo)
        if banner:
            embed.set_image(url=f"attachment://{BANNER_FILENAME}")
        return MatchTracker._finish(embed)

    @staticmethod
    def build_prediction_poll(match: MatchState, now: datetime | None = None) -> discord.Poll:
        """One-tap prediction poll that closes about an hour before kickoff."""
        now = now or datetime.now(timezone.utc)
        home = _is_whitecaps(match.home_name)
        opp = _SHORT_NAMES.get(match.away_name if home else match.home_name,
                               match.away_name if home else match.home_name)
        hours = 24
        if match.starts_at is not None:
            # Aim to close POLL_CLOSE_BEFORE_KICKOFF ahead of kickoff. Discord
            # polls run in whole hours (1 to 768), so round to the nearest hour:
            # the poll closes within 30 minutes either side of that target.
            seconds = (match.starts_at - POLL_CLOSE_BEFORE_KICKOFF - now).total_seconds()
            hours = max(1, min(768, round(seconds / 3600)))
        poll = discord.Poll(question="How does this one end?", duration=timedelta(hours=hours))
        poll.add_answer(text="Whitecaps win", emoji="\U0001f535")
        poll.add_answer(text="Draw", emoji="\u26aa")
        poll.add_answer(text=f"{opp} win", emoji="\U0001f534")
        return poll

    @staticmethod
    def build_facts_embed(facts: MatchFacts, match: MatchState) -> discord.Embed | None:
        """Head-to-head, odds and availability; only the sections ESPN gave us."""
        if facts.empty:
            return None
        wc_home = _is_whitecaps(match.home_name)
        opp_full = match.away_name if wc_home else match.home_name
        opp = _SHORT_NAMES.get(opp_full, opp_full)

        def clip(text: str) -> str:
            return text if len(text) <= 1024 else text[:1020].rsplit("\n", 1)[0] + "\n\u2026"

        embed = discord.Embed(title="\U0001f4ca Before kickoff", color=WHITECAPS_BLUE)
        if facts.h2h:
            form = " ".join(g.result for g in facts.h2h)
            wins = sum(g.result == "W" for g in facts.h2h)
            draws = sum(g.result == "D" for g in facts.h2h)
            losses = sum(g.result == "L" for g in facts.h2h)
            lines = [f"Last {len(facts.h2h)}: **{form}** ({wins}W {draws}D {losses}L)"]
            for g in facts.h2h:
                comp = f" ({g.competition})" if g.competition else ""
                lines.append(f"{g.date}  {g.at_vs} {_SHORT_NAMES.get(g.opponent, g.opponent)} "
                             f"**{g.wc_goals}\u2013{g.opp_goals}** {g.result}{comp}")
            embed.add_field(name="Head to head", value=clip("\n".join(lines)), inline=False)
        if facts.odds:
            o = facts.odds
            parts = [f"Whitecaps **{o.whitecaps}**"]
            if o.draw:
                parts.append(f"Draw **{o.draw}**")
            parts.append(f"{opp} **{o.opponent}**")
            value = " \u00b7 ".join(parts)
            if o.over_under:
                value += f"\nTotal goals line: {o.over_under}"
            embed.add_field(name=f"Odds ({o.provider})" if o.provider else "Odds", value=value, inline=False)
        if facts.absences_reported:
            lines = []
            for team in facts.absences_reported:
                out = [a for a in facts.absences if a.team == team]
                short = _SHORT_NAMES.get(team, team)
                if out:
                    names = ", ".join(
                        f"{a.player} ({', '.join(x for x in (a.status, a.detail) if x)})" if (a.status or a.detail)
                        else a.player
                        for a in out
                    )
                    lines.append(f"**{short}** {names}")
                else:
                    lines.append(f"**{short}** None reported")
            embed.add_field(name="Availability", value=clip("\n".join(lines)), inline=False)
        return MatchTracker._finish(embed)

    @staticmethod
    def lineup_due(match: MatchState, now: datetime | None = None) -> bool:
        """Is it time to look for (or still worth posting) the lineups?"""
        now = now or datetime.now(timezone.utc)
        if match.state == "pre":
            return match.starts_at is not None and match.starts_at - now <= LINEUP_WINDOW
        if match.state == "in":
            return (match.elapsed or 0) <= LINEUP_LATE_LIMIT
        return False

    @staticmethod
    def build_lineup_message(
        lineups: list[TeamLineup], match: MatchState
    ) -> tuple[list[discord.Embed], list[discord.File]] | None:
        """Both teams' Starting XI graphics in one message, Whitecaps first.

        Returns None until the Whitecaps have a full XI listed.
        """
        ours = next((lu for lu in lineups if _is_whitecaps(lu.team_name)), None)
        if ours is None or len(ours.starters) != 11:
            return None
        theirs = next((lu for lu in lineups if lu is not ours and len(lu.starters) == 11), None)

        def player_label(player):
            return f"{player.name} ({player.jersey})" if player.jersey else player.name

        entries = [(ours, "lineup-whitecaps.png", LINEUP_TITLE, WHITECAPS_BLUE)]
        if theirs is not None:
            wc_home = _is_whitecaps(match.home_name)
            primary, alternate = team_colours(
                theirs.team_name, match.away_color if wc_home else match.home_color,
                match.away_alt_color if wc_home else match.home_alt_color,
            )
            r, g, b = opponent_color(primary, alternate)
            colour = max(1, (r << 16) | (g << 8) | b)
            short = _SHORT_NAMES.get(theirs.team_name, theirs.team_name)
            entries.append((theirs, "lineup-opponent.png", f"{short} XI", colour))

        embeds, files = [], []
        for lineup, filename, title, colour in entries:
            lines = [f"**Formation** {lineup.formation}"] if lineup.formation else []
            lines.extend(("**Starters**", ", ".join(map(player_label, lineup.starters))))
            if lineup.bench:
                lines.extend(("**Bench**", ", ".join(map(player_label, lineup.bench))))
            embed = MatchTracker._finish(discord.Embed(
                title=title, description="\n".join(lines), color=colour,
            ))
            file = posters.attachment(posters.starting_xi, filename,
                                      f"Starting XI poster for {lineup.team_name}.", lineup)
            if file:
                embed.set_image(url=f"attachment://{filename}")
                files.append(file)
            embeds.append(embed)
        return embeds, files

    @staticmethod
    def build_kickoff_embed(match: MatchState) -> discord.Embed:
        """Build the kickoff post."""
        embed = discord.Embed(
            title="\u25b6\ufe0f Kickoff",
            description=f"{match.home_name} vs {match.away_name} is underway.",
            color=WHITECAPS_BLUE,
        )
        return MatchTracker._finish(embed)

    @staticmethod
    def build_key_event_embed(
        event: KeyEvent,
        match: MatchState,
        score: tuple[int, int] | None | object = ...,
    ) -> discord.Embed:
        """Build an embed for any key event type.

        ``score`` overrides the scoreboard for goal posts: a (home, away) tuple,
        or None to leave the score out because it isn't known yet.
        """
        if score is ...:
            score = (match.home_goals, match.away_goals)

        if event.event_type in ("goal", "penalty_goal", "own_goal"):
            who = f"**{event.player_name}**" if event.player_name not in ("", "Unknown") else "_Scorer to follow_"
            if event.event_type == "penalty_goal":
                who += " (penalty)"
            if event.event_type == "own_goal":
                who += f" ({event.team_name})"
            elif event.detail:
                who += f"\nAssist: {event.detail}"
            whitecaps_scored = None if event.event_type == "own_goal" else _is_whitecaps(event.team_name)
            return MatchTracker._goal_embed(
                match, score, whitecaps_scored, who, event.elapsed,
                own_goal=event.event_type == "own_goal",
            )

        team = _SHORT_NAMES.get(event.team_name, event.team_name)
        if event.event_type == "penalty_miss":
            embed = discord.Embed(
                title=f"\u274c Penalty missed, {team}",
                description=f"**{event.player_name}**",
                color=WHITECAPS_BLUE,
            )
        elif event.event_type in ("red_card", "yellow_card"):
            red = event.event_type == "red_card"
            embed = discord.Embed(
                title=f"{RED_CARD_LABEL if red else YELLOW_CARD_LABEL} card, {team}",
                description=f"**{event.player_name}**",
                color=RED_CARD_COLOR if red else YELLOW_CARD_COLOR,
            )
        elif event.event_type == "substitution":
            embed = MatchTracker._sub_body(team, event.player_name, event.detail)
        elif event.event_type == "var":
            embed = discord.Embed(
                title=f"\U0001f4fa VAR check, {team}",
                description=event.text or "Video review in progress",
                color=WHITECAPS_BLUE,
            )
        else:
            embed = discord.Embed(
                title=f"{event.event_type.replace('_', ' ').capitalize()}, {team}",
                description=event.text,
                color=WHITECAPS_BLUE,
            )
        return MatchTracker._finish(embed, event.elapsed)

    @staticmethod
    def _sub_body(team: str, player_on: str, player_off: str) -> discord.Embed:
        return discord.Embed(
            title=f"\U0001f501 Substitution, {team}",
            description=f"On: **{player_on}**\nOff: {player_off}",
            color=WHITECAPS_BLUE,
        )

    @staticmethod
    def build_live_score_embed(match: MatchState) -> discord.Embed:
        """Periodic score check-in during live play (not a goal announcement)."""
        wc_opp = MatchTracker._wc_perspective(match, (match.home_goals, match.away_goals))
        title = MatchTracker._state_phrase(wc_opp) if wc_opp else "Score check"
        embed = discord.Embed(
            title=title,
            description=MatchTracker._scoreline(match),
            color=MatchTracker._state_color(wc_opp),
        )
        return MatchTracker._finish(embed, match.elapsed)

    @staticmethod
    def build_score_embed(
        match: MatchState,
        previous: tuple[int | None, int | None] | None = None,
    ) -> discord.Embed:
        """Goal post when the scoreboard moved but the goal feed has no scorer yet."""
        whitecaps_scored = None
        if previous is not None:
            before = MatchTracker._wc_perspective(match, previous)
            after = MatchTracker._wc_perspective(match, (match.home_goals, match.away_goals))
            if before and after:
                whitecaps_scored = after[0] > before[0]
        return MatchTracker._goal_embed(
            match, (match.home_goals, match.away_goals), whitecaps_scored,
            "_Scorer to follow_", match.elapsed,
        )

    @staticmethod
    def build_sub_embed(sub: SubstitutionEvent) -> discord.Embed:
        """Build a substitution alert embed."""
        team = _SHORT_NAMES.get(sub.team_name, sub.team_name)
        return MatchTracker._finish(MatchTracker._sub_body(team, sub.player_in, sub.player_out), sub.elapsed)

    @staticmethod
    def final_details(match: MatchState) -> tuple[str, str]:
        """Result label and separate shootout score for text and artwork."""
        home_pk, away_pk = match.home_shootout, match.away_shootout
        wc_opp = MatchTracker._wc_perspective(match, (match.home_goals, match.away_goals))
        if home_pk is not None and away_pk is not None and home_pk != away_pk:
            winner = match.home_name if home_pk > away_pk else match.away_name
            label = "Whitecaps win" if _is_whitecaps(winner) else f"{winner} win"
            return f"{label} on penalties", f"Penalties: {match.home_name} {home_pk}–{away_pk} {match.away_name}"
        if match.has_shootout:
            return "Shootout result unavailable", ""
        if wc_opp is None:
            return "Final score unavailable", ""
        wc, opp = wc_opp
        if wc == opp:
            # A level match score alone cannot establish a draw or advancement.
            return f"Level {wc}–{opp}", ""
        result = "Whitecaps win" if wc > opp else "Whitecaps lose"
        return f"{result} {wc}–{opp}", ""

    @staticmethod
    def build_final_embed(match: MatchState) -> discord.Embed:
        verdict, penalties = MatchTracker.final_details(match)
        body = MatchTracker._scoreline(match)
        if penalties:
            body += f"\n{penalties}"
        outcome = (match.home_shootout, match.away_shootout) if penalties else (match.home_goals, match.away_goals)
        wc_opp = MatchTracker._wc_perspective(match, outcome)
        embed = discord.Embed(title=f"🏁 Full time. {verdict}", description=body,
                              color=MatchTracker._state_color(wc_opp))
        return MatchTracker._finish(embed)

    @staticmethod
    def build_card_embed(card: CardEvent) -> discord.Embed:
        """Build a yellow/red card alert embed."""
        red = card.card_type == "Red Card"
        team = _SHORT_NAMES.get(card.team_name, card.team_name)
        embed = discord.Embed(
            title=f"{RED_CARD_LABEL if red else YELLOW_CARD_LABEL} card, {team}",
            description=f"**{card.player_name}**",
            color=RED_CARD_COLOR if red else YELLOW_CARD_COLOR,
        )
        return MatchTracker._finish(embed, card.elapsed)

    @staticmethod
    def build_halftime_embed(match: MatchState) -> discord.Embed:
        """Build the half time post."""
        wc_opp = MatchTracker._wc_perspective(match, (match.home_goals, match.away_goals))
        title = "\u23f8\ufe0f Half time"
        if wc_opp is not None:
            title += f". {MatchTracker._state_phrase(wc_opp)}"
        embed = discord.Embed(
            title=title,
            description=MatchTracker._scoreline(match),
            color=WHITECAPS_BLUE,
        )
        return MatchTracker._finish(embed)

    @staticmethod
    def build_upcoming_embed(matches: list[MatchState]) -> discord.Embed:
        """Build an upcoming schedule embed for the next few matches."""
        embed = discord.Embed(
            title="\U0001f4c5 Upcoming Whitecaps Matches",
            color=WHITECAPS_BLUE,
        )

        lines: list[str] = []
        for i, match in enumerate(matches[:5], 1):
            if _is_whitecaps(match.home_name):
                matchup = f"vs **{match.away_name}** (HOME)"
            else:
                matchup = f"@ **{match.home_name}** (AWAY)"

            parts = [f"**{i}.** {matchup}"]

            if match.starts_at:
                ts = int(match.starts_at.timestamp())
                parts.append(f"\u2003\u23f0 <t:{ts}:F> (<t:{ts}:R>)")

            if match.venue:
                parts.append(f"\u2003\U0001f3df\ufe0f {match.venue}")

            if match.broadcasts:
                parts.append(f"\u2003\U0001f4fa {' / '.join(match.broadcasts)}")

            lines.append("\n".join(parts))

        embed.description = "\n\n".join(lines) if lines else "No upcoming matches found."
        embed.set_footer(text=FOOTER)
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_standings_embed(entries: list[StandingsEntry]) -> discord.Embed:
        """Build a compact MLS standings table embed."""
        embed = discord.Embed(
            title="\U0001f3c6 MLS Standings",
            color=WHITECAPS_BLUE,
        )

        header = f"{'#':>2} {'Team':<14s} {'GP':>2} {'W':>2} {'D':>1} {'L':>1} {'Pts':>3}"
        divider = "\u2500" * len(header)
        lines = [header, divider]

        for entry in entries:
            is_wc = _is_whitecaps(entry.team_name)
            marker = "\u25b8" if is_wc else " "
            short = _SHORT_NAMES.get(entry.team_name, entry.team_name)[:14]
            lines.append(
                f"{marker}{entry.rank:>2} {short:<14s} {entry.played:>2} {entry.wins:>2} "
                f"{entry.draws:>1} {entry.losses:>1} {entry.points:>3}"
            )

        embed.description = f"```\n{chr(10).join(lines)}\n```"
        embed.set_footer(text=FOOTER)
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_help_embed(prefix: str = "/") -> discord.Embed:
        """Build a help embed listing all available commands."""
        embed = discord.Embed(
            title="\U0001f1e8\U0001f1e6 Whitecaps Bot Commands",
            color=WHITECAPS_BLUE,
        )

        cmds = [
            (f"{prefix}live", "Start live Whitecaps match updates in this channel"),
            (f"{prefix}stop", "Stop live Whitecaps match updates"),
            (f"{prefix}status", "Show current Whitecaps match status"),
            (f"{prefix}upcoming", "Show upcoming Whitecaps matches"),
            (f"{prefix}standings", "Show MLS standings"),
            (f"{prefix}preview", "Post sample match posts here (server managers)"),
            (f"{prefix}help", "Show this help message"),
        ]

        lines: list[str] = []
        for i, (cmd, desc) in enumerate(cmds, 1):
            parts = [f"**{i}.** \U0001f539 **{cmd}**"]
            parts.append(f"\u2003\U0001f4ac {desc}")
            lines.append("\n".join(parts))

        embed.description = "\n\n".join(lines)
        embed.set_footer(text=FOOTER)
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    def is_same_match(self, match: MatchState) -> bool:
        """True if ``match`` is the match already being tracked.

        ESPN and API-Football use different IDs for the same match, so an ID
        change alone doesn't mean a new match: when the IDs differ, compare
        kickoff times instead (the Whitecaps can't play twice within 3 hours).
        Without this, an ESPN blip mid-match reset all state and every event
        was reposted once ESPN came back.
        """
        if self.current_fixture_id is None:
            return False
        if match.fixture_id == self.current_fixture_id:
            return True
        if self.current_starts_at is None or match.starts_at is None:
            return False
        return abs(match.starts_at - self.current_starts_at) <= SAME_MATCH_TOLERANCE

    def reset_for_new_fixture(self, fixture_id: int, starts_at: datetime | None = None) -> None:
        """Atomically reset all per-match tracking state for a new fixture."""
        self.current_fixture_id = fixture_id
        self.current_starts_at = starts_at
        self.last_score = None
        self.last_state = None
        self.last_score_post_time = None
        self.posted_event_keys.clear()
        self.halftime_posted = False
        self.lineup_posted = False
        self.fulltime_posted = False
        self.match_thread_id = None
        self.refreshing_existing_opener = False
        self.displayed_score = (0, 0)
        self.held_goal_since.clear()

    def goal_score(self, event: KeyEvent, match: MatchState) -> tuple[int, int] | None:
        """Score to show on a goal post, or None if it can't be known yet.

        Uses the scoreboard when it is already ahead of the last posted score.
        Otherwise adds this goal to the last posted score for the scorer's
        team. Own goals return None while the scoreboard lags, because ESPN
        doesn't reliably say which team an own goal counts for.
        """
        board = (match.home_goals or 0, match.away_goals or 0)
        shown = self.displayed_score
        if sum(board) < sum(shown):
            # A goal was taken back (VAR); follow the scoreboard down.
            shown = board
        side = None
        if event.event_type in ("goal", "penalty_goal"):
            side = _team_side(event.team_name, match)
        if side is not None:
            candidate = (shown[0] + 1, shown[1]) if side == "home" else (shown[0], shown[1] + 1)
            if sum(board) <= sum(shown) or (candidate[0] <= board[0] and candidate[1] <= board[1]):
                return candidate
        if sum(board) > sum(shown):
            return board
        return None

    def should_create_thread(self, match: MatchState) -> bool:
        """Check if we should create a thread for this match right now."""
        if match.fixture_id in self._threads_created_for:
            logger.info("Thread already created for fixture %s; skipping.", match.fixture_id)
            return False

        if match.state in ("in", "post"):
            return True

        if match.state == "pre" and match.starts_at:
            time_to_kickoff = match.starts_at - datetime.now(timezone.utc)
            if time_to_kickoff <= THREAD_CREATION_WINDOW:
                return True
            logger.debug(
                "Match %s is %s away; outside thread creation window.",
                match.fixture_id, time_to_kickoff,
            )

        return False

    async def _send_prediction_poll(self, destination, match: MatchState) -> None:
        await self._send_prediction_poll_at(destination, match, None)

    async def _send_prediction_poll_at(self, destination, match: MatchState, now: datetime | None) -> None:
        """Post the prediction poll; a failure (e.g. no Send Polls permission)
        must never stop the thread from working."""
        try:
            await destination.send(poll=self.build_prediction_poll(match, now=now))
        except (discord.HTTPException, ValueError, TypeError) as exc:
            logger.warning("Prediction poll not posted: %s", exc)

    async def _find_existing_thread(
        self, forum: discord.ForumChannel, title: str
    ) -> discord.Thread | None:
        """Check if a thread with this title already exists in the forum."""
        try:
            for thread in forum.threads:
                if thread.name == title:
                    logger.info("Found existing thread '%s' (id=%s)", title, thread.id)
                    return thread
            async for thread in forum.archived_threads(limit=20):
                if thread.name == title:
                    logger.info("Found existing archived thread '%s' (id=%s)", title, thread.id)
                    return thread
        except discord.HTTPException as e:
            logger.warning("Failed to search for existing threads: %s", e)
        return None

    @staticmethod
    def _banner_refresh_target(match: MatchState, now: datetime | None = None) -> bool:
        """One-time rollout for the match whose forum post predates the artwork."""
        local_start = match.starts_at.astimezone(PST) if match.starts_at else None
        return (
            match.state == "pre"
            and local_start is not None and local_start.date().isoformat() == "2026-12-06"
            and (now or datetime.now(timezone.utc)) < match.starts_at
            and _is_whitecaps(match.home_name)
            and match.away_name.strip().casefold() in {"san jose earthquakes", "san jose"}
        )

    async def _send_forum_banner(self, thread: discord.Thread, banner: bytes) -> None:
        artwork = _banner_file(banner)
        try:
            await thread.send(file=artwork)
        finally:
            artwork.close()

    async def _refresh_existing_banner(
        self, thread: discord.Thread, bot: discord.Client, match: MatchState,
    ) -> None:
        """Make the crest the opener's only image and post the new banner inside."""
        if bot.user is None or thread.archived:
            return
        try:
            # Discord forum thread IDs equal their starter message IDs.
            opener = await thread.fetch_message(thread.id)
            if opener.author.id != bot.user.id or not opener.embeds:
                return
            if opener.embeds[0].title != self.build_prematch_embed(match).title:
                return
            name, url = _opponent_crest(match)
            url = url or opener.embeds[0].thumbnail.url
            if not url:
                return
            unrelated = [a for a in opener.attachments if a.filename != BANNER_FILENAME]
            if unrelated:
                # An upgraded opener has the crest already. Also never replace
                # or reorder an unrelated attachment on an existing post.
                return
            image = opener.embeds[0].image.url
            if image == url:
                return
            if image and not opener.attachments:
                return
            crest = await _forum_crest_file(name, url)
            try:
                # Publish the replacement before removing the old banner. If the
                # opener edit failed on a prior restart, reuse the replacement.
                async for reply in thread.history(limit=50):
                    if reply.id != opener.id and reply.author.id == bot.user.id and any(
                        a.filename == BANNER_FILENAME and a.description == BANNER_DESCRIPTION
                        for a in reply.attachments
                    ):
                        break
                else:
                    banner = await render_banner(match)
                    if banner is None or not self._banner_refresh_target(match):
                        return
                    await self._send_forum_banner(thread, banner)
                if not self._banner_refresh_target(match):
                    return
                embeds = [entry.copy() for entry in opener.embeds]
                _set_forum_crest(embeds[0], url, crest)
                updated = await opener.edit(embeds=embeds, attachments=[crest] if crest else [])
                logger.info("Updated existing matchday opener crest in %s", updated.jump_url)
            finally:
                if crest:
                    crest.close()
        except discord.HTTPException as exc:
            logger.warning("Could not refresh matchday opener in thread %s: %s", thread.id, exc)

    async def ensure_match_thread(
        self,
        bot: discord.Client,
        match: MatchState,
        forum_channel_id: int | None,
        fallback_channel_id: int | None,
    ) -> discord.abc.Messageable:
        if self.match_thread_id:
            thread = bot.get_channel(self.match_thread_id)
            if thread:
                return thread

        title = self.build_thread_title(match)

        if forum_channel_id:
            forum_channel = bot.get_channel(forum_channel_id)
            if forum_channel is None:
                logger.warning("FORUM_CHANNEL_ID %s not found; falling back to text channel.", forum_channel_id)
            elif not isinstance(forum_channel, discord.ForumChannel):
                logger.warning(
                    "Channel %s is %s, not a ForumChannel; falling back to text channel.",
                    forum_channel_id, type(forum_channel).__name__,
                )
            if isinstance(forum_channel, discord.ForumChannel):
                # Check for an existing thread before creating a new one
                existing = await self._find_existing_thread(forum_channel, title)
                if existing:
                    self.match_thread_id = existing.id
                    self._threads_created_for.add(match.fixture_id)
                    self.refreshing_existing_opener = self._banner_refresh_target(match)
                    if self.refreshing_existing_opener:
                        await self._refresh_existing_banner(existing, bot, match)
                    return existing

                name, url = _opponent_crest(match)
                crest = await _forum_crest_file(name, url) if url else None
                embed = self.build_prematch_embed(match)
                _set_forum_crest(embed, url, crest)
                try:
                    created = await forum_channel.create_thread(
                        name=title,
                        embed=embed,
                        auto_archive_duration=10080,  # 7 days — prevents archiving before/during match
                        **({"file": crest} if crest else {}),
                    )
                finally:
                    if crest:
                        crest.close()
                thread = getattr(created, "thread", None) or created
                self.match_thread_id = thread.id
                self._threads_created_for.add(match.fixture_id)
                logger.info("Created forum thread '%s' (id=%s)", title, thread.id)
                banner = await render_banner(match)
                if banner:
                    try:
                        await self._send_forum_banner(thread, banner)
                    except discord.HTTPException as exc:
                        logger.warning("Could not post matchday banner in %s: %s", thread.id, exc)
                await self._send_prediction_poll(thread, match)
                return thread

        if fallback_channel_id is None:
            raise RuntimeError("Neither FORUM_CHANNEL_ID nor CHANNEL_ID is configured.")

        fallback_channel = bot.get_channel(fallback_channel_id)
        if fallback_channel is None:
            raise RuntimeError(f"Fallback channel {fallback_channel_id} not found.")

        if isinstance(fallback_channel, discord.TextChannel):
            banner = await render_banner(match)
            embed = self.build_prematch_embed(match, banner=banner is not None)
            extra = {"file": _banner_file(banner)} if banner else {}
            await fallback_channel.send(embed=embed, **extra)
            self.match_thread_id = fallback_channel.id
            self._threads_created_for.add(match.fixture_id)
            await self._send_prediction_poll(fallback_channel, match)
            return fallback_channel

        # Previously fell through and returned None, which crashed on the
        # caller's .send() with a confusing AttributeError.
        raise RuntimeError(
            f"Fallback channel {fallback_channel_id} is a {type(fallback_channel).__name__}, "
            "not a text channel. Set CHANNEL_ID to a text channel."
        )
