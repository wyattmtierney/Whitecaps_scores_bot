from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

from whitecaps_bot.apifootball import KeyEvent, MatchState, StandingsEntry


ESPN_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
ESPN_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/summary"
ESPN_STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/soccer/usa.1/standings"

_CANADIAN_NETWORKS = frozenset({"TSN", "TSN1", "TSN2", "TSN3", "TSN4", "TSN5", "TSN+", "RDS", "RDS2", "CTV"})

# US networks that are not available in Canada → replaced with Canadian equivalents.
# MLS matches on FS2/TUDN are simulcast on OneSoccer and available via FuboTV Canada.
_CA_BROADCAST_REPLACEMENTS: dict[str, str] = {
    "FS2": "OneSoccer / FuboTV",
    "TUDN": "OneSoccer / FuboTV",
    "FOX DEPORTES": "OneSoccer / FuboTV",
}

# 2026 Whitecaps matches broadcast on TSN (month, day).
# Source: TSN published schedule.  Update each season.
_TSN_SCHEDULE_2026 = frozenset({
    (2, 21), (3, 7), (4, 4), (4, 17), (4, 25),
    (5, 9), (8, 1), (8, 19), (8, 29),
    (9, 5), (9, 19), (9, 26), (10, 10), (10, 28),
})


