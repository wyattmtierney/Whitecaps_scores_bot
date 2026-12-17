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

## Match artwork

Run `python -m scripts.preview_posters /tmp/southsiders` to render examples offline. Scores and players are illustrative. Run `python -m pytest -q` for regression tests.

The original matchday and full-time plates, BC Place linework, fonts and Southsiders roundel remain in `whitecaps_bot/assets/`. The Cup variant in `posters.py` adds the [2026 MLS Cup artwork](https://images.mlssoccer.com/image/private/t_editorial_landscape_8_desktop_mobile_3x/f_auto/mls/y5mhcg7skzhmytqj0niw) lockup cropped to 610×184 at (1463,294). Replace `mls-cup.png` with a black-backed horizontal mark if the sponsor or identity changes. CUP_GOLD (#BFA05C) is the median of the bright gold pixels on the trophy handles in this image, not a published colour specification.

`competition.py` checks Vancouver participation plus MLS and a final round or an explicit MLS Cup label. ESPN season slug, altGameNote, round and notes and API-Football league/round are supported. Conference rounds, earlier rounds and unrelated named competitions override Cup evidence. Sparse polls retain previous evidence for the same tracked match. Cold starts with ambiguous metadata use the standard design. No dates or opponents control activation.

Kickoff, half-time and periodic score graphics and extra-time and shootout announcements are Cup-only additions. Original live scores use home-first ordering. The original result poster puts Vancouver first, with penalties listed separately. Only a confirmed Whitecaps win can trigger the champions line outside sample mode.
