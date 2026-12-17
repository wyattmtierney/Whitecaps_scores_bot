from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import aiohttp


BASE_URL = "https://v3.football.api-sports.io"

PRE_MATCH_CODES = {"TBD", "NS", "PST", "CANC", "ABD", "AWD", "WO"}
IN_MATCH_CODES = {"1H", "HT", "2H", "ET", "BT", "P", "LIVE", "INT"}
FINAL_CODES = {"FT", "AET", "PEN"}


@dataclass(frozen=True)
class LineupPlayer:
    name: str
    short_name: str
    jersey: str
    position: str            # ESPN abbreviation, e.g. "G", "CD-L", "AM-R", "F"
    formation_place: int | None
    starter: bool


@dataclass(frozen=True)
class TeamLineup:
    team_name: str
    home_away: str           # "home" or "away"
    formation: str           # e.g. "4-2-3-1", or "" if ESPN didn't say
    starters: tuple[LineupPlayer, ...]
    bench: tuple[LineupPlayer, ...]


@dataclass(frozen=True)
class H2HGame:
    """A past meeting, from the Whitecaps' side."""
    date: str                # "Nov 22, 2026"
    at_vs: str               # "vs" (home) or "at" (away)
    opponent: str
    wc_goals: int
    opp_goals: int
    result: str              # "W", "D" or "L"
    competition: str


@dataclass(frozen=True)
class BettingOdds:
    provider: str
    whitecaps: str           # American odds, e.g. "+120"
    draw: str
    opponent: str
    over_under: str


@dataclass(frozen=True)
class Absence:
    team: str
    player: str
    status: str              # "Out", "Questionable", "Suspended"...
    detail: str              # "Knee", "Red card"...


@dataclass(frozen=True)
class MatchFacts:
    h2h: tuple[H2HGame, ...] = ()
    odds: BettingOdds | None = None
    absences: tuple[Absence, ...] = ()
    absences_reported: tuple[str, ...] = ()   # teams ESPN gave a list for, even if empty

    @property
    def empty(self) -> bool:
        return not self.h2h and self.odds is None and not self.absences_reported


@dataclass(frozen=True)
class MatchState:
    fixture_id: int
    home_name: str
    away_name: str
    home_goals: int | None
    away_goals: int | None
    elapsed: int | None
    short_status: str
    long_status: str
    starts_at: datetime | None
    venue: str = ""
    broadcasts: tuple[str, ...] = ()
    home_logo: str = ""
    away_logo: str = ""
    # Team colours as hex without "#" (ESPN team.color / alternateColor), and
    # the competition note, e.g. "Western Conference Semifinal". Optional:
    # only ESPN provides them, and only the match-day banner uses them.
    home_color: str = ""
    away_color: str = ""
    home_alt_color: str = ""
    away_alt_color: str = ""
    headline: str = ""
    # Competition metadata for theme selection (see design.py): ESPN season
    # slug/type, API-Football league name/round. The 2026 MLS Cup Final
    # arrived with slug "mls-cup" and no headline at all.
    round_notes: tuple[str, ...] = ()
    competition_slug: str = ""
    competition_type: int | None = None
    competition_name: str = ""
    competition_round: str = ""
    home_abbr: str = ""
    away_abbr: str = ""
    home_shootout: int | None = None
    away_shootout: int | None = None

    @property
    def has_shootout(self) -> bool:
        detail = self.long_status.lower()
        return (
            self.home_shootout is not None or self.away_shootout is not None
            or self.short_status.upper() in {"PEN", "P"}
            or any(hint in detail for hint in ("penalt", "shootout", "shoot-out"))
        )

    @property
    def state(self) -> str:
        short = (self.short_status or "").upper()
        if short in {"IN", *IN_MATCH_CODES}:
            return "in"
        if short in {"POST", *FINAL_CODES}:
            return "post"
        return "pre"

    @property
    def is_halftime(self) -> bool:
        short = (self.short_status or "").upper()
        if short == "HT":
            return True
        long_lower = (self.long_status or "").lower()
        return "halftime" in long_lower or "half time" in long_lower or "half-time" in long_lower


@dataclass(frozen=True)
class SubstitutionEvent:
    fixture_id: int
    elapsed: int | None
    team_name: str
    player_in: str
    player_out: str

    @property
    def dedupe_key(self) -> str:
        return f"{self.fixture_id}:{self.elapsed}:{self.team_name}:{self.player_in}:{self.player_out}"


