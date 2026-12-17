"""Run python -m scripts.preview_posters OUTPUT_DIR for fictional fixtures."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys

from whitecaps_bot import posters
from whitecaps_bot.bot import SAMPLE_MATCH, sample_lineups
from whitecaps_bot.tracker import MatchTracker


def render(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for mode, opponent, stage in (("standard", "Seattle Sounders FC", "Regular Season"),
                                  ("cup", "New England Revolution", "Final")):
        match = replace(SAMPLE_MATCH, competition_name="MLS", competition_round=stage, headline="",
                        starts_at=datetime(2026, 12, 19, 2, 0, tzinfo=timezone.utc),
                        away_name=opponent, away_color="")
        def save(name, data):
            (directory / f"{mode}-{name}.png").write_bytes(data)

        save("matchday", posters.matchday(match))
        save("lineup", posters.starting_xi(sample_lineups(match)[0], match=match))
        for name, title, minute, score, status in [
            ("kickoff", "Kickoff", 0, (0, 0), "IN"),
            ("goal", "Goal", 34, (1, 0), "IN"),
            ("half", "Half Time", 45, (1, 0), "HT"),
            ("extra", "Score Update", 101, (2, 2), "ET"),
            ("shootout", "Score Update", 120, (2, 2), "P"),
        ]:
            live = replace(match, short_status=status, elapsed=minute,
                           home_goals=score[0], away_goals=score[1])
            if status == "P":
                live = replace(live, home_shootout=3, away_shootout=3)
            save(name, posters.score_card(live, title, "Brian White" if name == "goal" else "",
                                           score, minute, "Assist: Ryan Gauld" if name == "goal" else ""))
        for name, goals, pens in [("win", (2, 1), (None, None)), ("loss", (0, 1), (None, None)),
                                  ("pens", (2, 2), (5, 4))]:
            final = replace(match, short_status="POST", home_goals=goals[0], away_goals=goals[1],
                            home_shootout=pens[0], away_shootout=pens[1])
            save(name, posters.full_time(final, MatchTracker.final_details(final)[0]))


if __name__ == "__main__":
    render(Path(sys.argv[1]))