def _athlete_name(value: Any, default: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            return first.get("displayName") or first.get("shortName") or default
        if isinstance(first, str):
            return first
    if isinstance(value, dict):
        return value.get("displayName") or value.get("shortName") or default
    return default


def _participant_name(participant: Any) -> str:
    """Extract displayName/shortName from a single participants[] entry."""
    if not isinstance(participant, dict):
        return ""
    athlete = participant.get("athlete") or {}
    return athlete.get("displayName") or athlete.get("shortName") or ""


def _sub_players(play: dict) -> tuple[str, str]:
    """Return (player_in, player_out) for a substitution play.

    ESPN's keyEvents participants are ordered [player_in, player_out] — the
    player coming ON is listed first.  A ``type.text`` field ("Off" / "On") is
    used when present to override positional ordering.
    """
    participants = play.get("participants") or []
    player_in = ""
    player_out = ""

    for p in participants:
        name = _participant_name(p)
        if not name:
            continue
        type_text = (((p.get("type") or {}).get("text")) or "").lower()
        if type_text in ("on", "in", "substitution in"):
            player_in = name
        elif type_text in ("off", "out", "substitution out"):
            player_out = name

    # Positional fallback: ESPN keyEvents sends [on_player, off_player]
    if not player_in and not player_out and len(participants) >= 2:
        player_in = _participant_name(participants[0]) or "Unknown"
        player_out = _participant_name(participants[1]) or "Unknown"
    elif not player_in and not player_out and len(participants) == 1:
        player_in = _participant_name(participants[0]) or "Unknown"

    return player_in or "Unknown", player_out or "Unknown"


def _parse_wallclock(raw: Any) -> datetime | None:
    """Parse ESPN's ISO ``wallclock`` (real-world time of a play), if present."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _clock_elapsed(clock: dict) -> int | None:
    """Convert an ESPN clock dict to an integer match minute.

    ESPN's ``clock.value`` is total elapsed seconds.  ``clock.displayValue``
    is a human-readable string like ``"54:32"`` — we prefer that when available
    since it avoids a division and already encodes the correct minute.
    """
    display = (clock.get("displayValue") or "").strip()
    if display:
        # displayValue format is "MM:SS" — take the minutes portion.
        minute_part = display.split(":")[0]
        if minute_part.isdigit():
            return int(minute_part)
    value = clock.get("value")
    if isinstance(value, (int, float)) and value > 0:
        return int(value) // 60
    return None


@dataclass(frozen=True)
class EspnFixtureRef:
    event_id: str
    match: MatchState


class EspnClient:
    def __init__(self, team_id: str = "9727", team_name: str = "Vancouver Whitecaps", timeout_seconds: int = 15):
        self.team_id = str(team_id)
        self.team_name = team_name.lower()
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    async def _get(self, url: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        # A per-request timeout lets live-match polling fail fast instead of
        # waiting the default 15s on a slow ESPN response.
        kwargs: dict[str, Any] = {"params": params}
        if timeout is not None:
            kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout)
        async with self._session.get(url, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    def _is_target_team(self, home: dict[str, Any], away: dict[str, Any], home_name: str, away_name: str) -> bool:
        home_id = str((home.get("team") or {}).get("id") or "")
        away_id = str((away.get("team") or {}).get("id") or "")

        if self.team_id and (self.team_id == home_id or self.team_id == away_id):
            return True

        return self.team_name in home_name.lower() or self.team_name in away_name.lower()

    def _extract_match(self, event: dict[str, Any]) -> MatchState | None:
        comp = (event.get("competitions") or [{}])[0]
        competitors = comp.get("competitors") or []
        if len(competitors) < 2:
            return None

        home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
        away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

        home_team = home.get("team") or {}
        away_team = away.get("team") or {}
        home_name = home_team.get("displayName", "Home")
        away_name = away_team.get("displayName", "Away")
        home_logo = home_team.get("logo", "")
        away_logo = away_team.get("logo", "")

        if not self._is_target_team(home, away, home_name, away_name):
            return None

        status = event.get("status") or {}
        status_type = status.get("type") or {}
        short_detail = status_type.get("shortDetail") or ""
        elapsed = None
        m = re.search(r"(\d+)", short_detail)
        if m:
            elapsed = int(m.group(1))

        starts_at = None
        date_raw = event.get("date")
        if date_raw:
            starts_at = datetime.fromisoformat(date_raw.replace("Z", "+00:00")).astimezone(timezone.utc)

        # Venue
        venue = (comp.get("venue") or {}).get("fullName", "")

        # Broadcasts (flag Canadian networks with 🇨🇦)
        broadcasts: list[str] = []
        _seen: set[str] = set()

        def _add_broadcast(name: str, is_canadian: bool = False) -> None:
            upper = name.upper()
            if upper in _seen:
                return
            _seen.add(upper)
            # Swap US-only networks for Canadian equivalents.
            replacement = _CA_BROADCAST_REPLACEMENTS.get(upper)
            if replacement:
                # Use the replacement key so a duplicate FS2+TUDN entry only appears once.
                replacement_key = replacement.upper()
                if replacement_key not in _seen:
                    _seen.add(replacement_key)
                    broadcasts.append(replacement)
                return
            if is_canadian or upper in _CANADIAN_NETWORKS:
                broadcasts.append(f"{name} \U0001f1e8\U0001f1e6")
            else:
                broadcasts.append(name)

        for b in comp.get("broadcasts", []):
            names = b.get("names", [])
            if names:
                for name in names:
                    _add_broadcast(name)
            else:
                media = b.get("media", {})
                short = media.get("shortName") or media.get("name", "")
                if short:
                    _add_broadcast(short)
        for gb in comp.get("geoBroadcasts", []):
            media = gb.get("media", {})
            short = media.get("shortName") or media.get("name", "")
            if not short:
                continue
            lang = gb.get("lang", "")
            is_ca = "ca" in lang.lower().split("-") if lang else False
            _add_broadcast(short, is_canadian=is_ca)

        # ESPN doesn't include Canadian broadcasts — inject TSN from
        # the published TSN schedule when the match date matches.
        if starts_at and "TSN" not in _seen:
            local = starts_at.astimezone(ZoneInfo("America/Vancouver"))
            if local.year == 2026 and (local.month, local.day) in _TSN_SCHEDULE_2026:
                broadcasts.append("TSN \U0001f1e8\U0001f1e6")
                _seen.add("TSN")

        return MatchState(
            fixture_id=int(event.get("id")),
            home_name=home_name,
            away_name=away_name,
            home_goals=int(home.get("score") or 0),
            away_goals=int(away.get("score") or 0),
            elapsed=elapsed,
            short_status=(status_type.get("state") or "pre").upper(),
            long_status=status_type.get("detail") or status_type.get("description") or "",
            starts_at=starts_at,
            venue=venue,
            broadcasts=tuple(broadcasts),
            home_logo=home_logo,
            away_logo=away_logo,
            home_color=str(home_team.get("color") or ""),
            away_color=str(away_team.get("color") or ""),
            home_alt_color=str(home_team.get("alternateColor") or ""),
            away_alt_color=str(away_team.get("alternateColor") or ""),
            headline=self._competition_headline(comp),
            home_abbr=str(home_team.get("abbreviation") or ""),
            away_abbr=str(away_team.get("abbreviation") or ""),
        )

    @staticmethod
    def _competition_headline(comp: dict[str, Any]) -> str:
        """Round name ESPN attaches to cup and playoff matches, if any."""
        for note in comp.get("notes") or []:
            if isinstance(note, dict) and note.get("headline"):
                return str(note["headline"]).strip()
        return ""

    async def get_current_or_next_whitecaps_fixture(
        self, timeout: float | None = None
    ) -> tuple[MatchState | None, str | None]:
        now = datetime.now(timezone.utc).date()
        candidates: list[EspnFixtureRef] = []

        # Public-ESPN-API docs show team-filtered scoreboard usage.
        for offset in (-1, 0, 1, 2, 3):
            day = now + timedelta(days=offset)
            payload = await self._get(
                ESPN_SCOREBOARD_URL, {"dates": day.strftime("%Y%m%d"), "team": self.team_id}, timeout=timeout
            )
            for event in payload.get("events", []):
                match = self._extract_match(event)
                if match is not None:
                    candidates.append(EspnFixtureRef(event_id=str(event.get("id")), match=match))

        if not candidates:
            return None, None

        in_progress = [c for c in candidates if c.match.state == "in"]
        if in_progress:
            chosen = sorted(in_progress, key=lambda c: c.match.elapsed or 0)[0]
            return chosen.match, chosen.event_id

        upcoming = [c for c in candidates if c.match.starts_at is not None and c.match.starts_at >= datetime.now(timezone.utc)]
        if upcoming:
            chosen = sorted(upcoming, key=lambda c: c.match.starts_at)[0]
            return chosen.match, chosen.event_id

        chosen = sorted(candidates, key=lambda c: c.match.starts_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)[0]
        return chosen.match, chosen.event_id

    async def get_upcoming_fixtures(self, days_ahead: int = 14) -> list[MatchState]:
        today = datetime.now(timezone.utc).date()
        now_utc = datetime.now(timezone.utc)

        seen: set[int] = set()
        upcoming: list[MatchState] = []

        for offset in range(0, days_ahead + 1):
            day = today + timedelta(days=offset)
            payload = await self._get(
                ESPN_SCOREBOARD_URL,
                {"dates": day.strftime("%Y%m%d"), "team": self.team_id},
            )
            for event in payload.get("events", []):
                match = self._extract_match(event)
                if match is not None and match.fixture_id not in seen:
                    seen.add(match.fixture_id)
                    if match.starts_at and match.starts_at > now_utc:
                        upcoming.append(match)

        upcoming.sort(key=lambda m: m.starts_at)
        return upcoming[:5]

    async def get_standings(self) -> list[StandingsEntry]:
        payload = await self._get(ESPN_STANDINGS_URL, {})
        entries: list[StandingsEntry] = []

        # Handle conference-based structure (MLS has Eastern/Western)
        raw_entries: list[dict] = []
        if "children" in payload:
            for child in payload["children"]:
                for entry in child.get("standings", {}).get("entries", []):
                    raw_entries.append(entry)
        else:
            for entry in payload.get("standings", {}).get("entries", []):
                raw_entries.append(entry)

        # Sort by points descending (goal difference as tiebreaker)
        def _points_sort_key(entry: dict) -> tuple[int, int]:
            stats = {s.get("name", ""): s.get("value", 0) for s in entry.get("stats", [])}
            return (int(stats.get("points", 0)), int(stats.get("pointDifferential", 0)))

        raw_entries.sort(key=_points_sort_key, reverse=True)

        for idx, entry in enumerate(raw_entries, 1):
            team = entry.get("team", {})
            stats = {s.get("name", ""): s.get("value", 0) for s in entry.get("stats", [])}
            entries.append(StandingsEntry(
                rank=idx,
                team_name=team.get("displayName", "Unknown"),
                played=int(stats.get("gamesPlayed", 0)),
                wins=int(stats.get("wins", 0)),
                draws=int(stats.get("ties", stats.get("draws", 0))),
                losses=int(stats.get("losses", 0)),
                goals_for=int(stats.get("pointsFor", 0)),
                goals_against=int(stats.get("pointsAgainst", 0)),
                goal_difference=int(stats.get("pointDifferential", 0)),
                points=int(stats.get("points", 0)),
            ))

        return entries

    async def get_summary(self, event_id: str, timeout: float | None = None) -> dict[str, Any]:
        """Fetch the match summary: score, status and key events in one call."""
        return await self._get(ESPN_SUMMARY_URL, {"event": event_id}, timeout=timeout)

    @staticmethod
    def live_update_from_summary(payload: dict[str, Any], event_id: str) -> dict[str, Any] | None:
        """Read the live score and status from a summary's ``header``.

        Returns MatchState field updates, or None if the payload isn't the
        expected match or is missing what we need (caller then falls back to
        the scoreboard).
        """
        header = payload.get("header") or {}
        if str(header.get("id") or "") != str(event_id):
            return None
        comp = (header.get("competitions") or [{}])[0]
        competitors = comp.get("competitors") or []
        home = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away = next((c for c in competitors if c.get("homeAway") == "away"), None)
        status_type = ((comp.get("status") or {}).get("type")) or {}
        state = status_type.get("state")
        if home is None or away is None or state not in ("pre", "in", "post"):
            return None
        try:
            home_goals = int(home.get("score") or 0)
            away_goals = int(away.get("score") or 0)
        except (TypeError, ValueError):
            return None

        detail = status_type.get("shortDetail") or status_type.get("detail") or ""
        m = re.search(r"(\d+)", detail)
        return {
            "home_goals": home_goals,
            "away_goals": away_goals,
            "elapsed": int(m.group(1)) if m else None,
            "short_status": state.upper(),
            "long_status": status_type.get("detail") or status_type.get("description") or "",
        }

    async def get_key_events(self, event_id: str, fixture_id: int, timeout: float | None = None) -> list[KeyEvent]:
        """Fetch all key events from the ESPN summary in a single API call."""
        payload = await self.get_summary(event_id, timeout=timeout)
        return self.parse_key_events(payload, fixture_id)

    def parse_key_events(self, payload: dict[str, Any], fixture_id: int) -> list[KeyEvent]:
        # Prefer the curated keyEvents list; fall back to all plays.
        plays = payload.get("keyEvents") or payload.get("plays") or []
        events: list[KeyEvent] = []

        for play in plays:
            event_type = self._classify_play(play)
            if event_type is None:
                continue

            team = ((play.get("team") or {}).get("displayName")) or "Unknown"
            elapsed = _clock_elapsed(play.get("clock") or {})
            text = play.get("text") or ""

            if event_type == "substitution":
                player_name, detail = _sub_players(play)
            elif event_type in ("goal", "penalty_goal", "own_goal"):
                player_name, detail = self._extract_goal_info(play)
            elif event_type in ("yellow_card", "red_card"):
                player_name = self._extract_player(play)
                detail = ""
            else:
                player_name = self._extract_player(play)
                detail = text

            events.append(KeyEvent(
                fixture_id=fixture_id,
                elapsed=elapsed,
                team_name=team,
                event_type=event_type,
                text=text,
                player_name=player_name,
                detail=detail,
                wallclock=_parse_wallclock(play.get("wallclock")),
            ))

        return events

    @staticmethod
    def _classify_play(play: dict) -> str | None:
        """Classify an ESPN play into a key event type, or None to skip."""
        play_type = ((play.get("type") or {}).get("text") or "").lower()
        text = (play.get("text") or "").lower()

        # VAR / video review — check before goals since VAR text often contains "goal"
        if "var" in play_type or "var" in text or "video review" in play_type or "video review" in text:
            return "var"
        if "no goal" in play_type or "no goal" in text:
            return None
        if "own goal" in play_type or "own goal" in text:
            return "own_goal"
        has_penalty = "penalty" in play_type or "penalty" in text
        if has_penalty:
            if "miss" in play_type or "miss" in text or "saved" in play_type or "saved" in text:
                return "penalty_miss"
            if "goal" in play_type or "goal" in text or "scored" in play_type or "scored" in text:
                return "penalty_goal"
        if "red card" in play_type or "red card" in text:
            return "red_card"
        if "yellow card" in play_type or "yellow card" in text or "booking" in play_type or "booking" in text:
            return "yellow_card"
        # Exclude plays that mention "goal" but are not scoring events.
        # "Goal Kick" is extremely common and must be filtered before the
        # general "goal" check; the fallback from keyEvents → plays exposes
        # these to the classifier, especially in the opening minutes.
        if "goal kick" in play_type or "goal kick" in text:
            return None
        if "goal" in play_type or "goal" in text:
            return "goal"
        if "substitution" in play_type or "substitution" in text:
            return "substitution"
        return None

    @staticmethod
    def _extract_player(play: dict) -> str:
        """Extract primary player name from participants or text."""
        for p in play.get("participants", []):
            if isinstance(p, dict):
                athlete = p.get("athlete", {})
                if isinstance(athlete, dict):
                    name = athlete.get("displayName") or athlete.get("shortName")
                    if name:
                        return name
        original_text = play.get("text") or ""
        parts = original_text.split(" - ", 1)
        if len(parts) > 1:
            name_part = parts[1].strip()
            paren = name_part.find("(")
            if paren > 0:
                name_part = name_part[:paren].strip()
            dot = name_part.find(".")
            if dot > 0:
                name_part = name_part[:dot].strip()
            if name_part:
                return name_part
        return "Unknown"

    @staticmethod
    def _extract_goal_info(play: dict) -> tuple[str, str]:
        """Extract scorer and assist from a goal play. Returns (scorer, assist)."""
        scorer = ""
        for p in play.get("participants", []):
            if isinstance(p, dict):
                athlete = p.get("athlete", {})
                if isinstance(athlete, dict):
                    name = athlete.get("displayName") or athlete.get("shortName")
                    if name:
                        scorer = name
                        break

        text = play.get("text") or ""
        assist = ""
        m = re.search(r'[Aa]ssisted by ([^.]+)', text)
        if m:
            assist = m.group(1).strip()
        else:
            m = re.search(r'\(([^)]+)\)', text)
            if m:
                inner = m.group(1).strip().lower()
                skip = {"penalty", "header", "right foot", "left foot", "own goal", "free kick"}
                if inner not in skip:
                    assist = m.group(1).strip()

        if not scorer:
            parts = text.split(" - ", 1)
            if len(parts) > 1:
                name_part = parts[1].strip()
                for sep in (".", "("):
                    idx = name_part.find(sep)
                    if idx > 0:
                        name_part = name_part[:idx].strip()
                if name_part:
                    scorer = name_part

        return scorer or "Unknown", assist

