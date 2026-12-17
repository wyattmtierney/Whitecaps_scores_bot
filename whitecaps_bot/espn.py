from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from whitecaps_bot.competition import espn_context

from whitecaps_bot.apifootball import (
    Absence,
    BettingOdds,
    H2HGame,
    KeyEvent,
    LineupPlayer,
    MatchFacts,
    MatchState,
    StandingsEntry,
    TeamLineup,
)


logger = logging.getLogger("whitecaps_bot.espn")
# The same ESPN API is served from both hosts; see EspnClient._get.
ESPN_HOSTS = ["site.api.espn.com", "site.web.api.espn.com"]
ESPN_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
ESPN_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/summary"
ESPN_STANDINGS_URL = "https://site.api.espn.com/apis/v2/sports/soccer/usa.1/standings"

def _optional_score(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value.strip()):
        return int(value)
    return None


def _status_text(status: dict) -> str:
    primary = status.get("detail") or status.get("description") or status.get("shortDetail") or ""
    # Keep the normal text stable, but don't lose a shootout flag found only
    # in a machine-readable status name or another detail field.
    hints = " ".join(str(status.get(k) or "") for k in ("name", "detail", "description", "shortDetail")).lower()
    if any(hint in hints for hint in ("penalt", "shootout", "shoot-out", "full pk")):
        return f"{primary} (shootout)".strip()
    return primary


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


# aiohttp's default "Python/3.x aiohttp/3.x" agent is the kind of client
# ESPN's CDN tends to turn away. Identify as an ordinary JSON client.
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; VWFCLiveBot/1.0; +https://github.com/wyattmtierney/whitecaps_scores_bot)",
    "Accept": "application/json",
}


def _on_host(url: str, host: str) -> str:
    """The same ESPN URL on another host."""
    scheme, rest = url.split("://", 1)
    parts = rest.split("/", 1)
    return f"{scheme}://{host}/{parts[1] if len(parts) > 1 else ''}"


