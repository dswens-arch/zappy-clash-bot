"""
voltball_drills.py
-------------------
Practice day drills (season 2). Pure data, no Discord or Supabase, so
the engine, the practice cog and the chat bot all read one table.

Each week a coach can pick ONE drill between the Wednesday practice post
and the moment the week opens (Saturday 9 AM). It counts for that
week's game only. No pick = no boost and no penalty.

The website mirrors the display fields in voltball-site/practice.js.
Change a name, summary or size here and change it there too.

BALANCE (simulated Dec 2026 on random 8-Zappy rosters from the real
collection, no coach, Tempo 5.5, 3,000-4,000 games per figure, about
+/-1.5 points of noise)
  Identical rosters, only the drill differs (the biggest the edge gets):
    Run Game          Offense 61%, Balanced 57%, Defense 53%
    Playbook          Offense 55%, Balanced 56%, Defense 59%
    Tackling          Offense 55%, Balanced 55%, Defense 65%
    Two-Minute Drill  about 54-58% in every formation
  Random rosters, Balanced v Balanced: 49.6% with no drill ->
    Run Game 51.0, Playbook 53.0, Tackling 53.2, Two-Minute Drill 52.0
  Stacked with matching weather: Rain, Defense v Balanced 57% -> 63%
    with Tackling; Fast Turf, Offense v Balanced 41% -> 46% with Run Game.
  For scale: a Hero coach vs no coach is 63-67%, no lineup loses ~90%.
  If Defense + Tackling becomes everyone's default, trim Tackling to 1.03.

ENGINE FIELDS (voltball_engine reads "effects"; everything else is display)
  position_mult  {"Striker"|"Mid"|"Guard": mult} on this team's own
                 component. Guard covers BOTH its turnover bonus and the
                 defense it applies to the other team's offense.
  final_quarter  multiplier on this team's 4th-quarter voltage
  injury_mult    multiplier on this team's injury chance after the game
"""

from typing import Optional

DRILLS = {
    "run_game": {
        "name": "Run Game",
        "emoji": "🏃",
        "summary": "Surge Backs score 2% more.",
        "best_with": "Best with Offense",
        "effects": {"position_mult": {"Striker": 1.02}},
    },
    "playbook": {
        "name": "Playbook",
        "emoji": "📋",
        "summary": "Conductors score 3.5% more.",
        "best_with": "Best with Defense or Balanced",
        "effects": {"position_mult": {"Mid": 1.035}},
    },
    "tackling": {
        "name": "Tackling",
        "emoji": "🛡️",
        "summary": "Guards 3.5% stronger, on defense and turnovers.",
        "best_with": "Best with Defense",
        "effects": {"position_mult": {"Guard": 1.035}},
    },
    "two_minute": {
        "name": "Two-Minute Drill",
        "emoji": "⏱️",
        "summary": "4th quarter scores 3% more.",
        "best_with": "Works with any formation",
        "effects": {"final_quarter": 1.03},
    },
    "conditioning": {
        "name": "Conditioning",
        "emoji": "💪",
        "summary": "Injury chance halved for this game. No scoring boost.",
        "best_with": "Best when your bench is thin",
        "effects": {"injury_mult": 0.5},
    },
}

# Display order everywhere (menus, posts, the site).
ORDER = ["run_game", "playbook", "tackling", "two_minute", "conditioning"]


def get_drill(key: Optional[str]) -> Optional[dict]:
    """The drill dict (with "key") or None for no drill / an unknown key."""
    if not key or key not in DRILLS:
        return None
    return {"key": key, **DRILLS[key]}


def effects(key: Optional[str]) -> dict:
    d = DRILLS.get(key) if key else None
    return (d or {}).get("effects") or {}


def drill_label(key: Optional[str]) -> str:
    """'🛡️ Tackling', or 'No drill'."""
    d = get_drill(key)
    return f"{d['emoji']} {d['name']}" if d else "No drill"
