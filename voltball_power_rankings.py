"""
voltball_power_rankings.py
--------------------------
Weekly VoltBall power rankings for the Agent Wire (posted Wednesdays at
noon, see ZappyNewsCog.power_rankings_weekly). Pure functions over
plain rows, so they can be tested without Discord or Supabase.

Order: win percentage, then average point margin, then wins in the
last 3 games, then team id so a full tie always lands the same way.
Everything is rebuilt from match rows (recap posted) plus forfeit
schedule rows, which means last week's order can be rebuilt the same
way and compared for the movement arrows. Forfeits count as a win or a
loss but add nothing to point margin (their 200-0 score is a stand-in,
not a real game).
"""

from __future__ import annotations


def team_lines(matches: list[dict], forfeits: list[dict], through_week: int) -> dict[str, dict]:
    """
    Per-team record through `through_week` (regular season only).
    matches: voltball_matches rows (recap posted). forfeits: voltball_schedule
    rows with is_forfeit true. Returns {team_id: {wins, losses, margin_total,
    games_scored, results: [(week, won, margin, opp_id, score, opp_score)]}}.
    """
    out: dict[str, dict] = {}

    def rec(tid):
        return out.setdefault(tid, {"wins": 0, "losses": 0, "margin_total": 0.0, "games_scored": 0, "results": []})

    for m in matches:
        if m.get("is_playoff") or m.get("week_number") is None or m["week_number"] > through_week:
            continue
        a, b = m["team_a_id"], m["team_b_id"]
        sa, sb = float(m.get("team_a_score") or 0), float(m.get("team_b_score") or 0)
        w = m.get("winner_team_id")
        for tid, opp, s, os_ in ((a, b, sa, sb), (b, a, sb, sa)):
            r = rec(tid)
            won = w == tid
            r["wins" if won else "losses"] += 1
            r["margin_total"] += s - os_
            r["games_scored"] += 1
            r["results"].append((m["week_number"], won, s - os_, opp, s, os_))

    for f in forfeits:
        if f.get("is_playoff") or f.get("week_number") is None or f["week_number"] > through_week:
            continue
        win = f.get("forfeit_winner_team_id")
        for tid in (f.get("team_a_id"), f.get("team_b_id")):
            if not tid:
                continue
            r = rec(tid)
            won = tid == win
            r["wins" if won else "losses"] += 1
            opp = f["team_b_id"] if tid == f["team_a_id"] else f["team_a_id"]
            r["results"].append((f["week_number"], won, None, opp, None, None))

    for r in out.values():
        r["results"].sort(key=lambda x: x[0])
    return out


def _key(tid: str, r: dict):
    games = r["wins"] + r["losses"]
    pct = r["wins"] / games if games else 0.0
    avg_margin = r["margin_total"] / r["games_scored"] if r["games_scored"] else 0.0
    last3 = sum(1 for x in r["results"][-3:] if x[1])
    return (-pct, -avg_margin, -last3, str(tid))


def rank(lines: dict[str, dict]) -> list[str]:
    return [tid for tid, _ in sorted(lines.items(), key=lambda kv: _key(*kv))]


def _streak(results) -> int:
    """+N for N straight wins at the end, -N for losses."""
    n, sign = 0, None
    for x in reversed(results):
        if sign is None:
            sign = x[1]
        if x[1] != sign:
            break
        n += 1
    return n if sign else -n


def blurb(r: dict, name_of, week: int) -> str:
    """One plain sentence from the team's real results."""
    last = r["results"][-1] if r["results"] else None
    streak = _streak(r["results"])
    if not last:
        return "Hasn't played yet."
    _, won, margin, opp, s, os_ = last
    if margin is None:
        game = f"Won by forfeit over {name_of(opp)}." if won else f"Forfeited to {name_of(opp)}."
    elif won:
        game = f"Beat {name_of(opp)} {s:.0f}–{os_:.0f}." if margin >= 15 else f"Edged {name_of(opp)} by {margin:.0f}."
    else:
        game = f"Lost to {name_of(opp)} by {abs(margin):.0f}."
    if streak >= 3:
        return f"{streak} straight wins. {game}"
    if streak <= -3:
        return f"{abs(streak)} losses in a row. {game}"
    return game


def build_rankings(matches: list[dict], forfeits: list[dict], through_week: int) -> dict:
    """
    Returns {"order": [team_id...], "prev": {team_id: rank}, "lines": {...}}
    for the regular season through `through_week`. prev is the order a
    week earlier (empty for week 1), for the movement arrows.
    """
    lines = team_lines(matches, forfeits, through_week)
    order = rank(lines)
    prev = {}
    if through_week > 1:
        prev_lines = team_lines(matches, forfeits, through_week - 1)
        prev = {tid: i + 1 for i, tid in enumerate(rank(prev_lines))}
    return {"order": order, "prev": prev, "lines": lines}


def movement(tid: str, now_rank: int, prev: dict) -> str:
    if tid not in prev:
        return "NEW" if prev else "—"
    d = prev[tid] - now_rank
    return f"▲{d}" if d > 0 else (f"▼{-d}" if d < 0 else "—")


def record(r: dict) -> str:
    return f"{r['wins']}–{r['losses']}"


def game_of_the_week(pairings: list[dict], order: list[str]) -> dict | None:
    """The coming week's pairing with the best combined rank (both teams ranked)."""
    pos = {tid: i + 1 for i, tid in enumerate(order)}
    best = None
    for p in pairings:
        a, b = p.get("team_a_id"), p.get("team_b_id")
        if a not in pos or b not in pos or p.get("is_forfeit"):
            continue
        score = pos[a] + pos[b]
        if best is None or score < best[0]:
            best = (score, p)
    return best[1] if best else None


if __name__ == "__main__":
    # Quick self-check with a tiny league.
    M = [
        {"week_number": 1, "team_a_id": "A", "team_b_id": "B", "team_a_score": 250, "team_b_score": 200, "winner_team_id": "A"},
        {"week_number": 1, "team_a_id": "C", "team_b_id": "D", "team_a_score": 230, "team_b_score": 229, "winner_team_id": "C"},
        {"week_number": 2, "team_a_id": "A", "team_b_id": "C", "team_a_score": 210, "team_b_score": 260, "winner_team_id": "C"},
        {"week_number": 2, "team_a_id": "B", "team_b_id": "D", "team_a_score": 240, "team_b_score": 220, "winner_team_id": "B"},
    ]
    r = build_rankings(M, [], 2)
    assert r["order"] == ["C", "A", "B", "D"], r["order"]
    assert r["prev"] == {"A": 1, "C": 2, "D": 3, "B": 4}, r["prev"]
    assert movement("C", 1, r["prev"]) == "▲1"
    assert movement("A", 2, r["prev"]) == "▼1"
    assert record(r["lines"]["C"]) == "2–0"
    gotw = game_of_the_week([{"team_a_id": "B", "team_b_id": "D"}, {"team_a_id": "C", "team_b_id": "A"}], r["order"])
    assert gotw["team_a_id"] == "C"
    print("power rankings ok")
