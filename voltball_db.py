"""
voltball_db.py
---------------
Supabase read/write helpers for Voltball teams, seasons, and standings.
Lineup-specific writes live in voltball_lineup_service.py since they're
tangled up with roster validation; this module covers the surrounding
team/season/standings queries the cog needs.

Uses the same `from database import get_supabase` pattern confirmed in
algo_quota_guard.py — no guessing at client setup here.
"""

import math
from datetime import datetime, timezone
from database import get_supabase


def get_team_by_id(team_id: str) -> dict | None:
    """Returns a team row by id — used by the weekly resolution job to look up both sides of a pairing."""
    db = get_supabase()
    result = db.table("voltball_teams").select("*").eq("id", team_id).execute()
    rows = result.data or []
    return rows[0] if rows else None


def create_season(guild_id: str, name: str, week_count: int, is_test: bool = False) -> dict:
    """Creates a new season in 'upcoming' status — teams can register once this exists."""
    db = get_supabase()
    row = {
        "guild_id": guild_id,
        "name": name,
        "week_count": week_count,
        "status": "upcoming",
        "current_week": 0,
        "is_test": is_test,
    }
    result = db.table("voltball_seasons").insert(row).execute()
    return result.data[0]


def list_seasons(guild_id: str) -> list[dict]:
    """All seasons for a guild, newest first — used by /voltball_season_wipe to pick a target."""
    db = get_supabase()
    result = db.table("voltball_seasons").select("*").eq("guild_id", guild_id).order("created_at", desc=True).execute()
    return result.data or []


def wipe_season(season_id: str):
    """
    Deletes EVERYTHING tied to a season — teams, lineups, matches,
    standings, schedule, injuries, season-allocated stats, and the
    season row itself. No permanent record survives. Used for test
    seasons, or scrapping a season that needs a clean restart.
    Irreversible — the caller (Discord command) should confirm with the
    admin before calling this.

    voltball_injuries must be deleted before voltball_teams -- it has a
    team_id foreign key, and Postgres will reject the teams delete with
    a 23503 violation otherwise. (This table was added after this
    function was first written, for the injury feature, and got missed
    in this list at the time -- caught via a real wipe failing in
    production, not by inspection.) voltball_season_zappy_stats has no
    such FK (just a season_id column), so it doesn't need to be deleted
    in any particular order -- added proactively here when the table was
    introduced, rather than waiting to hit the same class of bug twice.
    """
    db = get_supabase()
    for table in ["voltball_matches", "voltball_standings", "voltball_lineups", "voltball_schedule", "voltball_injuries", "voltball_season_zappy_stats", "voltball_teams"]:
        db.table(table).delete().eq("season_id", season_id).execute()
    db.table("voltball_seasons").delete().eq("id", season_id).execute()


def get_teams_for_season(season_id: str) -> list[dict]:
    """Returns every registered team for a season — used to generate the schedule at season start."""
    db = get_supabase()
    result = db.table("voltball_teams").select("*").eq("season_id", season_id).execute()
    return result.data or []