@dataclass(frozen=True)
class CardEvent:
    fixture_id: int
    elapsed: int | None
    team_name: str
    player_name: str
    card_type: str  # "Yellow Card" or "Red Card"

    @property
    def dedupe_key(self) -> str:
        return f"{self.fixture_id}:{self.elapsed}:{self.team_name}:{self.player_name}:{self.card_type}"


@dataclass(frozen=True)
class KeyEvent:
    """A unified match event parsed from ESPN's plays/keyEvents array."""
    fixture_id: int
    elapsed: int | None
    team_name: str
    event_type: str  # goal, own_goal, penalty_goal, penalty_miss, yellow_card, red_card, substitution, var
    text: str
    player_name: str
    detail: str  # assist for goals, player_out for subs, reason for VAR, etc.
    # Real-world time ESPN recorded the event, when provided. Used only to
    # measure how far behind the bot's posts are; not part of dedupe.
    wallclock: datetime | None = None

    @property
    def dedupe_key(self) -> str:
        return f"{self.fixture_id}:{self.elapsed}:{self.team_name}:{self.event_type}:{self.player_name}"


@dataclass(frozen=True)
class StandingsEntry:
    rank: int
    team_name: str
    played: int
    wins: int
    draws: int
    losses: int
    goals_for: int
    goals_against: int
    goal_difference: int
    points: int


