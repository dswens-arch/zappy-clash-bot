"""
voltball_playoffs.py
--------------------
Season 2 playoff format: a championship bracket plus a consolation
bracket, both sized to however many teams the league has.

  Teams   Playoff field         Consolation bracket       Weeks
  4-7     top 4 (1v4, 2v3)      none                      2
  8-13    top 6, seeds 1-2 bye  next up to 8, top seeds   3
                                get the byes
  14+     top 8, no byes        next 8 (anyone below 16th  3
                                sits out the playoffs)

Both brackets use one fixed 8-slot template -- 1v8, 4v5, 2v7, 3v6,
no reseeding -- and a seed the bracket doesn't have is a bye. A 4-team
league uses the 4-slot template (1v4, 2v3), which is exactly the old
season 1 format. Fewer than 4 teams: no playoffs.

Nothing here is stored anywhere. Seeds come from the final regular
season standings, which no longer change once the playoffs start
(playoff games don't count toward standings -- see voltball_cog), and
each round's pairings come from the previous rounds' winners. So the
whole bracket can be rebuilt at any time from standings + results, by
the bot here and by bracket.html on the site, without a database
change. bracket.html has a JavaScript copy of plan_for_count() and
build_bracket_rounds(); keep the two in step.
"""

from __future__ import annotations

TITLE = "title"
CONSOLATION = "consolation"

# Seed order down the bracket: positions 0-1 meet in round 1, 2-3 meet,
# and so on; winners of 0-1 and 2-3 meet in round 2.
SLOT_ORDER = {
    4: [1, 4, 2, 3],
    8: [1, 8, 4, 5, 2, 7, 3, 6],
}

ROUND_NAMES = {
    2: ["Semifinals", "Championship"],
    3: ["Quarterfinals", "Semifinals", "Championship"],
}


def plan_for_count(team_count: int) -> dict:
    """
    How big each bracket is for a league of team_count teams.
    Returns {"title_size", "consolation_size", "slots", "rounds"}.
    rounds == 0 means no playoffs.
    """
    if team_count < 4:
        return {"title_size": 0, "consolation_size": 0, "slots": 0, "rounds": 0}
    if team_count < 8:
        return {"title_size": 4, "consolation_size": 0, "slots": 4, "rounds": 2}
    title = 8 if team_count >= 14 else 6
    consolation = min(8, team_count - title)
    return {"title_size": title, "consolation_size": consolation, "slots": 8, "rounds": 3}


def seed_brackets(ranked_team_ids: list[str]) -> dict:
    """
    ranked_team_ids: every team, best first (get_standings order).
    Returns {"plan", "title": [ids by seed], "consolation": [ids by seed],
    "out": [ids that sit out]}.
    """
    plan = plan_for_count(len(ranked_team_ids))
    t, c = plan["title_size"], plan["consolation_size"]
    return {
        "plan": plan,
        TITLE: list(ranked_team_ids[:t]),
        CONSOLATION: list(ranked_team_ids[t:t + c]),
        "out": list(ranked_team_ids[t + c:]),
    }


def build_bracket_rounds(seeded_ids: list[str], slots: int, winner_of, round_done=None) -> list[list[dict]]:
    """
    Plays a bracket forward as far as results allow.

    seeded_ids: this bracket's teams, seed 1 first.
    winner_of(round_index, team_a_id, team_b_id) -> winning team id, or
    None if that game hasn't been decided yet.
    round_done(round_index) -> True once that round's week has fully
    resolved. A game that is done with no winner (both sides forfeited,
    which fill-ins should make impossible) leaves an empty seat, so the
    other side of the next game gets a bye instead of waiting forever.

    Returns one list per round. Each entry is
    {"a": id|None, "b": id|None, "seed_a": int|None, "seed_b": int|None,
     "kind": "game"|"bye"|"empty"|"pending", "winner": id|None}
    - game: both teams known (winner set once decided)
    - bye: one team known, the other seat is empty for good -- it advances
    - empty: both seats empty for good (e.g. 4v5 in a 6-team bracket's
      consolation with 3 teams)
    - pending: a seat is still waiting on an earlier game
    """
    if not seeded_ids or slots not in SLOT_ORDER:
        return []
    seed_of = {tid: i + 1 for i, tid in enumerate(seeded_ids)}
    # Each seat is (team_id or None, decided: bool). An empty seed is a
    # decided-empty seat; an undecided earlier game is an undecided seat.
    seats = []
    for s in SLOT_ORDER[slots]:
        tid = seeded_ids[s - 1] if s <= len(seeded_ids) else None
        seats.append((tid, True))

    rounds = []
    round_index = 0
    while len(seats) >= 2:
        entries, next_seats = [], []
        for i in range(0, len(seats), 2):
            (a, a_known), (b, b_known) = seats[i], seats[i + 1]
            entry = {"a": a, "b": b, "seed_a": seed_of.get(a), "seed_b": seed_of.get(b), "winner": None}
            if not (a_known and b_known):
                entry["kind"] = "pending"
                next_seats.append((None, False))
            elif a and b:
                entry["kind"] = "game"
                w = winner_of(round_index, a, b)
                if w not in (a, b):
                    w = None
                entry["winner"] = w
                done = w is not None or bool(round_done and round_done(round_index))
                next_seats.append((w, done))
            elif a or b:
                entry["kind"] = "bye"
                entry["winner"] = a or b
                next_seats.append((a or b, True))
            else:
                entry["kind"] = "empty"
                next_seats.append((None, True))
            entries.append(entry)
        rounds.append(entries)
        seats = next_seats
        round_index += 1
    return rounds