def _brief(exc: BaseException) -> str:
    status = getattr(exc, "status", None)
    return f"HTTP {status}" if status else type(exc).__name__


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
        self._host_index = 0

    async def _get(self, url: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        """GET JSON from ESPN, trying the other public host if one refuses.

        ESPN has been answering some requests from Railway with 403 since
        Dec 2026. The same API is served from two hosts; when one refuses
        (403/429) the request is retried on the other, and whichever
        answered is tried first next time.
        """
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout, headers=REQUEST_HEADERS)
        # A per-request timeout lets live-match polling fail fast instead of
        # waiting the default 15s on a slow ESPN response.
        kwargs: dict[str, Any] = {"params": params}
        if timeout is not None:
            kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout)

        order = ESPN_HOSTS[self._host_index:] + ESPN_HOSTS[:self._host_index]
        last_error: aiohttp.ClientResponseError | None = None
        for host in order:
            target = _on_host(url, host)
            async with self._session.get(target, **kwargs) as response:
                if response.status in (403, 429):
                    last_error = aiohttp.ClientResponseError(
                        response.request_info, response.history,
                        status=response.status, message=response.reason or "", headers=response.headers,
                    )
                    logger.warning("ESPN %s refused (HTTP %s); trying the other host", host, response.status)
                    continue
                response.raise_for_status()
                data = await response.json()
            new_index = ESPN_HOSTS.index(host)
            if new_index != self._host_index:
                logger.info("ESPN: now using %s", host)
                self._host_index = new_index
            return data
        assert last_error is not None
        raise last_error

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
            home_goals=_optional_score(home.get("score")),
            away_goals=_optional_score(away.get("score")),
            elapsed=elapsed,
            short_status=(status_type.get("state") or "pre").upper(),
            long_status=_status_text(status_type),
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
            **espn_context(event, comp),
            competition_slug=str((event.get("season") or {}).get("slug") or ""),
            competition_type=(event.get("season") or {}).get("type")
            if isinstance((event.get("season") or {}).get("type"), int) else None,
            home_abbr=str(home_team.get("abbreviation") or ""),
            away_abbr=str(away_team.get("abbreviation") or ""),
            home_shootout=_optional_score(home.get("shootoutScore")),
            away_shootout=_optional_score(away.get("shootoutScore")),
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
        # ESPN sometimes rejects one day's query (403 since Dec 2026, usually
        # yesterday's date). Skip that day rather than throw away the other
        # four; only give up if every day fails.
        failures: list[BaseException] = []
        for offset in (-1, 0, 1, 2, 3):
            day = now + timedelta(days=offset)
            try:
                payload = await self._get(
                    ESPN_SCOREBOARD_URL, {"dates": day.strftime("%Y%m%d"), "team": self.team_id}, timeout=timeout
                )
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                failures.append(exc)
                logger.warning("ESPN scoreboard for %s failed (%s); skipping that day", day.isoformat(), _brief(exc))
                continue
            for event in payload.get("events", []):
                match = self._extract_match(event)
                if match is not None:
                    candidates.append(EspnFixtureRef(event_id=str(event.get("id")), match=match))

        if len(failures) == 5:
            raise failures[-1]
        return self._choose(candidates)

    @staticmethod
    def _choose(candidates: list[EspnFixtureRef]) -> tuple[MatchState | None, str | None]:
        """Live match first, then the next one, then the most recent."""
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

    async def get_lineups(self, event_id: str, timeout: float | None = None) -> list[TeamLineup]:
        """Both teams' lineups from the match summary; [] until ESPN has them."""
        return self.parse_lineups(await self.get_summary(event_id, timeout=timeout))

    @staticmethod
    def parse_lineups(payload: dict[str, Any]) -> list[TeamLineup]:
        lineups = []
        for entry in payload.get("rosters") or []:
            if not isinstance(entry, dict):
                continue
            team = entry.get("team") or {}
            formation = entry.get("formation") or ""
            if isinstance(formation, dict):
                formation = formation.get("name") or formation.get("summary") or ""
            starters, bench = [], []
            for row in entry.get("roster") or []:
                if not isinstance(row, dict):
                    continue
                athlete = row.get("athlete") or {}
                name = str(athlete.get("displayName") or athlete.get("fullName") or "").strip()
                if not name:
                    continue
                position = row.get("position") or athlete.get("position") or {}
                try:
                    raw_place = row.get("formationPlace")
                    place = int(raw_place) if raw_place not in (None, "", "0", 0) else None
                except (TypeError, ValueError):
                    place = None
                player = LineupPlayer(
                    name=name,
                    short_name=str(athlete.get("shortName") or name).strip(),
                    jersey=str(row.get("jersey") or athlete.get("jersey") or "").strip(),
                    position=str(position.get("abbreviation") or "").strip() if isinstance(position, dict) else "",
                    formation_place=place,
                    starter=bool(row.get("starter")),
                )
                (starters if player.starter else bench).append(player)
            lineups.append(TeamLineup(
                team_name=str(team.get("displayName") or team.get("name") or "").strip(),
                home_away=str(entry.get("homeAway") or ""),
                formation=str(formation).strip(),
                starters=tuple(starters),
                bench=tuple(bench),
            ))
        return lineups

    async def get_match_facts(self, event_id: str, timeout: float | None = None) -> MatchFacts:
        """Head-to-head, odds and availability from the match summary."""
        return self.parse_match_facts(await self.get_summary(event_id, timeout=timeout))

    @staticmethod
    def _is_wc(name: str) -> bool:
        n = (name or "").lower()
        return "whitecaps" in n or "vancouver" in n

    @classmethod
    def parse_match_facts(cls, payload: dict[str, Any]) -> MatchFacts:
        """Whatever of head-to-head, odds and availability ESPN included.

        ESPN fills these in unevenly by league and match, so each section is
        read defensively and skipped if it isn't there or doesn't parse.
        """
        return MatchFacts(
            h2h=tuple(cls._parse_h2h(payload)),
            odds=cls._parse_odds(payload),
            **cls._parse_absences(payload),
        )

    @classmethod
    def _parse_h2h(cls, payload: dict[str, Any]) -> list[H2HGame]:
        games: list[H2HGame] = []
        for block in payload.get("headToHeadGames") or []:
            if not isinstance(block, dict):
                continue
            perspective = ((block.get("team") or {}).get("displayName") or "")
            ours = cls._is_wc(perspective)
            for ev in block.get("events") or []:
                if not isinstance(ev, dict):
                    continue
                result = str(ev.get("gameResult") or "").upper()[:1]
                score = re.findall(r"\d+", str(ev.get("score") or ""))
                if result not in ("W", "D", "L") or len(score) < 2:
                    continue
                a, b = int(score[0]), int(score[1])
                hi, lo = max(a, b), min(a, b)
                # ESPN's score order isn't fixed; orient it by the result.
                mine, theirs = (hi, lo) if result == "W" else (lo, hi) if result == "L" else (a, b)
                at_vs = "at" if str(ev.get("atVs") or "").strip() in ("@", "at") else "vs"
                opponent = ((ev.get("opponent") or {}).get("displayName") or "")
                if not ours:
                    # Listed from the opponent's side: flip it.
                    result = {"W": "L", "L": "W"}.get(result, result)
                    mine, theirs = theirs, mine
                    at_vs = "vs" if at_vs == "at" else "at"
                    opponent = perspective
                raw_date = str(ev.get("gameDate") or "")
                try:
                    when = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    date = f"{when.strftime('%b')} {when.day}, {when.year}"
                except ValueError:
                    date = raw_date[:10]
                games.append(H2HGame(
                    date=date, at_vs=at_vs, opponent=opponent, wc_goals=mine, opp_goals=theirs,
                    result=result,
                    competition=str(ev.get("leagueAbbreviation") or ev.get("leagueName")
                                    or ev.get("competitionName") or ""),
                ))
            if games:
                break  # one block is enough; the other team's is the mirror image
        return games[:5]

    @staticmethod
    def _american(value: Any) -> str:
        """+150 / -120 from the shapes ESPN uses for a moneyline."""
        if isinstance(value, dict):
            for key in ("american", "moneyLine", "value", "odds"):
                if key in value:
                    return EspnClient._american(value[key])
            for key in ("close", "current", "open"):
                if isinstance(value.get(key), dict):
                    found = EspnClient._american(value[key])
                    if found:
                        return found
            return ""
        if value in (None, ""):
            return ""
        text = str(value).strip()
        if text.upper() == "EVEN":
            return "+100"
        try:
            number = int(float(text))
        except ValueError:
            return text if re.fullmatch(r"[+-]\d+", text) else ""
        return f"+{number}" if number > 0 else str(number)

    @classmethod
    def _parse_odds(cls, payload: dict[str, Any]) -> BettingOdds | None:
        header_comp = ((payload.get("header") or {}).get("competitions") or [{}])[0]
        home_name = ""
        for c in header_comp.get("competitors") or []:
            if c.get("homeAway") == "home":
                home_name = ((c.get("team") or {}).get("displayName") or "")
        wc_home = cls._is_wc(home_name) if home_name else True
        for line in (payload.get("odds") or []) + (payload.get("pickcenter") or []):
            if not isinstance(line, dict):
                continue
            home = cls._american(line.get("homeTeamOdds") or {})
            away = cls._american(line.get("awayTeamOdds") or {})
            draw = cls._american(line.get("drawOdds") or {})
            if not (home and away):
                continue
            ou = line.get("overUnder")
            return BettingOdds(
                provider=str(((line.get("provider") or {}).get("name")) or "").strip(),
                whitecaps=home if wc_home else away,
                draw=draw,
                opponent=away if wc_home else home,
                over_under="" if ou in (None, "") else str(ou),
            )
        return None

    @classmethod
    def _parse_absences(cls, payload: dict[str, Any]) -> dict[str, tuple]:
        absences: list[Absence] = []
        reported: list[str] = []
        for block in payload.get("injuries") or []:
            if not isinstance(block, dict):
                continue
            team = ((block.get("team") or {}).get("displayName") or "")
            if not team:
                continue
            reported.append(team)
            for item in block.get("injuries") or []:
                if not isinstance(item, dict):
                    continue
                name = ((item.get("athlete") or {}).get("displayName") or "")
                if not name:
                    continue
                status = item.get("status") or (item.get("type") or {}).get("description") or ""
                details = item.get("details") or {}
                detail = details.get("type") or details.get("detail") or "" if isinstance(details, dict) else ""
                absences.append(Absence(team=team, player=name, status=str(status), detail=str(detail)))
        return {"absences": tuple(absences), "absences_reported": tuple(reported)}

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
        home_goals = _optional_score(home.get("score"))
        away_goals = _optional_score(away.get("score"))
        if state == "in" and (home_goals is None or away_goals is None):
            return None

        detail = status_type.get("shortDetail") or status_type.get("detail") or ""
        m = re.search(r"(\d+)", detail)
        return {
            **espn_context(header, comp),
            "home_goals": home_goals,
            "away_goals": away_goals,
            "home_shootout": _optional_score(home.get("shootoutScore")),
            "away_shootout": _optional_score(away.get("shootoutScore")),
            "elapsed": int(m.group(1)) if m else None,
            "short_status": state.upper(),
            "long_status": _status_text(status_type),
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

        period = play.get("period") or {}
        period_number = period.get("number") if isinstance(period, dict) else period
        if str(period_number) == "5" or any(
            marker in f"{play_type} {text}" for marker in ("shootout", "shoot-out", "penalty shoot out")
        ):
            return None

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