class ApiFootballClient:
    def __init__(self, api_key: str | None, timeout_seconds: int = 15):
        if not api_key:
            raise ValueError("API-Football client requires an API key.")
        self._headers = {
            "x-apisports-key": api_key,
        }
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout, headers=self._headers)
        async with self._session.get(f"{BASE_URL}{path}", params=params) as response:
            response.raise_for_status()
            return await response.json()

    @staticmethod
    def errors(payload: dict[str, Any]) -> str:
        """API-Football reports problems (bad key, plan limits, quota) in an
        ``errors`` field on an HTTP 200 response. Empty string if none."""
        errs = payload.get("errors") or {}
        if isinstance(errs, dict):
            return "; ".join(f"{k}: {v}" for k, v in errs.items())
        if isinstance(errs, list):
            return "; ".join(str(e) for e in errs)
        return str(errs)

    async def check(self, team_id: int) -> list[str]:
        """Startup diagnostic: plan, quota, team ID and fixture access.

        Uses at most 4 requests, and /status doesn't count against the
        daily quota. Returns log lines; never raises.
        """
        lines: list[str] = []
        try:
            status = await self._get("/status", {})
            err = self.errors(status)
            resp = status.get("response") or {}
            if isinstance(resp, list):  # API-Football returns [] when the key is rejected
                resp = {}
            sub = resp.get("subscription") or {}
            req = resp.get("requests") or {}
            if err:
                lines.append(f"status error: {err}")
            lines.append(
                f"plan {sub.get('plan', '?')} (active={sub.get('active', '?')}, ends {sub.get('end', '?')}); "
                f"requests today {req.get('current', '?')}/{req.get('limit_day', '?')}"
            )

            team = await self._get("/teams", {"id": team_id})
            err = self.errors(team)
            items = team.get("response") or []
            name = ((items[0] if items else {}).get("team") or {}).get("name", "")
            resolved = team_id
            if err:
                lines.append(f"team {team_id} error: {err}")
            if "whitecaps" in name.lower() or "vancouver" in name.lower():
                lines.append(f"team id {team_id} is {name!r}: OK")
            else:
                lines.append(f"team id {team_id} is {name or 'not found'!r}: NOT the Whitecaps; searching")
                found = await self._get("/teams", {"search": "Vancouver"})
                err = self.errors(found)
                if err:
                    lines.append(f"team search error: {err}")
                matches = [
                    (t.get("team") or {}) for t in (found.get("response") or [])
                ]
                listed = ", ".join(f"{t.get('id')}={t.get('name')} ({t.get('country')})" for t in matches) or "none"
                lines.append(f"teams matching 'Vancouver': {listed}")
                caps = next((t for t in matches if "whitecaps" in str(t.get("name", "")).lower()), None)
                if caps:
                    resolved = int(caps["id"])
                    lines.append(f"set WHITECAPS_TEAM_ID={resolved} on Railway")

            fixtures = await self._get("/fixtures", {"team": resolved, "next": 5})
            err = self.errors(fixtures)
            if err:
                lines.append(f"next fixtures error: {err}")
            upcoming = fixtures.get("response") or []
            lines.append(f"next fixtures returned: {len(upcoming)}")
            for item in upcoming:
                fx, lg, tm = item.get("fixture") or {}, item.get("league") or {}, item.get("teams") or {}
                lines.append(
                    f"  {fx.get('date', '?')[:16]}  {(tm.get('home') or {}).get('name')} vs "
                    f"{(tm.get('away') or {}).get('name')}  [{lg.get('name')} {lg.get('season')}]"
                )
        except Exception as exc:  # noqa: BLE001 - a diagnostic must never break startup
            lines.append(f"check failed: {type(exc).__name__}: {exc}")
        return lines

    @staticmethod
    def _to_match_state(item: dict[str, Any]) -> MatchState:
        fixture = item.get("fixture", {})
        league = item.get("league") or {}
        teams = item.get("teams", {})
        goals = item.get("goals", {})
        status = fixture.get("status", {})
        penalties = (item.get("score") or {}).get("penalty") or {}

        starts_at_raw = fixture.get("date")
        starts_at = None
        if starts_at_raw:
            starts_at = datetime.fromisoformat(starts_at_raw.replace("Z", "+00:00")).astimezone(timezone.utc)

        return MatchState(
            fixture_id=fixture.get("id"),
            home_name=teams.get("home", {}).get("name", "Home"),
            away_name=teams.get("away", {}).get("name", "Away"),
            home_goals=goals.get("home"),
            away_goals=goals.get("away"),
            home_shootout=penalties.get("home"),
            away_shootout=penalties.get("away"),
            elapsed=status.get("elapsed"),
            short_status=status.get("short", ""),
            long_status=status.get("long", ""),
            starts_at=starts_at,
            venue=((fixture.get("venue") or {}).get("name") or ""),
            competition_name=str(league.get("name") or ""),
            competition_round=str(league.get("round") or ""),
            headline=(str(league.get("round") or "") if any(w in str(league.get("round") or "").lower() for w in ("final", "semi", "quarter")) else ""),
        )

    async def get_live_whitecaps_fixture(self, team_id: int) -> MatchState | None:
        payload = await self._get("/fixtures", {"team": team_id, "live": "all"})
        response_items = payload.get("response", [])
        if not response_items:
            return None

        item = sorted(
            response_items,
            key=lambda x: x.get("fixture", {}).get("status", {}).get("elapsed") or 0,
        )[0]

        return self._to_match_state(item)

    async def get_next_whitecaps_fixture(self, team_id: int) -> MatchState | None:
        payload = await self._get("/fixtures", {"team": team_id, "next": 1})
        response_items = payload.get("response", [])
        if not response_items:
            return None
        return self._to_match_state(response_items[0])

    async def get_current_or_next_whitecaps_fixture(self, team_id: int) -> MatchState | None:
        live = await self.get_live_whitecaps_fixture(team_id)
        if live:
            return live
        return await self.get_next_whitecaps_fixture(team_id)

    async def get_substitutions(self, fixture_id: int) -> list[SubstitutionEvent]:
        payload = await self._get("/fixtures/events", {"fixture": fixture_id})
        subs: list[SubstitutionEvent] = []
        for event in payload.get("response", []):
            if (event.get("type") or "").lower() != "subst":
                continue

            subs.append(
                SubstitutionEvent(
                    fixture_id=fixture_id,
                    elapsed=event.get("time", {}).get("elapsed"),
                    team_name=event.get("team", {}).get("name", "Unknown team"),
                    player_in=event.get("assist", {}).get("name") or "Unknown in",
                    player_out=event.get("player", {}).get("name") or "Unknown out",
                )
            )

        subs.sort(key=lambda s: s.elapsed or 0)
        return subs


async def with_retry(coro_factory, retries: int = 3, delay_seconds: float = 1.0):
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return await coro_factory()
        except Exception as err:  # noqa: BLE001
            last_error = err
            if attempt == retries:
                break
            await asyncio.sleep(delay_seconds * attempt)
    raise RuntimeError(f"Operation failed after {retries} attempts") from last_error