def get_lineup(team_id: str, week_number: int) -> dict | None:
    """Returns a team's submitted lineup row for a given week, or None if they never set one."""
    db = get_supabase()
    result = (
        db.table("voltball_lineups")
        .select("*")
        .eq("team_id", team_id)
        .eq("week_number", week_number)
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def get_week_lineups(season_id: str, week_number: int) -> list[dict]:
    """
    Returns every team's lineup (or lack of one) for a given week, joined
    with team names/hero types — powers the public /voltball_lineups
    scouting report. Teams that haven't submitted yet still appear, with
    lineup=None, so the report shows the full field either way.
    """
    teams = get_teams_for_season(season_id)
    db = get_supabase()
    lineup_rows = (
        db.table("voltball_lineups")
        .select("*")
        .eq("season_id", season_id)
        .eq("week_number", week_number)
        .execute()
        .data
    ) or []
    lineup_by_team = {r["team_id"]: r for r in lineup_rows}

    return [
        {
            "team_id": t["id"],
            "team_name": t["team_name"],
            "hero_type": t["hero_type"],
            "is_cpu": t.get("is_cpu", False),
            "lineup": lineup_by_team.get(t["id"]),
        }
        for t in teams
    ]


def get_guild_config(guild_id: str) -> dict:
    """
    Returns this guild's Voltball config, with defaults filled in if no
    row exists yet (announcement_channel_id=None means "not configured,
    don't post anywhere"; resolution_weekday defaults to 6/Sunday).
    """
    db = get_supabase()
    result = db.table("voltball_config").select("*").eq("guild_id", guild_id).execute()
    rows = result.data or []
    if rows:
        return rows[0]
    return {"guild_id": guild_id, "announcement_channel_id": None, "resolution_weekday": 6}


def set_guild_config(guild_id: str, announcement_channel_id: str | None = None, resolution_weekday: int | None = None):
    """Upserts guild config — only overwrites the fields actually passed."""
    db = get_supabase()
    current = get_guild_config(guild_id)
    row = {
        "guild_id": guild_id,
        "announcement_channel_id": announcement_channel_id if announcement_channel_id is not None else current.get("announcement_channel_id"),
        "resolution_weekday": resolution_weekday if resolution_weekday is not None else current.get("resolution_weekday", 6),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    db.table("voltball_config").upsert(row).execute()
    return row


def get_active_season(guild_id: str) -> dict | None:
    """
    Returns the active season row for this guild, or None if none is active.
    NOTE: deliberately NOT using .single() here — PostgREST's .single()
    raises PGRST116 ("Cannot coerce the result to a single JSON object")
    when zero rows match, rather than returning None. That's the correct,
    documented behavior for real Supabase/PostgREST — the mock client used
    during development incorrectly returned None for an empty result,
    which is why this bug wasn't caught until testing against the real DB.
    Using the same plain-list pattern as get_team_by_owner instead, which
    handles zero rows gracefully.
    """
    db = get_supabase()
    result = (
        db.table("voltball_seasons")
        .select("*")
        .eq("guild_id", guild_id)
        .eq("status", "active")
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def get_active_or_playoff_season(guild_id: str) -> dict | None:
    """
    Returns the season for this guild if it's in 'active' OR 'playoffs'
    status -- both are genuinely "the season is live" states. Commands
    like /voltball_standings and /voltball_lineups used to check
    get_active_season() alone, which meant they'd incorrectly report
    "no active season" during the exact weeks (playoffs) people would
    most want to check them. Only one season should ever be in either
    status at a time per guild (season_create blocks opening a second
    while one is open), so no status-priority ordering is needed here.
    """
    db = get_supabase()
    result = (
        db.table("voltball_seasons")
        .select("*")
        .eq("guild_id", guild_id)
        .in_("status", ["active", "playoffs"])
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def get_upcoming_season(guild_id: str) -> dict | None:
    """Returns the upcoming (not-yet-started) season for this guild, if any — used by /voltball_season_start."""
    db = get_supabase()
    result = (
        db.table("voltball_seasons")
        .select("*")
        .eq("guild_id", guild_id)
        .eq("status", "upcoming")
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def get_open_season(guild_id: str) -> dict | None:
    """
    Returns any non-complete season for this guild — upcoming, active, OR
    playoffs. Used by /voltball_add_cpu_team, which (unlike team
    registration) should work any time a season exists and hasn't
    finished, not only during the pre-start registration window. Only
    one non-complete season should ever exist per guild at a time
    (voltball_season_create already blocks creating a second one while
    one is upcoming/active), so this doesn't need status-priority
    ordering — there should only ever be zero or one match.
    """
    db = get_supabase()
    result = (
        db.table("voltball_seasons")
        .select("*")
        .eq("guild_id", guild_id)
        .in_("status", ["upcoming", "active", "playoffs"])
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def get_team_by_owner(guild_id: str, owner_discord_id: str, season_id: str) -> dict | None:
    """Returns this coach's team for the given season, or None if not registered."""
    db = get_supabase()
    result = (
        db.table("voltball_teams")
        .select("*")
        .eq("guild_id", guild_id)
        .eq("owner_discord_id", owner_discord_id)
        .eq("season_id", season_id)
        .execute()
    )
    rows = result.data or []
    return rows[0] if rows else None


def create_cpu_team(guild_id: str, season_id: str, team_name: str, hero_type: str = None) -> dict:
    """
    Creates a CPU opponent — no wallet, no real coach. Exists purely so
    someone can test the full match/season loop solo without needing a
    second real wallet+Hero. owner_discord_id is set to a fixed sentinel
    ('CPU:<team_name>') rather than left null, since voltball_teams.
    owner_discord_id is NOT NULL and the uniqueness constraint is scoped
    per (guild, owner, season) — folding team_name into the sentinel
    keeps multiple CPU teams from colliding on that constraint.

    hero_type defaults to a RANDOM Hero (not always the same one) if not
    specified — spreads test coverage across different coach signatures
    rather than only ever exercising Wolf's.
    """
    import random
    from voltball_engine import HERO_SIGNATURES

    db = get_supabase()
    row = {
        "guild_id": guild_id,
        "owner_discord_id": f"CPU:{team_name}",
        "wallet_address": None,
        "team_name": team_name,
        "hero_asset_id": None,
        "hero_type": hero_type or random.choice(list(HERO_SIGNATURES.keys())),
        "is_collab_hero": False,
        "is_cpu": True,
        "season_id": season_id,
    }
    result = db.table("voltball_teams").insert(row).execute()
    return result.data[0]


def create_team(guild_id: str, owner_discord_id: str, wallet_address: str, team_name: str,
                 hero_asset_id: int | None, hero_type: str | None, is_collab_hero: bool, season_id: str) -> dict:
    """
    Inserts a new team. Relies on the DB-level UNIQUE constraints (one team
    per coach per season, one team per Hero NFT per season) to reject
    duplicates — catch the resulting exception in the caller rather than
    pre-checking here, since that's a race-free way to enforce it.

    hero_asset_id/hero_type may both be None — a Hero is optional, not
    required, to register a team (see voltball_cog.py's registration
    flow). Postgres UNIQUE constraints treat NULL as distinct from any
    other value, so multiple "No Coach" teams (all NULL hero_asset_id)
    coexist fine without tripping the per-Hero uniqueness rule.
    """
    db = get_supabase()
    row = {
        "guild_id": guild_id,
        "owner_discord_id": owner_discord_id,
        "wallet_address": wallet_address,
        "team_name": team_name,
        "hero_asset_id": hero_asset_id,
        "hero_type": hero_type,
        "is_collab_hero": is_collab_hero,
        "season_id": season_id,
    }
    result = db.table("voltball_teams").insert(row).execute()
    return result.data[0]


def get_standings(season_id: str) -> list[dict]:
    """
    Returns standings rows joined with team_name, ordered by wins, then
    point differential (points_for - points_against, rounded to one
    decimal), then points_for as a last tiebreak -- the same ranking
    standings.html uses. This used to sort by wins then raw points_for,
    which is why the Discord standings disagreed with the site.

    Sorted in Python, not in the query: the database can't order by a
    computed column through this client. This also feeds playoff seeding
    (the top 4 of this list), so seeding follows the ranking players see
    on the site.
    """
    db = get_supabase()
    result = (
        db.table("voltball_standings")
        .select("*, voltball_teams(team_name)")
        .eq("season_id", season_id)
        .execute()
    )
    rows = result.data or []
    # Flatten the joined team_name up a level for easier use in the embed.
    for r in rows:
        r["team_name"] = (r.get("voltball_teams") or {}).get("team_name", "Unknown Team")

    def _diff(r):
        # Mirrors standings.html's Math.round(x * 10) / 10. JS rounds .5
        # upward; Python's round() rounds half to even, so floor(x + 0.5)
        # is used instead to keep the two byte-for-byte identical on ties.
        raw = (r.get("points_for") or 0) - (r.get("points_against") or 0)
        return math.floor(raw * 10 + 0.5) / 10

    # team_id first, ascending, as the last tiebreak: the sort below is
    # stable, so a full tie (same wins, diff and PF) always lands in the
    # same order. Playoff seeds are rebuilt from this list every week,
    # so it has to come out identical every time. standings.html and
    # bracket.html break ties the same way.
    rows.sort(key=lambda r: str(r.get("team_id") or ""))
    rows.sort(
        key=lambda r: (r.get("wins") or 0, _diff(r), r.get("points_for") or 0),
        reverse=True,
    )
    return rows


def get_playoff_state(season: dict, last_done_week: int | None = None) -> dict:
    """
    Both playoff brackets for a season, rebuilt from the final regular
    season standings and the playoff results so far (see
    voltball_playoffs). last_done_week defaults to the week before
    current_week -- the latest week that has fully resolved.
    """
    from voltball_playoffs import build_all, plan_for_count

    ranked = [r["team_id"] for r in get_standings(season["id"])]
    first = season["week_count"] + 1
    if last_done_week is None:
        last_done_week = (season.get("current_week") or first) - 1
    plan = plan_for_count(len(ranked))
    results = {}
    for w in range(first, first + plan["rounds"]):
        if w > last_done_week + 1:
            break
        results[w] = set(get_playoff_round_winners(season["id"], w))
    return build_all(ranked, results, first, last_done_week=last_done_week)


def get_playoff_round_winners(season_id: str, week_number: int) -> list[str]:
    """
    Returns the winner_team_id of every playoff match resolved in a given
    week — used to seed the next round (e.g., collect both semifinal
    winners to build the championship pairing). Order isn't meaningful
    here: a 2-team final doesn't care which winner lands in team_a vs
    team_b, so no attempt is made to preserve semifinal seed order.

    Also counts forfeit winners. A forfeit writes no voltball_matches
    row, only voltball_schedule.forfeit_winner_team_id -- so before this,
    a forfeited semifinal left only 1 winner and the final never got
    built. Fill-ins mean forfeits shouldn't happen any more; this is
    the safety net in case one does.
    """
    db = get_supabase()
    rows = (
        db.table("voltball_matches")
        .select("winner_team_id")
        .eq("season_id", season_id)
        .eq("week_number", week_number)
        .eq("is_playoff", True)
        .execute()
        .data
    ) or []
    winners = [r["winner_team_id"] for r in rows if r.get("winner_team_id")]

    try:
        forfeit_rows = (
            db.table("voltball_schedule")
            .select("forfeit_winner_team_id")
            .eq("season_id", season_id)
            .eq("week_number", week_number)
            .eq("is_playoff", True)
            .eq("is_forfeit", True)
            .execute()
            .data
        ) or []
    except Exception as e:
        # is_forfeit / forfeit_winner_team_id columns missing (see
        # voltball_forfeit_migration.sql) -- fall back to matches only.
        print(f"[voltball] get_playoff_round_winners: couldn't read forfeit winners (non-fatal): {e}")
        forfeit_rows = []
    for r in forfeit_rows:
        wid = r.get("forfeit_winner_team_id")
        if wid and wid not in winners:
            winners.append(wid)
    return winners


def update_standings_after_match(season_id: str, winner_team_id: str, loser_team_id: str,
                                  winner_score: float, loser_score: float):
    """
    Increments both teams' standings rows after a match resolves. Upserts
    so a team's first-ever match creates its standings row automatically.
    """
    db = get_supabase()

    for team_id, is_winner, points_for, points_against in [
        (winner_team_id, True, winner_score, loser_score),
        (loser_team_id, False, loser_score, winner_score),
    ]:
        existing = (
            db.table("voltball_standings")
            .select("*")
            .eq("team_id", team_id)
            .eq("season_id", season_id)
            .execute()
        )
        current = existing.data[0] if existing.data else {
            "wins": 0, "losses": 0, "points_for": 0, "points_against": 0, "streak": 0,
        }

        new_streak = (current["streak"] + 1 if current["streak"] >= 0 else 1) if is_winner \
            else (current["streak"] - 1 if current["streak"] <= 0 else -1)

        db.table("voltball_standings").upsert({
            "team_id": team_id,
            "season_id": season_id,
            "wins": current["wins"] + (1 if is_winner else 0),
            "losses": current["losses"] + (0 if is_winner else 1),
            "points_for": current["points_for"] + points_for,
            "points_against": current["points_against"] + points_against,
            "streak": new_streak,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).execute()


def record_injuries(team_id: str, season_id: str, injured: list[dict], injured_week: int):
    """
    Writes one row per injured Zappy from a resolved match. injured is
    the "injured_a"/"injured_b" list resolve_match() returns:
    [{"asset_id": ..., "name": ...}, ...]. out_week is always
    injured_week + 1 -- flat 1-week duration, see voltball_schema.sql's
    voltball_injuries comment for why. A no-op if injured is empty (the
    common case -- most matches injure nobody).
    """
    if not injured:
        return
    db = get_supabase()
    rows = [
        {
            "team_id": team_id,
            "season_id": season_id,
            "asset_id": entry["asset_id"],
            "injured_week": injured_week,
            "out_week": injured_week + 1,
        }
        for entry in injured
    ]
    db.table("voltball_injuries").insert(rows).execute()


def get_injured_asset_ids(team_id: str, week_number: int) -> set[int]:
    """
    Returns the set of asset_ids unavailable for this team THIS week
    (out_week == week_number) -- used both to block them in
    validate_lineup() and to gray them out in the site's picker.
    """
    db = get_supabase()
    rows = (
        db.table("voltball_injuries")
        .select("asset_id")
        .eq("team_id", team_id)
        .eq("out_week", week_number)
        .execute()
        .data
    ) or []
    return {r["asset_id"] for r in rows}


def save_season_zappy_stats(season_id: str, allocations: dict[int, dict]):
    """
    Batch-inserts the full season allocation (see
    voltball_season_stats.py's allocate_season_stats()) -- one row per
    Zappy in the real collection, ~1,678 rows in a single insert.
    Called once, at /voltball_season_start. Every asset_id in the
    collection gets a row regardless of whether it's currently held or
    roster-eligible -- who holds what can change mid-season (trades,
    sales), and stats shouldn't need recomputing when that happens.
    """
    db = get_supabase()
    rows = [
        {
            "season_id": season_id,
            "asset_id": asset_id,
            "rarity_tier": alloc["rarity_tier"],
            "band": alloc["band"],
            "peer_asset_id": alloc["peer_asset_id"],
            "VLT": alloc["VLT"],
            "INS": alloc["INS"],
            "SPK": alloc["SPK"],
        }
        for asset_id, alloc in allocations.items()
    ]
    # Supabase/PostgREST batch inserts have a practical size limit -- chunk
    # to be safe rather than risk one oversized request for ~1,678 rows.
    CHUNK = 500
    for i in range(0, len(rows), CHUNK):
        db.table("voltball_season_zappy_stats").insert(rows[i:i + CHUNK]).execute()


def get_season_zappy_stats(season_id: str, asset_ids: list[int] | None = None) -> dict[int, dict]:
    """
    Returns {asset_id: {"VLT":.., "INS":.., "SPK":.., "band":..}} for this
    season. Pass asset_ids to scope the query to a specific wallet's
    holdings (cheaper than pulling the whole ~1,678-row table); omit it
    to get everything.
    """
    db = get_supabase()
    query = db.table("voltball_season_zappy_stats").select("asset_id, VLT, INS, SPK, band").eq("season_id", season_id)
    if asset_ids is not None:
        query = query.in_("asset_id", asset_ids)
    rows = query.execute().data or []
    return {r["asset_id"]: {"VLT": r["VLT"], "INS": r["INS"], "SPK": r["SPK"], "band": r["band"]} for r in rows}
