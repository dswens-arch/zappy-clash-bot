"""
voltball_lineup_service.py
---------------------------
Validates and submits a coach's weekly Voltball lineup, backed by REAL
algorand_lookup.py wallet data and REAL Supabase writes (get_supabase()
from database.py, same pattern as algo_quota_guard.py).

Key shape from algorand_lookup.py:
  - verify_wallet_owns_zappy(wallet) -> {"owns", "zappies": [...], "heroes": [...],
    "collabs": [...], "error"} — ownership only, NO stats attached.
  - fetch_zappy_traits(asset_id) -> {"asset_id","name","stats":{"VLT","INS","SPK"},...}
    — per-asset stats, one indexer-free local lookup call each.

So building a scored roster is two steps: verify ownership (1 indexer call,
cached 12h), then fetch stats per held Zappy (all local table lookups, no
network — cheap to gather concurrently even for a full roster).

Heroes and the ShittyKitties collab are 1/1-style coach assets, NOT roster
material — roster Zappies come only from wallet_data["zappies"] (the main
collection). Hero/collab ownership is used only for coach selection.
"""

import asyncio
from dataclasses import dataclass
from typing import Optional

from algorand_lookup import verify_wallet_owns_zappy, fetch_zappy_traits
from database import get_supabase
from voltball_db import get_injured_asset_ids
from voltball_engine import (
    FORMATIONS, POSITIONS, ROSTER_SIZE, NO_LINEUP_DEFAULT_FORMATION, TEMPO_MIN, TEMPO_MAX, TEMPO_STEP, TEMPO_DEFAULT, clamp_tempo,
    ZappyPlayer, build_team, Team,
)


class LineupValidationError(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)

    def __str__(self):
        return self.message


async def get_wallet_zappies(wallet_address: str, season_id: str | None = None) -> list[dict]:
    """
    Returns roster-eligible Zappies (main collection only — not Heroes/collabs)
    with full VLT/INS/SPK stats attached. One indexer call (cached 12h inside
    algorand_lookup) plus local-table stat lookups per held Zappy.

    season_id is optional — when given, overrides each Zappy's permanent
    trait-derived stats with this season's ALLOCATED stats instead (see
    voltball_season_stats.py). Falls back to permanent stats for any
    asset_id not found in the allocation table -- shouldn't normally
    happen (allocation covers the entire real collection at season
    start), but a Zappy minted AFTER a season already started would have
    no allocation row, and this shouldn't hard-fail a lineup over that.
    """
    wallet_data = await verify_wallet_owns_zappy(wallet_address)
    if wallet_data.get("error"):
        raise LineupValidationError(f"Couldn't verify wallet holdings: {wallet_data['error']}")

    zappy_entries = wallet_data.get("zappies", [])
    if not zappy_entries:
        return []

    full_results = await asyncio.gather(*(fetch_zappy_traits(z["asset_id"]) for z in zappy_entries))

    season_stats = {}
    if season_id:
        from voltball_db import get_season_zappy_stats
        season_stats = get_season_zappy_stats(season_id, asset_ids=[z["asset_id"] for z in zappy_entries])

    output = []
    for z in full_results:
        if z is None:
            continue  # shouldn't happen for held assets, but fetch_zappy_traits can return None
        asset_id = z["asset_id"]
        allocated = season_stats.get(asset_id)
        stats = allocated if allocated else z["stats"]
        output.append({
            "asset_id": asset_id,
            "name": z["name"],
            "VLT": stats["VLT"],
            "INS": stats["INS"],
            "SPK": stats["SPK"],
        })
    return output


