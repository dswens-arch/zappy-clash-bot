"""
voltball_conditions.py
-----------------------
Weekly match-day conditions (season 2).

Every week of a season gets ONE condition that applies to every match
that week, playoffs included. It's announced when the week opens (the
@everyone matchup post), shown on the lineup page, and named in each
match's log, so coaches can pick a formation and Tempo that suits it
before their kickoff.

WHY IT'S DETERMINISTIC (no DB column)
  The condition is derived from (season_id, week_number) with SHA-256,
  so the bot and the website (voltball-site/conditions.js) compute the
  exact same answer with no schema change and nothing to store. Change
  the table, weights or pick logic here and you MUST mirror it in
  conditions.js -- the self-test at the bottom prints a few known
  answers to compare against.

BALANCE (simulated Dec 2026 against the real collection's stats, random
8-Zappy rosters, Balanced 5.5 unless noted -- see the PR description)
  Clear Skies        baseline: Off v Def 35%, Off v Bal 35%, Def v Bal 50%
  Rain-Soaked Field  Def v Bal 58%, Off v Def 25%
  Fast Turf          Off v Def 47%, Off v Bal 41%, Def v Bal 45%
  Floodlights        QB SPK 80 vs 50 on the same roster: 61% -> 68%
  Thunderstorm       Aggressive 9 v Standard 52% (47% normally); upsets 28% -> 30%
  Heat Wave          Aggressive 9 v Standard 38%, Controlled 2 v Standard 60%
  No condition moves any coach's win rate vs No Coach more than ~2.5 points.

  Effects are deliberately small: each one tips a weekly choice, none
  overrides roster strength.
"""

import hashlib
from typing import Optional

CLEAR = "clear"

# key -> definition. "effects" is what voltball_engine reads; every
# other field is display text. Engine fields (all optional):
#   position_mult      {"Striker"|"Mid"|"Guard": mult} on that position's
#                      scoring component (Guard covers both its own
#                      turnover bonus and the defense it applies)
#   defense_mult       multiplier on the defense reduction a team suffers
#   qb_scale           stretches the QB multiplier's distance from 1.0
#                      (and its clamp) by this factor
#   event_chance_mult  multiplier on every random play's chance
#                      (Lightning, Cold Streak, Trick Play, Momentum,
#                      Interception, Shutdown) -- NOT injuries
#   late_tempo         from_quarter onward, a team at Tempo >= aggressive_at
#                      scores x aggressive_mult, one at <= controlled_at
#                      scores x controlled_mult
CONDITIONS = {
    CLEAR: {
        "name": "Clear Skies",
        "emoji": "☀️",
        "summary": "Perfect conditions. Nothing changes this week.",
        "tip": "Play your usual game.",
        "weight": 30,
        "effects": {},
    },
    "rain": {
        "name": "Rain-Soaked Field",
        "emoji": "🌧️",
        "summary": "Guards +5%, Surge Backs -3%.",
        "tip": "Defense-heavy lineups get the edge.",
        "weight": 14,
        "effects": {"position_mult": {"Guard": 1.05, "Striker": 0.97}},
    },
    "fast_turf": {
        "name": "Fast Turf",
        "emoji": "💨",
        "summary": "Surge Backs +5%, defenses 8% weaker.",
        "tip": "A good week to try Offense.",
        "weight": 14,
        "effects": {"position_mult": {"Striker": 1.05}, "defense_mult": 0.92},
    },
    "floodlights": {
        "name": "Floodlights",
        "emoji": "🔦",
        "summary": "The QB's effect is 1.75x stronger.",
        "tip": "Put your best SPK Zappy at QB.",
        "weight": 14,
        "effects": {"qb_scale": 1.75},
    },
    "thunderstorm": {
        "name": "Thunderstorm",
        "emoji": "⛈️",
        "summary": "Big plays are 60% more likely, for both sides.",
        "tip": "Aggressive Tempo becomes a fair bet.",
        "weight": 14,
        "effects": {"event_chance_mult": 1.6},
    },
    "heat_wave": {
        "name": "Heat Wave",
        "emoji": "🥵",
        "summary": "From the 3rd quarter, Tempo 8+ teams score 5% less and Tempo 3 or lower 2% more.",
        "tip": "Controlled Tempo holds up in the heat.",
        "weight": 14,
        "effects": {"late_tempo": {"from_quarter": 3,
                                   "aggressive_at": 8.0, "aggressive_mult": 0.95,
                                   "controlled_at": 3.0, "controlled_mult": 1.02}},
    },
}

# Fixed order for the weighted pick -- NEVER sort or reorder without
# updating conditions.js the same way, or the site and bot disagree.
ORDER = [CLEAR, "rain", "fast_turf", "floodlights", "thunderstorm", "heat_wave"]


def _roll(season_id: str, week: int, salt: str = "") -> float:
    """Uniform [0, 1) from SHA-256 of 'season_id:week[:salt]' (first 8 hex digits)."""
    key = f"{season_id}:{week}" + (f":{salt}" if salt else "")
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) / 0x100000000


def _weighted(roll: float, keys: list[str]) -> str:
    total = sum(CONDITIONS[k]["weight"] for k in keys)
    target = roll * total
    acc = 0.0
    for k in keys:
        acc += CONDITIONS[k]["weight"]
        if target < acc:
            return k
    return keys[-1]


def _raw_pick(season_id: str, week: int, previous: Optional[str]) -> str:
    first = _weighted(_roll(season_id, week), ORDER)
    if first == CLEAR or first != previous:
        return first
    # Same non-clear condition as last week: re-pick from everything else.
    others = [k for k in ORDER if k != previous]
    return _weighted(_roll(season_id, week, "repeat"), others)


def condition_key_for_week(season_id: str, week: int) -> str:
    """The condition key for a season's week (1-based). Never the same non-clear condition two weeks running."""
    previous = None
    key = CLEAR
    for w in range(1, max(1, int(week)) + 1):
        key = _raw_pick(str(season_id), w, previous)
        previous = key
    return key


def condition_for_week(season_id: str, week: int) -> dict:
    """Full condition dict (with "key") for a season's week."""
    key = condition_key_for_week(season_id, week)
    return {"key": key, **CONDITIONS[key]}


def condition_line(cond: dict) -> str:
    """One-line Discord text, e.g. '🌧️ **Rain-Soaked Field**: Guards +5%, Surge Backs -3%. Defense-heavy lineups get the edge.'"""
    if cond["key"] == CLEAR:
        return f"{cond['emoji']} **{cond['name']}**: {cond['summary']}"
    return f"{cond['emoji']} **{cond['name']}**: {cond['summary']} {cond['tip']}"


if __name__ == "__main__":
    # Known answers -- conditions.js's self-test must print the same.
    for sid in ("test-season", "00000000-0000-0000-0000-000000000000"):
        print(sid, [condition_key_for_week(sid, w) for w in range(1, 15)])
    from collections import Counter
    c = Counter(condition_key_for_week(f"s{i}", w) for i in range(400) for w in range(1, 15))
    print({k: round(100 * v / sum(c.values()), 1) for k, v in c.items()})
