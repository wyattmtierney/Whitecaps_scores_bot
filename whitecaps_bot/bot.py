from __future__ import annotations

import asyncio
import io
import time
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from whitecaps_bot.apifootball import (
    Absence,
    BettingOdds,
    H2HGame,
    KeyEvent,
    LineupPlayer,
    MatchFacts,
    MatchState,
    TeamLineup,
    with_retry,
)
from whitecaps_bot.config import Settings
from whitecaps_bot.logging_setup import configure_logging
from whitecaps_bot.provider import ScoreProvider
from whitecaps_bot.banner import render_banner
from whitecaps_bot.tracker import BANNER_FILENAME, LINEUP_TITLE, MatchTracker, compute_poll_delay


logger = logging.getLogger("whitecaps_bot")

# How long to hold an own goal waiting for ESPN's scoreboard before posting it
# without a score line. Three live-mode polls.
GOAL_HOLD_LIMIT = timedelta(seconds=30)
# A scoreboard reading older than this can't belong to the goal being posted.
SCORE_SEEN_MAX_AGE = timedelta(minutes=5)

# /preview uses this when ESPN has no upcoming fixture to borrow.
SAMPLE_MATCH = MatchState(
    fixture_id=0, home_name="Vancouver Whitecaps", away_name="Seattle Sounders FC",
    home_goals=None, away_goals=None, elapsed=None, short_status="PRE", long_status="",
    starts_at=datetime.now(timezone.utc) + timedelta(days=3), venue="BC Place",
    broadcasts=("Apple TV",),
    home_logo="https://a.espncdn.com/i/teamlogos/soccer/500/9727.png",
    away_logo="https://a.espncdn.com/i/teamlogos/soccer/500/9726.png",
    home_color="00245d", away_color="5d9741", home_abbr="VAN", away_abbr="SEA",
    headline="Sample match",
)


def sample_facts(match: MatchState) -> MatchFacts:
    """Made-up head-to-head, odds and availability for /preview."""
    wc_home = "whitecaps" in match.home_name.lower() or "vancouver" in match.home_name.lower()
    opp = match.away_name if wc_home else match.home_name
    wc = match.home_name if wc_home else match.away_name
    games = tuple(
        H2HGame(date, at_vs, opp, a, b, res, "MLS")
        for date, at_vs, a, b, res in (
            ("Nov 1, 2026", "vs", 2, 1, "W"), ("Jul 12, 2026", "at", 1, 1, "D"),
            ("Apr 4, 2026", "vs", 3, 0, "W"), ("Oct 18, 2025", "at", 0, 2, "L"),
            ("Jun 21, 2025", "vs", 1, 0, "W"),
        )
    )
    return MatchFacts(
        h2h=games,
        odds=BettingOdds("Sample odds", "+125", "+240", "+205", "2.5"),
        absences=(Absence(wc, "Sample Player", "Out", "Hamstring"),),
        absences_reported=(wc, opp),
    )