async def get_hero_ownership(wallet_address: str) -> list[dict]:
    """Returns Hero + collab NFTs held in the wallet — coach-eligible assets."""
    wallet_data = await verify_wallet_owns_zappy(wallet_address)
    if wallet_data.get("error"):
        raise LineupValidationError(f"Couldn't verify wallet holdings: {wallet_data['error']}")

    heroes = [{"asset_id": h["asset_id"], "hero_type": h["hero_type"], "is_collab": False}
              for h in wallet_data.get("heroes", [])]
    collabs = [{"asset_id": c["asset_id"], "hero_type": c["collab_type"], "is_collab": True}
               for c in wallet_data.get("collabs", [])]
    return heroes + collabs


async def validate_lineup(wallet_address: str, formation: str, position_map: dict,
                           team_id: str | None = None, week_number: int | None = None, season_id: str | None = None) -> Team:
    """
    Validates a proposed lineup against LIVE wallet holdings. Returns a
    built Team ready for resolve_match(), or raises LineupValidationError
    with a Discord-displayable message.

    position_map: {asset_id: "QB"|"Striker"|"Mid"|"Guard"}

    team_id/week_number are optional -- when both are given, also
    rejects any asset_id currently injured (out_week == week_number for
    this team). Optional rather than required because this function is
    also usable for pure holdings/shape validation without a specific
    team+week context in mind.

    season_id is optional -- when given, roster stats reflect THIS
    SEASON's allocated values (see voltball_season_stats.py) instead of
    permanent trait-derived ones. Omitting it falls back to permanent
    stats, same as before season allocation existed.
    """
    if formation not in FORMATIONS:
        raise LineupValidationError(f"'{formation}' isn't a valid formation. Choose OFFENSE, BALANCED, or DEFENSE.")

    if len(position_map) != ROSTER_SIZE:
        raise LineupValidationError(
            f"A Voltball lineup needs exactly {ROSTER_SIZE} Zappies assigned — you submitted {len(position_map)}."
        )

    for asset_id, pos in position_map.items():
        if pos not in POSITIONS:
            raise LineupValidationError(f"'{pos}' isn't a valid position (asset {asset_id}). Use QB, Striker, Mid, or Guard.")

    expected_counts = FORMATIONS[formation]
    actual_counts = {p: 0 for p in POSITIONS}
    for pos in position_map.values():
        actual_counts[pos] += 1
    for pos, want in expected_counts.items():
        if actual_counts[pos] != want:
            raise LineupValidationError(
                f"{formation} formation requires {want} {pos}(s) — you assigned {actual_counts[pos]}."
            )

    held = await get_wallet_zappies(wallet_address, season_id=season_id)
    held_by_id = {z["asset_id"]: z for z in held}
    missing = [aid for aid in position_map if aid not in held_by_id]
    if missing:
        raise LineupValidationError(
            f"These Zappies aren't in your wallet right now: {missing}. "
            f"Lineups are checked against live holdings, not a saved roster."
        )

    if team_id is not None and week_number is not None:
        injured_ids = get_injured_asset_ids(team_id, week_number)
        injured_in_lineup = [aid for aid in position_map if aid in injured_ids]
        if injured_in_lineup:
            names = ", ".join(held_by_id[aid]["name"] for aid in injured_in_lineup)
            raise LineupValidationError(
                f"Injured this week, can't play: {names}. Pick someone else for that slot — they're back next week."
            )

    roster = [
        ZappyPlayer(asset_id=z["asset_id"], name=z["name"], VLT=z["VLT"], INS=z["INS"], SPK=z["SPK"])
        for z in held_by_id.values() if z["asset_id"] in position_map
    ]

    return build_team(name="", coach_hero_type=None, formation=formation, roster=roster, position_map=position_map)