def round_games(rounds: list[list[dict]], round_index: int) -> list[tuple[str, str]]:
    """The real games (both teams known) in one round, as (a, b) pairs."""
    if round_index >= len(rounds):
        return []
    return [(e["a"], e["b"]) for e in rounds[round_index] if e["kind"] == "game"]


def bracket_champion(rounds: list[list[dict]]) -> str | None:
    """The bracket winner once its last round is decided."""
    if not rounds or not rounds[-1]:
        return None
    last = rounds[-1][0]
    return last["winner"] if last["kind"] in ("game", "bye") else None


def round_label(plan: dict, round_index: int) -> str:
    """Championship-bracket round name. A 6-team field opens with a Wild Card Round."""
    if plan.get("rounds") == 3:
        first = "Wild Card Round" if plan.get("title_size") == 6 else "Quarterfinals"
        names = [first, "Semifinals", "Championship"]
    else:
        names = ROUND_NAMES.get(plan.get("rounds"), [])
    if 0 <= round_index < len(names):
        return names[round_index]
    return f"Playoff Round {round_index + 1}"


def week_label(plan: dict, round_index: int, has_consolation_games: bool = False) -> str:
    """Title for a playoff week's posts, e.g. 'Playoff Quarterfinals + Consolation Bracket'."""
    name = round_label(plan, round_index)
    if name in ("Quarterfinals", "Semifinals"):
        name = f"Playoff {name}"
    if not has_consolation_games:
        return name
    last = round_index == plan.get("rounds", 0) - 1
    return f"{name} + Consolation Final" if last else f"{name} + Consolation Bracket"


def make_winner_lookup(results: dict, first_playoff_week: int):
    """
    results: {week_number: set of winning team ids that week} -- match
    winners plus forfeit winners. Returns a winner_of() for
    build_bracket_rounds. A team plays at most once a week, so "which of
    these two won that week" is enough to settle each game.
    """
    def winner_of(round_index, a, b):
        winners = results.get(first_playoff_week + round_index) or set()
        if a in winners:
            return a
        if b in winners:
            return b
        return None
    return winner_of


def build_all(ranked_team_ids: list[str], results: dict, first_playoff_week: int,
              last_done_week: int | None = None) -> dict:
    """
    Both brackets, played forward. last_done_week: the latest week that
    has fully resolved (see build_bracket_rounds' round_done). Returns
    {"plan", "title": rounds, "consolation": rounds, "seeds": {team_id: (bracket, seed)}, "out": [...]}
    """
    seeded = seed_brackets(ranked_team_ids)
    plan = seeded["plan"]
    winner_of = make_winner_lookup(results, first_playoff_week)

    def round_done(round_index):
        return last_done_week is not None and first_playoff_week + round_index <= last_done_week

    title = build_bracket_rounds(seeded[TITLE], plan["slots"], winner_of, round_done)
    consolation = build_bracket_rounds(seeded[CONSOLATION], plan["slots"], winner_of, round_done)
    seeds = {}
    for i, tid in enumerate(seeded[TITLE]):
        seeds[tid] = (TITLE, i + 1)
    for i, tid in enumerate(seeded[CONSOLATION]):
        seeds[tid] = (CONSOLATION, i + 1)
    return {"plan": plan, TITLE: title, CONSOLATION: consolation, "seeds": seeds, "out": seeded["out"]}


def match_label(bracket: str, plan: dict, round_index: int) -> str:
    """Title prefix for one game's kickoff/recap post."""
    last = round_index == plan.get("rounds", 0) - 1
    if bracket == CONSOLATION:
        if last:
            return "🎗️ CONSOLATION FINAL"
        return "🎗️ CONSOLATION SEMIFINAL" if round_index == plan.get("rounds", 0) - 2 else "🎗️ CONSOLATION FIRST ROUND"
    if last:
        return "🏆 CHAMPIONSHIP"
    name = round_label(plan, round_index)
    return "🏆 WILD CARD ROUND" if name == "Wild Card Round" else f"🏆 PLAYOFF {name.rstrip('s').upper()}"