def sample_lineups(match: MatchState) -> list[TeamLineup]:
    """Made-up lineups for /preview, shaped like ESPN's (position codes included)."""
    def xi(names, codes, numbers):
        return tuple(
            LineupPlayer(n, f"{n.split()[0][0]}. {n.split()[-1]}", str(k), c, i + 1, True)
            for i, (n, c, k) in enumerate(zip(names, codes, numbers))
        )

    wc_home = "whitecaps" in match.home_name.lower() or "vancouver" in match.home_name.lower()
    opp = match.away_name if wc_home else match.home_name
    ours = TeamLineup(
        match.home_name if wc_home else match.away_name, "home" if wc_home else "away", "4-2-3-1",
        xi(["Yohei Takaoka", "Ali Ahmed", "Ranko Veselinovi\u0107", "Tristan Blackmon", "Math\u00edas Laborda",
            "Andr\u00e9s Cubas", "Sebastian Berhalter", "Jayden Nelson", "Ryan Gauld", "Pedro Vite", "Brian White"],
           ["G", "LB", "CD-L", "CD-R", "RB", "DM", "CM", "AM-L", "AM", "AM-R", "F"],
           [1, 22, 4, 6, 2, 20, 16, 7, 25, 45, 24]),
        (LineupPlayer("Sample Sub", "S. Sub", "13", "M", None, False),),
    )
    theirs = TeamLineup(
        opp, "away" if wc_home else "home", "4-4-2",
        xi([f"Sample {n}" for n in ("Keeper", "Leftback", "Centreleft", "Centreright", "Rightback",
                                    "Leftmid", "Holder", "Runner", "Rightmid", "Striker", "Poacher")],
           ["G", "LB", "CD-L", "CD-R", "RB", "LM", "CM-L", "CM-R", "RM", "CF-L", "CF-R"],
           [24, 5, 25, 16, 3, 11, 6, 8, 7, 9, 17]),
        (),
    )
    return [ours, theirs]