async def submit_lineup(guild_id: str, team_id: str, season_id: str, week_number: int,
                         formation: str, position_map: dict, wallet_address: str,
                         tempo: float = TEMPO_DEFAULT) -> dict:
    """
    Validates then upserts a lineup row. Raises LineupValidationError on
    any rule violation — callers (the Discord command) should catch that
    and send the message back to the user, not a raw traceback.

    tempo is validated here but NOT threaded into the Team object
    validate_lineup() builds — that Team is only used to confirm the
    roster/formation are legal, never resolved into a match. tempo only
    matters at actual match-resolution time, via get_locked_lineup_team().
    """
    if not (TEMPO_MIN <= tempo <= TEMPO_MAX):
        raise LineupValidationError(f"Tempo must be between {TEMPO_MIN} and {TEMPO_MAX} — you sent {tempo}.")
    snapped = clamp_tempo(tempo)
    if abs(snapped - tempo) > 1e-9:
        raise LineupValidationError(f"Tempo must be in {TEMPO_STEP} increments — {tempo} isn't valid (try {snapped}).")

    team = await validate_lineup(wallet_address, formation, position_map, team_id=team_id, week_number=week_number)  # raises on failure

    row = {
        "team_id": team_id,
        "season_id": season_id,
        "week_number": week_number,
        "formation": formation,
        "tempo": tempo,
        # Storing name alongside asset_id (not just bare ids) — a public
        # scouting report (/voltball_lineups) needs to show every team's
        # roster names cheaply, without re-fetching stats/holdings for
        # every team, every time someone runs the command.
        "assignments": {
            pos: [{"asset_id": z.asset_id, "name": z.name} for z in team.assignments[pos]] for pos in POSITIONS
        },
    }

    db = get_supabase()
    result = db.table("voltball_lineups").upsert(row, on_conflict="team_id,week_number").execute()
    return result.data[0]


async def get_locked_lineup_team(lineup_row: dict, hero_type: str, wallet_address: str, season_id: str | None = None) -> Team:
    """
    Rebuilds a Team object from a stored lineup row plus a FRESH stat
    lookup — used by the weekly resolution job. Ownership was already
    checked at lock time; this re-fetches current stats to score the
    match (asset_id is authoritative, the stored "name" is only for
    display elsewhere, e.g. /voltball_lineups).

    If a locked Zappy is no longer in the wallet (sold since lock), its
    spot goes to a random fill-in at the same position and the team
    takes the no-lineup penalty -- no forfeit, and no endless retry.

    KNOWN EDGE CASE, not handled: injury eligibility is only checked at
    submission time (see validate_lineup). If a coach submits a future
    week's lineup before an earlier week resolves, and one of their
    already-selected Zappies gets injured in that earlier week's match,
    this function has no way to know that and will still field them.
    Deliberately not fixed here — retroactively invalidating part of an
    already-locked lineup raises its own questions (auto-fill the gap?
    reject the whole lineup and apply the no-lineup penalty instead?)
    that don't have an obviously-right answer, and the practical
    likelihood of someone submitting multiple weeks ahead is low enough
    that this isn't worth guessing at a resolution for right now.
    """
    assignments = lineup_row["assignments"]
    held = await get_wallet_zappies(wallet_address, season_id=season_id)
    held_by_id = {z["asset_id"]: z for z in held}

    roster = []
    position_map = {}
    missing_positions = []  # one entry per locked Zappy the coach no longer holds
    for pos, entries in assignments.items():
        for entry in entries:
            aid = entry["asset_id"] if isinstance(entry, dict) else entry  # supports old bare-id rows too
            z = held_by_id.get(aid)
            if z is None:
                # Sold (or moved) since lineup lock. This used to raise,
                # which left the pairing unresolved and retrying every
                # 20s forever -- the game never played. Now the empty
                # spot gets a random fill-in at the same position and
                # the team plays with the no-lineup penalty instead.
                missing_positions.append(pos)
                continue
            roster.append(ZappyPlayer(asset_id=aid, name=z["name"], VLT=z["VLT"], INS=z["INS"], SPK=z["SPK"]))
            position_map[aid] = pos

    if missing_positions:
        fill_ins = fill_in_players(len(missing_positions), exclude_ids=set(held_by_id), season_id=season_id)
        for player, pos in zip(fill_ins, missing_positions):
            roster.append(player)
            position_map[player.asset_id] = pos
        print(f"[voltball] locked lineup for {wallet_address[:8]}…: {len(missing_positions)} Zappy(s) no longer held, "
              f"fielding random fill-ins with the no-lineup penalty.")

    team = build_team(name="", coach_hero_type=hero_type, formation=lineup_row["formation"],
                      roster=roster, position_map=position_map, tempo=lineup_row.get("tempo", TEMPO_DEFAULT))
    if missing_positions:
        team.auto_lineup_penalty = True
        team.fill_in_count = len(missing_positions)
    return team


