from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import discord

from whitecaps_bot.apifootball import CardEvent, KeyEvent, MatchState, StandingsEntry, SubstitutionEvent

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
        # Score shown in the last goal post. ESPN's event feed can list a goal
        # before its scoreboard counts it, so goal posts build on this rather
        # than trusting whatever the scoreboard says at that moment.
        self.displayed_score: tuple[int, int] = (0, 0)
        # Own goals the scoreboard hasn't caught up to yet: dedupe key -> first seen.
        self.held_goal_since: dict[str, datetime] = {}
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

    @staticmethod
    def build_prematch_embed(match: MatchState) -> discord.Embed:
        """Build a match-day thread opening embed styled like official Whitecaps posts."""
        if _is_whitecaps(match.home_name):
            opp_name = match.away_name
            opp_logo = match.away_logo
            location = "HOME"
        else:
            opp_name = match.home_name
            opp_logo = match.home_logo
            location = "AWAY"

        # Fallback: if the chosen logo is still the Whitecaps logo
        # (e.g. name matching missed), pick the other one.
        if not opp_logo or _is_whitecaps(opp_name):
            opp_logo = match.away_logo if location == "AWAY" else match.home_logo

        embed = discord.Embed(
            title="\U0001f1e8\U0001f1e6  MATCH DAY",
            description=(
                f"**Vancouver Whitecaps FC**\n"
                f"VS\n"
                f"**{opp_name}**"
            ),
            color=WHITECAPS_BLUE,
        )

        if match.starts_at:
            ts = int(match.starts_at.timestamp())
            embed.add_field(
                name="\u23f0  Kickoff",
                value=f"<t:{ts}:F>\n<t:{ts}:R>",
                inline=True,
            )

        if match.venue:
            embed.add_field(name="\U0001f3df\ufe0f  Venue", value=match.venue, inline=True)

        embed.add_field(name="\U0001f4cd  Location", value=location, inline=True)

        if match.broadcasts:
            embed.add_field(
                name="\U0001f4fa  Broadcast",
                value=" / ".join(match.broadcasts),
                inline=False,
            )

        embed.add_field(
            name="\u200b",
            value="Drop your predictions and let's go! **#VWFC**",
            inline=False,
        )

        if opp_logo:
            embed.set_thumbnail(url=opp_logo)

        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_kickoff_embed(match: MatchState) -> discord.Embed:
        """Build a kickoff / match started embed."""
        embed = discord.Embed(
            title="\U0001f7e2 Kickoff!",
            description=(
                f"**{match.home_name}** vs **{match.away_name}**\n"
                f"The match is underway!"
            ),
            color=WHITECAPS_BLUE,
        )
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_key_event_embed(
        event: KeyEvent,
        match: MatchState,
        score: tuple[int, int] | None | object = ...,
    ) -> discord.Embed:
        """Build an embed for any key event type.

        ``score`` overrides the scoreboard for goal posts: a (home, away) tuple,
        or None to leave the score line out because it isn't known yet.
        """
        if score is ...:
            score = (match.home_goals, match.away_goals)
        if score is None:
            score_line = "\n\n_Score updating…_"
        else:
            score_line = (
                f"\n\n**{match.home_name}** `{score[0]}` \u2014 "
                f"`{score[1]}` **{match.away_name}**"
            )
        minute = f"{event.elapsed}'" if event.elapsed is not None else "?"

        if event.event_type in ("goal", "penalty_goal"):
            is_wc_home = _is_whitecaps(match.home_name)
            home_g, away_g = score if score is not None else (None, None)
            wc_goals = home_g if is_wc_home else away_g
            opp_goals = away_g if is_wc_home else home_g
            if wc_goals is not None and opp_goals is not None:
                color = WIN_GREEN if wc_goals > opp_goals else LOSS_RED if opp_goals > wc_goals else WHITECAPS_TEAL
            else:
                color = WHITECAPS_TEAL
            prefix = "\u26bd\u26bd\u26bd"
            label = "Penalty GOOOAL!" if event.event_type == "penalty_goal" else "GOOOAL!"
            embed = discord.Embed(title=f"{prefix} {label}", color=color)
            desc = f"**{event.player_name}** ({event.team_name})"
            if event.detail:
                desc += f"\nAssist: **{event.detail}**"
            desc += score_line
            embed.description = desc
            embed.add_field(name="Minute", value=minute, inline=True)

        elif event.event_type == "own_goal":
            embed = discord.Embed(
                title="\u26bd Own Goal",
                description=f"**{event.player_name}** ({event.team_name}){score_line}",
                color=WHITECAPS_TEAL,
            )
            embed.add_field(name="Minute", value=minute, inline=True)

        elif event.event_type == "penalty_miss":
            embed = discord.Embed(
                title="\u274c Penalty Missed",
                description=f"**{event.player_name}** ({event.team_name})",
                color=WHITECAPS_TEAL,
            )
            embed.add_field(name="Minute", value=minute, inline=True)

        elif event.event_type == "red_card":
            embed = discord.Embed(
                title=f"\U0001f7e5 Red Card \u2014 {event.team_name}",
                description=f"**{event.player_name}**",
                color=RED_CARD_COLOR,
            )
            embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)

        elif event.event_type == "yellow_card":
            embed = discord.Embed(
                title=f"\U0001f7e8 Yellow Card \u2014 {event.team_name}",
                description=f"**{event.player_name}**",
                color=YELLOW_CARD_COLOR,
            )
            embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)

        elif event.event_type == "substitution":
            embed = discord.Embed(
                title=f"\U0001f504 Substitution \u2014 {event.team_name}",
                color=WHITECAPS_TEAL,
            )
            embed.description = (
                f"\U0001f7e2 **ON:** {event.player_name}\n"
                f"\U0001f534 **OFF:** {event.detail}"
            )
            embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)

        elif event.event_type == "var":
            embed = discord.Embed(
                title=f"\U0001f4fa VAR Review \u2014 {event.team_name}",
                description=event.text or "Video review in progress",
                color=WHITECAPS_BLUE,
            )
            embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)

        else:
            embed = discord.Embed(
                title=f"\U0001f4cb {event.event_type.replace('_', ' ').title()} \u2014 {event.team_name}",
                description=event.text,
                color=WHITECAPS_BLUE,
            )
            embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)

        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_live_score_embed(match: MatchState) -> discord.Embed:
        """Build a periodic live score update embed (not a goal announcement)."""
        minute = f"{match.elapsed}'" if match.elapsed is not None else "-"

        is_wc_home = _is_whitecaps(match.home_name)
        wc_goals = match.home_goals if is_wc_home else match.away_goals
        opp_goals = match.away_goals if is_wc_home else match.home_goals

        if wc_goals is not None and opp_goals is not None:
            color = WIN_GREEN if wc_goals > opp_goals else LOSS_RED if opp_goals > wc_goals else WHITECAPS_TEAL
        else:
            color = WHITECAPS_TEAL

        embed = discord.Embed(
            title="\U0001f4ca Live Score",
            color=color,
        )
        embed.description = (
            f"**{match.home_name}** `{match.home_goals}` \u2014 "
            f"`{match.away_goals}` **{match.away_name}**"
        )
        embed.add_field(name="Minute", value=minute, inline=True)
        embed.add_field(name="Status", value=match.long_status or match.short_status, inline=True)
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_score_embed(match: MatchState) -> discord.Embed:
        """Build a prominent goal alert embed."""
        minute = f"{match.elapsed}'" if match.elapsed is not None else "-"

        is_wc_home = _is_whitecaps(match.home_name)
        wc_goals = match.home_goals if is_wc_home else match.away_goals
        opp_goals = match.away_goals if is_wc_home else match.home_goals

        if wc_goals is not None and opp_goals is not None:
            color = WIN_GREEN if wc_goals > opp_goals else LOSS_RED if opp_goals > wc_goals else WHITECAPS_TEAL
        else:
            color = WHITECAPS_TEAL

        embed = discord.Embed(
            title="\u26bd\u26bd\u26bd GOOOAL!",
            color=color,
        )
        embed.description = (
            f"**{match.home_name}** `{match.home_goals}` \u2014 "
            f"`{match.away_goals}` **{match.away_name}**"
        )
        embed.add_field(name="Minute", value=minute, inline=True)
        embed.add_field(name="Status", value=match.long_status or match.short_status, inline=True)
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_sub_embed(sub: SubstitutionEvent) -> discord.Embed:
        """Build a substitution alert embed."""
        minute = f"{sub.elapsed}'" if sub.elapsed is not None else "?"
        embed = discord.Embed(
            title=f"\U0001f504 Substitution \u2014 {sub.team_name}",
            color=WHITECAPS_TEAL,
        )
        embed.description = (
            f"\U0001f7e2 **ON:** {sub.player_in}\n"
            f"\U0001f534 **OFF:** {sub.player_out}"
        )
        embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_final_embed(match: MatchState) -> discord.Embed:
        """Build a full time embed."""
        is_wc_home = _is_whitecaps(match.home_name)
        wc_goals = match.home_goals if is_wc_home else match.away_goals
        opp_goals = match.away_goals if is_wc_home else match.home_goals
        if wc_goals is not None and opp_goals is not None:
            color = WIN_GREEN if wc_goals > opp_goals else LOSS_RED if opp_goals > wc_goals else DRAW_GRAY
        else:
            color = DRAW_GRAY
        embed = discord.Embed(
            title="\u2705 Full Time",
            description=(
                f"**{match.home_name}** `{match.home_goals}` \u2014 "
                f"`{match.away_goals}` **{match.away_name}**"
            ),
            color=color,
        )
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_card_embed(card: CardEvent) -> discord.Embed:
        """Build a yellow/red card alert embed."""
        minute = f"{card.elapsed}'" if card.elapsed is not None else "?"
        is_red = card.card_type == "Red Card"
        emoji = "\U0001f7e5" if is_red else "\U0001f7e8"
        color = RED_CARD_COLOR if is_red else YELLOW_CARD_COLOR

        embed = discord.Embed(
            title=f"{emoji} {card.card_type} \u2014 {card.team_name}",
            description=f"**{card.player_name}**",
            color=color,
        )
        embed.add_field(name="\u23f1\ufe0f  Minute", value=minute, inline=True)
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @staticmethod
    def build_halftime_embed(match: MatchState) -> discord.Embed:
        """Build a half-time score embed."""
        embed = discord.Embed(
            title="\u23f8\ufe0f Half Time",
            description=(
                f"**{match.home_name}** `{match.home_goals}` \u2014 "
                f"`{match.away_goals}` **{match.away_name}**"
            ),
            color=WHITECAPS_BLUE,
        )
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
        embed.timestamp = datetime.now(timezone.utc)
        return embed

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
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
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
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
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
            (f"{prefix}help", "Show this help message"),
        ]

        lines: list[str] = []
        for i, (cmd, desc) in enumerate(cmds, 1):
            parts = [f"**{i}.** \U0001f539 **{cmd}**"]
            parts.append(f"\u2003\U0001f4ac {desc}")
            lines.append("\n".join(parts))

        embed.description = "\n\n".join(lines)
        embed.set_footer(text="\U0001f1e8\U0001f1e6 Vancouver Whitecaps FC \u2022 Data: ESPN")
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
        self.fulltime_posted = False
        self.match_thread_id = None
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
                    return existing

                embed = self.build_prematch_embed(match)
                created = await forum_channel.create_thread(
                    name=title,
                    embed=embed,
                    auto_archive_duration=10080,  # 7 days — prevents archiving before/during match
                )
                thread = getattr(created, "thread", None) or created
                self.match_thread_id = thread.id
                self._threads_created_for.add(match.fixture_id)
                logger.info("Created forum thread '%s' (id=%s)", title, thread.id)
                return thread

        if fallback_channel_id is None:
            raise RuntimeError("Neither FORUM_CHANNEL_ID nor CHANNEL_ID is configured.")

        fallback_channel = bot.get_channel(fallback_channel_id)
        if fallback_channel is None:
            raise RuntimeError(f"Fallback channel {fallback_channel_id} not found.")

        if isinstance(fallback_channel, discord.TextChannel):
            embed = self.build_prematch_embed(match)
            await fallback_channel.send(embed=embed)
            self.match_thread_id = fallback_channel.id
            self._threads_created_for.add(match.fixture_id)
            return fallback_channel

        # Previously fell through and returned None, which crashed on the
        # caller's .send() with a confusing AttributeError.
        raise RuntimeError(
            f"Fallback channel {fallback_channel_id} is a {type(fallback_channel).__name__}, "
            "not a text channel. Set CHANNEL_ID to a text channel."
        )
