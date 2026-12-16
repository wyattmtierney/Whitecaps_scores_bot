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

Run `python -m scripts.preview_posters /tmp/southsiders` from the checkout to render 20 fictional PNGs offline. The script needs the bot dependencies only. Use `python -m pytest -q` for provider, renderer and Discord replay tests.

- `whitecaps_bot/posters.py` is the active renderer. Edit the cached stadium plate, title treatment and colour constants here. Standard matchday is 1280×720. Cup matchday uses a 1080×1350 portrait to keep the roof and supporters in frame. The reusable Cup background is an AI-generated stadium illustration in `whitecaps_bot/assets/cup-terrace.jpg`. Both XIs and score/status cards are 1080×1350. The old approved JPEGs and legacy banner module are references. The live bot uses the bundled BC Place linework, roundel and fonts in `whitecaps_bot/assets/`. Club colours come from `club_colours.py`.
- `competition.py` requires Vancouver and either an MLS Cup label, an explicit MLS Cup Final note, or MLS identity plus a final round. ESPN scoreboard and summary labels and API-Football league/round fields feed the same rule. Conference and earlier rounds, regular season and other named cups take precedence. Generic playoffs, dates and opponents alone never select the Cup treatment. Add provider aliases with fixtures in `tests/test_competition.py`.
- On a sparse poll, the bot retains earlier Cup evidence in memory only for the same tracked fixture, including provider switches. After a cold start without enough evidence, it uses standard artwork until a qualifying label arrives. Earlier attachments are not automatically repainted.
- Pass scores in provider home/away order. The renderer puts Vancouver first and reorders the shootout separately. A confirmed winning final score or decisive winning shootout enables the champions line. Preview results never use it. Extra time and penalties each have a single phase announcement per tracked match when identified by the feed. Goal corrections still edit the existing attachment. Discord text remains available if rendering fails.
