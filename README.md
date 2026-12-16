# Whitecaps Scores Bot

A Discord bot built for **Vancouver Whitecaps FC** fans. Get live match updates, upcoming schedules, MLS standings, and more — all delivered straight to your Discord server.

## Features

| Command | Description |
|---------|-------------|
| `/live` | Start posting live match updates in the current channel |
| `/stop` | Stop live updates |
| `/status` | Show the current or next Whitecaps match |
| `/upcoming` | Show the next 5 upcoming Whitecaps matches |
| `/standings` | Show the MLS league table |

All commands are **slash commands** (`/standings`). They also work by mentioning the bot (`@Whitecaps Bot standings`). `/live` and `/stop` are limited to members with Manage Server.

### Live match notifications

When live tracking is active, the bot automatically posts:

- **Goal alerts** — score change embeds with live minute and match status
- **Yellow & red card alerts** — player name, team, and minute
- **Substitution alerts** — player on/off with minute
- **Half-time embed** — score summary at the break
- **Full-time embed** — final score with win/loss/draw colour coding

### Match-day threads

The bot auto-creates a match-day thread in your configured forum channel **24 hours before kickoff**. All live updates are posted inside the thread to keep your server organized.

## Data sources

- **ESPN** (primary) — free public API, no key required
- **API-Football** (optional fallback) — used if ESPN is unavailable

## Setup

### 1. Install

```bash
pip install -e .
```

### 2. Configure

```bash
cp .env.example .env
```

Fill in your `.env`:

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DISCORD_TOKEN` | Yes | — | Discord bot token |
| `DISCORD_GUILD_ID` | Recommended | — | Server ID (enables instant slash command sync) |
| `FORUM_CHANNEL_ID` | Recommended | — | Forum channel for auto-created match-day threads |
| `CHANNEL_ID` | No | — | Fallback text channel for updates |
| `ESPN_TEAM_ID` | No | `9727` | ESPN team ID for Vancouver Whitecaps |
| `ESPN_TEAM_NAME` | No | `Vancouver Whitecaps` | ESPN team name for matching |
| `API_FOOTBALL_KEY` | No | — | API-Football key (fallback provider) |
| `WHITECAPS_TEAM_ID` | No | `1603` | API-Football team ID |
| `POLL_INTERVAL_SECONDS` | No | `30` | How often to poll for live updates (seconds) |

### 3. Run

```bash
python -m whitecaps_bot.bot
```

## Deployment

### Railway (recommended)

A `railway.toml` is included for one-click deployment. Set your environment variables as Railway service variables:

- `DISCORD_TOKEN`
- `DISCORD_GUILD_ID`
- `FORUM_CHANNEL_ID`
- `CHANNEL_ID`

The bot will auto-start live tracking on boot if `CHANNEL_ID` or `FORUM_CHANNEL_ID` is set.

### Running tests

```bash
pip install -e .
pytest
```

## Visual system

Match artwork is rendered procedurally with Pillow (`whitecaps_bot/posters.py`)
in one Southsiders system — deep navy, cream blackletter, BC Place line art,
tracked mono labels, two-tone club bars, compass roundel — with two
treatments defined in `whitecaps_bot/design.py`:

- **Standard**: Whitecaps sky accents.
- **MLS Cup Final**: gold-foil display type, double keyline frame, trophy
  mark, and a tissue-mosaic tile field (royal blue / white / black / gold).
  A Whitecaps win renders as "Champions".

MLS Cup detection is automatic (`design.is_mls_cup_final`), layered:
ESPN season slug/type (`mls-cup` / 13830 — verified live for the 2026
final, which carried no competition headline), then API-Football league
name/round, then an exact "MLS Cup" headline. Earlier playoff rounds
(conference semifinal/final) never trigger it. If a provider's metadata
ever fails, set `WHITECAPS_MATCH_THEME=mls-cup` (or `standard`) to force
a treatment. Post types covered: matchday banner, kickoff, goal, half
time, extra time, penalties, full time, and Starting XI. Use `/preview`
in Discord to see the full set for the current fixture.