class WhitecapsBot(commands.Bot):
    def __init__(self, settings: Settings):
        # No privileged Message Content intent: slash commands don't need it.
        # Text commands still work by @mentioning the bot ("@Bot standings"),
        # since Discord always delivers content for messages that mention it.
        intents = discord.Intents.default()
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)

        self.settings = settings
        self.api = ScoreProvider(
            settings.api_football_key,
            settings.espn_team_id,
            settings.espn_team_name,
        )
        self.tracker = MatchTracker()
        self.update_task: asyncio.Task | None = None
        self._last_fetched_match: MatchState | None = None
        self._last_known_match: MatchState | None = None
        self._score_change_seen_at: datetime | None = None
        self.target_channel_id: int | None = settings.channel_id

    async def setup_hook(self) -> None:
        # /live and /stop control the match feed, so they are limited to server
        # managers. default_permissions hides them from everyone else in the slash
        # menu; has_permissions enforces it (also covers the ! prefix form).
        @self.hybrid_command(name="live", description="Start live Whitecaps match updates in this channel")
        @commands.guild_only()
        @commands.has_permissions(manage_guild=True)
        @app_commands.default_permissions(manage_guild=True)
        async def cmd_live(ctx: commands.Context):
            self.target_channel_id = ctx.channel.id
            if self.update_task and not self.update_task.done():
                await ctx.send("Already tracking live updates.")
                return

            self.update_task = asyncio.create_task(self._live_update_loop())
            await ctx.send("Started live Whitecaps updates (scores, cards & substitutions).")

        @self.hybrid_command(name="stop", description="Stop live Whitecaps match updates")
        @commands.guild_only()
        @commands.has_permissions(manage_guild=True)
        @app_commands.default_permissions(manage_guild=True)
        async def cmd_stop(ctx: commands.Context):
            if self.update_task and not self.update_task.done():
                self.update_task.cancel()
                self.update_task = None
            await ctx.send("Stopped live Whitecaps updates.")

        @self.hybrid_command(name="status", description="Show current Whitecaps match status")
        async def cmd_status(ctx: commands.Context):
            # Fetching can take several requests plus retries; defer so Discord
            # doesn't show "application did not respond" after 3 seconds.
            await ctx.defer()
            try:
                match = await with_retry(
                    lambda: self.api.get_current_or_next_whitecaps_fixture(self.settings.whitecaps_team_id)
                )
            except RuntimeError:
                logger.exception("Failed to fetch match status")
                await ctx.send("Could not fetch match status. Try again later.")
                return
            if not match:
                await ctx.send("No Whitecaps fixture available right now.")
                return
            await ctx.send(self._score_line(match))

        @self.hybrid_command(name="upcoming", description="Show upcoming Whitecaps matches")
        async def cmd_upcoming(ctx: commands.Context):
            await ctx.defer()
            try:
                matches = await with_retry(lambda: self.api.get_upcoming_fixtures())
            except RuntimeError:
                logger.exception("Failed to fetch upcoming fixtures")
                await ctx.send("Could not fetch upcoming matches. Try again later.")
                return
            if not matches:
                await ctx.send("No upcoming Whitecaps matches found.")
                return
            await ctx.send(embed=self.tracker.build_upcoming_embed(matches))

        @self.hybrid_command(name="standings", description="Show MLS standings")
        async def cmd_standings(ctx: commands.Context):
            await ctx.defer()
            try:
                entries = await with_retry(lambda: self.api.get_standings())
            except RuntimeError:
                logger.exception("Failed to fetch MLS standings")
                await ctx.send("Could not fetch MLS standings. Try again later.")
                return
            if not entries:
                await ctx.send("MLS standings not available right now.")
                return
            await ctx.send(embed=self.tracker.build_standings_embed(entries))

        @self.hybrid_command(name="preview", description="Post sample match posts here to check the design")
        @commands.guild_only()
        @commands.has_permissions(manage_guild=True)
        @app_commands.default_permissions(manage_guild=True)
        async def cmd_preview(ctx: commands.Context):
            await ctx.defer()
            match = None
            try:
                upcoming = await with_retry(lambda: self.api.get_upcoming_fixtures())
                match = upcoming[0] if upcoming else None
            except RuntimeError:
                logger.warning("Preview: upcoming fixtures unavailable; using a sample match")
            await self.post_preview(ctx.channel, match or SAMPLE_MATCH)
            await ctx.send("Preview done. These are samples, not a real match.")

        @self.hybrid_command(name="help", description="Show available bot commands")
        async def cmd_help(ctx: commands.Context):
            await ctx.send(embed=self.tracker.build_help_embed("/"))

        # Sync slash commands to Discord
        if self.settings.discord_guild_id:
            guild = discord.Object(id=self.settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

        if self.settings.channel_id or self.settings.forum_channel_id:
            self.update_task = asyncio.create_task(self._live_update_loop())

        # One-off API-Football diagnostic (plan, quota, team ID, fixture access),
        # in the background so it never delays startup.
        self._apifootball_check_task = asyncio.create_task(self._log_api_football_check())

    async def _post_match_facts(self, destination, match: MatchState) -> bool:
        """Head-to-head, odds and availability, if ESPN has any. Never raises."""
        try:
            facts = await self.api.get_match_facts(match)
        except Exception as exc:  # noqa: BLE001 - a bonus post; never break the thread
            logger.warning("Match facts fetch failed: %s", exc)
            return False
        embed = self.tracker.build_facts_embed(facts, match)
        if embed is None:
            logger.info("ESPN had no head-to-head, odds or availability for fixture %s", match.fixture_id)
            return False
        try:
            await destination.send(embed=embed)
        except discord.HTTPException as exc:
            logger.warning("Match facts post failed: %s", exc)
            return False
        return True

    async def _log_api_football_check(self) -> None:
        client = getattr(self.api, "api_football", None)
        if client is None:
            logger.info("API-Football check: no API_FOOTBALL_KEY set; skipping")
            return
        for line in await client.check(self.settings.whitecaps_team_id):
            logger.info("API-Football check: %s", line)

    async def _maybe_post_lineups(self, destination, match: MatchState) -> None:
        """Post both Starting XIs once ESPN lists the Whitecaps' full XI."""
        if await self._lineup_already_in_thread(destination):
            logger.info("Starting XI already in the match thread; not posting it again")
            self.tracker.lineup_posted = True
            return
        try:
            lineups = await self.api.get_lineups()
        except Exception as exc:  # noqa: BLE001 - lineups are a bonus; never break match updates
            logger.warning("Lineup fetch failed: %s", exc)
            return
        message = self.tracker.build_lineup_message(lineups, match)
        if message is None:
            return  # not announced yet; the next poll looks again
        embeds, files = message
        try:
            await destination.send(embeds=embeds, files=files)
        except discord.HTTPException as exc:
            logger.warning("Starting XI post failed: %s", exc)
            return
        self.tracker.lineup_posted = True
        logger.info("Starting XI posted (%d team%s)", len(embeds), "" if len(embeds) == 1 else "s")

    async def _lineup_already_in_thread(self, destination) -> bool:
        """After a restart, memory is empty: look for our own lineup post."""
        history = getattr(destination, "history", None)
        if history is None or self.user is None:
            return False
        try:
            async for message in history(limit=50):
                if message.author.id == self.user.id and any(
                    (e.title or "") == LINEUP_TITLE for e in message.embeds
                ):
                    return True
        except discord.HTTPException:
            return False
        return False

    async def post_preview(self, channel, match: MatchState) -> None:
        """Post a full sample match into ``channel``: the match-day opener
        (banner, poll), then kickoff, goals both ways, a card, a sub, half
        time and full time. Uses the real fixture's teams, crests and kickoff
        when given one; every score and player is made up."""
        wc_home = "whitecaps" in match.home_name.lower() or "vancouver" in match.home_name.lower()
        opp = match.away_name if wc_home else match.home_name

        def at(minute, wc, other, status="IN"):
            home, away = (wc, other) if wc_home else (other, wc)
            return replace(match, home_goals=home, away_goals=away, elapsed=minute, short_status=status)

        def ev(kind, minute, ours, player, detail=""):
            team = (match.home_name if wc_home else match.away_name) if ours else opp
            return KeyEvent(fixture_id=match.fixture_id, elapsed=minute, team_name=team,
                            event_type=kind, text="", player_name=player, detail=detail)

        def score(wc, other):
            return (wc, other) if wc_home else (other, wc)

        await channel.send(
            "**Preview of the match posts.** Real fixture details, made-up scores and players. "
            "Not a real match."
        )
        banner = await render_banner(match)
        file = discord.File(io.BytesIO(banner), filename=BANNER_FILENAME) if banner else None
        opener = self.tracker.build_prematch_embed(match, banner=banner is not None)
        await (channel.send(embed=opener, file=file) if file else channel.send(embed=opener))
        # A one-hour poll so the preview doesn't leave a long-running vote behind.
        kickoff = match.starts_at or datetime.now(timezone.utc)
        poll_now = kickoff - timedelta(minutes=30)
        await self.tracker._send_prediction_poll_at(channel, match, poll_now)

        t = self.tracker
        # Real ESPN data when the fixture is real, so the preview shows what
        # ESPN actually provides for this match.
        if match.fixture_id and not await self._post_match_facts(channel, match):
            await channel.send(
                "ESPN has no head-to-head, odds or availability for this fixture yet, "
                "so the next post uses sample data."
            )
            sample = t.build_facts_embed(sample_facts(match), match)
            if sample:
                await channel.send(embed=sample)
        elif not match.fixture_id:
            sample = t.build_facts_embed(sample_facts(match), match)
            if sample:
                await channel.send(embed=sample)
        lineups_msg = t.build_lineup_message(sample_lineups(match), match)
        if lineups_msg:
            await channel.send(embeds=lineups_msg[0], files=lineups_msg[1])
        await channel.send(embed=t.build_kickoff_embed(at(0, 0, 0)))
        await channel.send(embed=t.build_key_event_embed(
            ev("goal", 23, True, "Brian White", "Ryan Gauld"), at(23, 1, 0), score=score(1, 0)))
        await channel.send(embed=t.build_key_event_embed(ev("yellow_card", 31, False, "Sample Player"), at(31, 1, 0)))
        await channel.send(embed=t.build_halftime_embed(at(45, 1, 0, status="HT")))
        await channel.send(embed=t.build_key_event_embed(
            ev("goal", 58, False, "Sample Player"), at(58, 1, 1), score=score(1, 1)))
        await channel.send(embed=t.build_key_event_embed(
            ev("substitution", 66, True, "Jayden Nelson", "Ryan Gauld"), at(66, 1, 1)))
        await channel.send(embed=t.build_key_event_embed(
            ev("goal", 81, True, "Jayden Nelson", "Brian White"), at(81, 2, 1), score=score(2, 1)))
        await channel.send(embed=t.build_final_embed(at(90, 2, 1, status="POST")))

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.send("This command only works in a server.", ephemeral=True)
            return
        await super().on_command_error(ctx, error)

    @staticmethod
    def _score_line(match: MatchState) -> str:
        minute = f"{match.elapsed}'" if match.elapsed is not None else "-"
        return f"\u26bd **{match.home_name} {match.home_goals} - {match.away_goals} {match.away_name}** ({minute}, {match.long_status})"

    async def _live_update_loop(self) -> None:
        await self.wait_until_ready()
        base = self.settings.poll_interval_seconds
        live = self.settings.live_poll_interval_seconds
        last_label: str | None = None
        while not self.is_closed():
            started = time.monotonic()
            # On any failure, retry at the live interval if a match is on,
            # otherwise the base interval.
            delay = float(live if self._match_is_active() else base)
            try:
                await self._update_once()
                delay = compute_poll_delay(
                    # A blank result mid-match (feed glitch) must not drop the
                    # bot into 30-minute idle polling; use the last known match.
                    self._last_fetched_match or self._last_known_match,
                    base_seconds=base,
                    live_seconds=live,
                    fulltime_posted=self.tracker.fulltime_posted,
                    lineup_pending=not self.tracker.lineup_posted,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Live update loop failed; continuing")

            took = time.monotonic() - started
            if self._match_is_active() and took > 3:
                logger.warning("Slow live poll: %.1fs", took)

            # Log when the polling interval changes, not every cycle.
            label = f"{round(delay)}s" if delay < 60 else f"~{round(delay / 60)} min"
            if label != last_label:
                logger.info("Polling every %s", label)
            last_label = label
            await asyncio.sleep(max(0.0, delay - took) if self._match_is_active() else delay)

    def _log_goal_timing(
        self,
        how: str,
        event: KeyEvent | None = None,
        scoreboard_behind: tuple[int, int] | None = None,
    ) -> None:
        """Log how long a goal took to reach Discord, to measure feed vs bot delay.

        Compare these timestamps with when fans posted about the goal in the
        match thread to get the end-to-end delay.
        """
        now = datetime.now(timezone.utc)
        parts = [f"Goal posted ({how}) at {now:%H:%M:%S}Z"]
        if event is not None:
            parts.append(f"{event.player_name or 'unknown'} {event.elapsed}'")
            if event.wallclock is not None:
                parts.append(
                    f"ESPN goal time {event.wallclock:%H:%M:%S}Z "
                    f"({(now - event.wallclock).total_seconds():.0f}s before post)"
                )
        seen = self._score_change_seen_at
        if seen is not None and now - seen <= SCORE_SEEN_MAX_AGE:
            parts.append(f"score change first seen {(now - seen).total_seconds():.0f}s before post")
        if scoreboard_behind is not None:
            parts.append(
                f"scoreboard still {scoreboard_behind[0]}-{scoreboard_behind[1]}; score built from goal feed"
            )
        # Each reading belongs to one goal; never carry it into the next.
        self._score_change_seen_at = None
        logger.info(" | ".join(parts))

    def _match_is_active(self) -> bool:
        match = self._last_known_match
        return match is not None and match.state == "in"

    async def _update_once(self) -> None:
        match = await with_retry(lambda: self.api.get_current_or_next_whitecaps_fixture(self.settings.whitecaps_team_id))
        self._last_fetched_match = match
        if not match:
            return
        self._last_known_match = match

        if not self.tracker.is_same_match(match):
            logger.info(
                "Fixture changed: %s → %s (%s vs %s, state=%s)",
                self.tracker.current_fixture_id, match.fixture_id,
                match.home_name, match.away_name, match.state,
            )
            self.tracker.reset_for_new_fixture(match.fixture_id, match.starts_at)
            self._score_change_seen_at = None
            if match.state == "post":
                # First sighting of this match is after it ended, which means the
                # bot just (re)started after full time. State lives in memory, so
                # without this a deploy after a match re-posted "Match thread is
                # live" and the full-time result into the old thread.
                logger.info(
                    "Fixture %s already finished when first seen; not re-posting it",
                    match.fixture_id,
                )
                self.tracker.fulltime_posted = True
                self.tracker.last_state = match.state
                self.tracker._threads_created_for.add(match.fixture_id)
                return
        else:
            if match.fixture_id != self.tracker.current_fixture_id:
                # Same match under the other data provider's ID; keep all state
                # (thread, posted events, score) so nothing gets reposted.
                logger.info(
                    "Same match now reported as fixture %s (was %s); keeping match state",
                    match.fixture_id, self.tracker.current_fixture_id,
                )
                self.tracker.current_fixture_id = match.fixture_id
            if match.starts_at is not None:
                self.tracker.current_starts_at = match.starts_at

        # Create a match thread when the kickoff window opens.
        # Skip the check entirely once a thread is already established for this fixture.
        if self.tracker.match_thread_id is None and self.tracker.should_create_thread(match):
            destination = await self.tracker.ensure_match_thread(
                self,
                match,
                forum_channel_id=self.settings.forum_channel_id,
                fallback_channel_id=self.target_channel_id,
            )
            await destination.send("\U0001f514 Match thread is live. Updates will be posted here.")
            await self._post_match_facts(destination, match)

        if self.tracker.match_thread_id is None:
            return

        destination = self.get_channel(self.tracker.match_thread_id)
        if destination is None:
            # Cache miss — the thread was likely created hours ago and evicted
            # from Discord.py's internal cache.  Fall back to an API fetch.
            try:
                destination = await self.fetch_channel(self.tracker.match_thread_id)
                logger.info(
                    "Thread %s recovered via fetch_channel (was missing from cache)",
                    self.tracker.match_thread_id,
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                logger.warning(
                    "Match thread %s is unreachable; skipping update",
                    self.tracker.match_thread_id,
                )
                return

        # If the thread was auto-archived (e.g. created far before kickoff),
        # unarchive it now so subsequent sends don't require MANAGE_THREADS.
        if isinstance(destination, discord.Thread) and destination.archived:
            try:
                await destination.edit(archived=False)
                logger.info("Unarchived match thread %s", self.tracker.match_thread_id)
            except discord.HTTPException:
                logger.warning(
                    "Could not unarchive thread %s; posts may fail",
                    self.tracker.match_thread_id,
                )

        if not self.tracker.lineup_posted and self.tracker.lineup_due(match):
            await self._maybe_post_lineups(destination, match)

        # Track score changes and state transitions
        score = (match.home_goals, match.away_goals)
        prev_score = self.tracker.last_score
        prev_state = self.tracker.last_state
        score_changed = match.state == "in" and score != prev_score
        # Kickoff: state transitioned to "in" (regardless of score value from API)
        is_kickoff = match.state == "in" and prev_state != "in"
        total = (score[0] or 0) + (score[1] or 0)
        prev_total = ((prev_score[0] or 0) + (prev_score[1] or 0)) if prev_score else 0
        score_increased = score_changed and total > prev_total

        self.tracker.last_state = match.state

        if score_changed:
            self.tracker.last_score = score

        if score_increased:
            # Only time it if the scoreboard is ahead of what's been posted. When
            # the goal feed got there first, this is just the scoreboard catching up.
            if total > sum(self.tracker.displayed_score):
                self._score_change_seen_at = datetime.now(timezone.utc)
            logger.info(
                "Score change seen: %s %s-%s %s (%s')",
                match.home_name, score[0], score[1], match.away_name, match.elapsed,
            )

        if is_kickoff:
            self.tracker.last_score_post_time = datetime.now(timezone.utc)
            await destination.send(embed=self.tracker.build_kickoff_embed(match))

        # Key events — goals, cards, subs, penalties, VAR, etc.
        goal_from_events = False
        if match.state == "in":
            try:
                events = await with_retry(lambda: self.api.get_key_events(match.fixture_id))
                for event in events:
                    if event.dedupe_key in self.tracker.posted_event_keys:
                        # Already posted — but still counts as "covered" for
                        # the fallback check so we don't double-post.
                        if event.event_type in ("goal", "penalty_goal", "own_goal"):
                            goal_from_events = True
                        continue
                    is_goal = event.event_type in ("goal", "penalty_goal", "own_goal")
                    if not is_goal:
                        self.tracker.posted_event_keys.add(event.dedupe_key)
                        await destination.send(embed=self.tracker.build_key_event_embed(event, match))
                        continue

                    goal_from_events = True
                    goal_score = self.tracker.goal_score(event, match)
                    if goal_score is None:
                        # Scoreboard hasn't caught up and the scoring side is
                        # unclear (own goal). Wait briefly rather than post a
                        # wrong score, then post without one.
                        held = self.tracker.held_goal_since.setdefault(event.dedupe_key, datetime.now(timezone.utc))
                        if datetime.now(timezone.utc) - held < GOAL_HOLD_LIMIT:
                            continue
                    self.tracker.held_goal_since.pop(event.dedupe_key, None)
                    self.tracker.posted_event_keys.add(event.dedupe_key)
                    # Reset the periodic timer so it doesn't fire again shortly
                    # after a real goal was just posted via key events.
                    self.tracker.last_score_post_time = datetime.now(timezone.utc)
                    if goal_score is not None:
                        self.tracker.displayed_score = goal_score
                    await destination.send(
                        embed=self.tracker.build_key_event_embed(event, match, score=goal_score)
                    )
                    board = (match.home_goals or 0, match.away_goals or 0)
                    lag = None if goal_score is None or goal_score == board else board
                    self._log_goal_timing("key event", event, scoreboard_behind=lag)
            except RuntimeError:
                logger.warning("Key events fetch failed for fixture %s", match.fixture_id)

        # Fallback: score increased but key events didn't report a goal —
        # post a generic GOOOAL so goals are never silently missed.
        if score_increased and not goal_from_events:
            self.tracker.last_score_post_time = datetime.now(timezone.utc)
            self.tracker.displayed_score = (score[0] or 0, score[1] or 0)
            await destination.send(embed=self.tracker.build_score_embed(match, previous=prev_score))
            self._log_goal_timing("score change, scorer not in feed yet")

        # Periodic score update every 15 minutes during live play so users
        # see the bot is alive even in a scoreless match.
        if match.state == "in" and not match.is_halftime:
            now = datetime.now(timezone.utc)
            last_post = self.tracker.last_score_post_time
            if last_post is None or (now - last_post) >= timedelta(minutes=15):
                self.tracker.last_score_post_time = now
                await destination.send(embed=self.tracker.build_live_score_embed(match))

        # Half-time alert
        if match.is_halftime and not self.tracker.halftime_posted:
            self.tracker.halftime_posted = True
            await destination.send(embed=self.tracker.build_halftime_embed(match))

        # Full-time alert (only once)
        if match.state == "post" and not self.tracker.fulltime_posted:
            self.tracker.fulltime_posted = True
            await destination.send(embed=self.tracker.build_final_embed(match))


def main() -> None:
    load_dotenv()
    configure_logging()
    settings = Settings.from_env()
    bot = WhitecapsBot(settings)
    # log_handler=None stops discord.py adding its own stderr handler on top of
    # ours, which is what made every gateway line print twice.
    bot.run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