async def build_fallback_team(wallet_address: str, hero_type: str | None,
                               team_id: str | None = None, week_number: int | None = None, season_id: str | None = None) -> Team:
    """
    Auto-fields a team from CURRENT wallet holdings when a coach never
    submitted a lineup. Uses the first ROSTER_SIZE held Zappies (by
    whatever order the wallet returns them) in the default BALANCED
    formation, and flags the team with auto_lineup_penalty=True so the
    engine applies the "no game plan" scoring penalty.

    Excludes currently-injured asset_ids from the candidate pool when
    team_id/week_number are given — otherwise a coach who submits a
    lineup gets blocked from playing an injured Zappy, but one who
    never submits at all could have it auto-fielded anyway, which would
    be a real inconsistency, not just a missed nice-to-have.

    season_id is optional -- when given, roster stats reflect this
    season's allocated values instead of permanent trait-derived ones,
    same as validate_lineup/get_locked_lineup_team.

    Never returns None any more (no forfeits): if the wallet holds
    fewer than ROSTER_SIZE non-injured Zappies right now, the empty
    spots get random fill-ins from the collection (see
    fill_in_players). The team already carries the no-lineup penalty,
    so fill-ins don't stack a second one.
    """
    all_held = await get_wallet_zappies(wallet_address, season_id=season_id)
    held = all_held
    if team_id is not None and week_number is not None:
        injured_ids = get_injured_asset_ids(team_id, week_number)
        held = [z for z in held if z["asset_id"] not in injured_ids]

    roster = [
        ZappyPlayer(asset_id=z["asset_id"], name=z["name"], VLT=z["VLT"], INS=z["INS"], SPK=z["SPK"])
        for z in held[:ROSTER_SIZE]
    ]
    fill_in_count = ROSTER_SIZE - len(roster)
    if fill_in_count:
        roster += fill_in_players(fill_in_count, exclude_ids={z["asset_id"] for z in all_held}, season_id=season_id)
        print(f"[voltball] fallback team for {wallet_address[:8]}…: only {ROSTER_SIZE - fill_in_count} playable Zappies held, "
              f"adding {fill_in_count} random fill-in(s).")

    position_map = {}
    counts = FORMATIONS[NO_LINEUP_DEFAULT_FORMATION]
    idx = 0
    for pos, n in counts.items():
        for _ in range(n):
            position_map[roster[idx].asset_id] = pos
            idx += 1

    team = build_team(name="", coach_hero_type=hero_type, formation=NO_LINEUP_DEFAULT_FORMATION,
                       roster=roster, position_map=position_map)
    team.auto_lineup_penalty = True
    team.fill_in_count = fill_in_count
    return team


def _collection_players(asset_ids: list[int], season_id: str | None = None, is_fill_in: bool = False) -> list[ZappyPlayer]:
    """
    ZappyPlayers for arbitrary collection asset_ids, no wallet needed.
    Uses this season's allocated stats when season_id is given, else
    permanent trait-derived stats. Shared by CPU teams and fill-ins.
    """
    from zappy_collection import ZAPPY_COLLECTION
    from stats_engine import calculate_stats

    season_stats = {}
    if season_id:
        from voltball_db import get_season_zappy_stats
        season_stats = get_season_zappy_stats(season_id, asset_ids=list(asset_ids))

    players = []
    for aid in asset_ids:
        entry = ZAPPY_COLLECTION[aid]
        allocated = season_stats.get(aid)
        if allocated:
            stats = allocated
        else:
            traits = {k: entry[k] for k in ["background", "body", "earring", "eyes", "eyewear", "head", "mouth", "skin"]}
            stats = calculate_stats(traits)
        players.append(ZappyPlayer(asset_id=aid, name=entry["name"], VLT=stats["VLT"], INS=stats["INS"],
                                   SPK=stats["SPK"], is_fill_in=is_fill_in))
    return players


def fill_in_players(count: int, exclude_ids: set | None = None, season_id: str | None = None) -> list[ZappyPlayer]:
    """
    Random stand-ins for a coach who can't field ROSTER_SIZE of their
    own Zappies (Dan's season 2 rule: no forfeits -- empty spots get
    random fill-ins and the team plays with the 18% no-lineup penalty).
    Drawn from the whole collection, skipping anything in exclude_ids
    (the coach's own holdings), and marked is_fill_in so they never
    pick up an injury and show as fill-ins in the match lineup.
    """
    import random
    from zappy_collection import ZAPPY_COLLECTION

    if count <= 0:
        return []
    exclude_ids = exclude_ids or set()
    pool = [aid for aid in ZAPPY_COLLECTION.keys() if aid not in exclude_ids]
    return _collection_players(random.sample(pool, count), season_id=season_id, is_fill_in=True)


def build_cpu_team(hero_type: str | None = None, formation: str | None = None, tempo: float | None = None, season_id: str | None = None) -> Team:
    """
    Builds a CPU opponent's roster fresh from the REAL Zappy collection —
    no wallet needed. Used for CPU teams (voltball_teams.is_cpu = True),
    which exist specifically so someone can test solo without a second
    real wallet/Hero: register one real team, add a CPU team, and every
    resolution the CPU side gets a brand-new random 8-Zappy roster in a
    randomly-chosen formation (unless formation is pinned), no lineup
    submission required.

    tempo is randomized across the full 1-10 range (on the 0.5 step) the
    same way formation is (unless pinned) — same reasoning as
    create_cpu_team()'s hero_type randomization: spreads test coverage
    across the whole dial rather than only ever exercising the midpoint.

    season_id is optional -- when given, sampled Zappies use THIS
    season's allocated stats instead of permanent trait-derived ones,
    same as every other stat-reading path. Falls back to permanent
    stats for any asset_id not found in the allocation (shouldn't
    normally happen -- allocation covers the whole collection -- but a
    CPU team is exactly the kind of thing that should degrade
    gracefully rather than hard-fail over an edge case).

    NOT the same as build_fallback_team() — that's a real coach's own
    holdings scored with a penalty for skipping their lineup. This is a
    standing opponent that was never meant to have holdings at all.
    """
    import random
    from zappy_collection import ZAPPY_COLLECTION

    chosen_formation = formation or random.choice(list(FORMATIONS.keys()))
    if tempo is not None:
        chosen_tempo = tempo
    else:
        steps = int(round((TEMPO_MAX - TEMPO_MIN) / TEMPO_STEP))
        chosen_tempo = TEMPO_MIN + random.randint(0, steps) * TEMPO_STEP
    sample_ids = random.sample(list(ZAPPY_COLLECTION.keys()), ROSTER_SIZE)
    roster = _collection_players(sample_ids, season_id=season_id)

    position_map = {}
    counts = FORMATIONS[chosen_formation]
    idx = 0
    for pos, n in counts.items():
        for _ in range(n):
            position_map[roster[idx].asset_id] = pos
            idx += 1

    return build_team(name="", coach_hero_type=hero_type, formation=chosen_formation,
                       roster=roster, position_map=position_map, tempo=chosen_tempo, is_cpu=True)
