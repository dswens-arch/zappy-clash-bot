"""
voltball_practice.py
--------------------
Practice day (season 2): a midweek reason to show up between Sundays.

  Wednesday 1 PM CT  one post in the VoltBall channel: Sunday's forecast
                     (the week's match-day condition), every matchup with
                     both coaches tagged once, a scouting line naming the
                     opponent's standout unit, a "Pick my drill" button and
                     a nudge to ask the bot which drill fits.
  Until the week     coaches pick ONE drill (voltball_drills.py) from the
  opens (Sat 9 AM)   button, /voltball_drill, or the "Lock in" button under
                     the chat bot's drill advice. They can change it until
                     the week opens; then it's locked.
  Friday 6 PM CT     one DM to coaches with a game and no pick (honours
                     /voltball_reminders off). DMs closed = skipped, no
                     channel tag: one ping a week is the Wednesday post.
  Saturday 9 AM      the week-open matchup post lists every team's drill.
  Sunday             voltball_cog reads the picks and the engine applies
                     them (voltball_engine Team.drill).

No pick = no boost and no penalty. CPU teams and teams on a bye get none.
Playoff and consolation weeks get practice day too (pairings exist from
Sunday night).

Picks live in voltball_practice (voltball_practice_setup.sql, run once).
They're public as soon as they're made: drills don't counter each other,
and the website reads them with the anon key like every other table.
Without the table the bot keeps working: the post says picking is
unavailable and every game plays with no drill.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time as dt_time, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

import voltball_drills as D
import voltball_engine as E
from database import get_supabase
from voltball_conditions import condition_for_week, condition_line
from voltball_db import get_active_or_playoff_season, get_guild_config, get_lineup, get_teams_for_season
from voltball_schedule import get_week_pairings, week_is_open

LEAGUE_TIMEZONE = ZoneInfo("America/Chicago")   # same as voltball_cog (not imported: voltball_cog imports this module)
TABLE = "voltball_practice"
PRACTICE_WEEKDAY = 2                      # Wednesday (Monday = 0)
PRACTICE_TIME = dt_time(hour=13, minute=0, tzinfo=LEAGUE_TIMEZONE)
NUDGE_WEEKDAY = 4                         # Friday
NUDGE_TIME = dt_time(hour=18, minute=0, tzinfo=LEAGUE_TIMEZONE)
PICK_BUTTON_ID = "voltball_practice:pick"
GUIDE_URL = "https://voltball.xyz/guide.html#practice"
ACCENT = discord.Colour.from_rgb(255, 205, 40)
UNIT_NAMES = {"Striker": "Surge Backs", "Mid": "Conductors", "Guard": "Guards"}
LOCK_TEXT = "Saturday at 9 AM, when the week opens"


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _week_label(season: dict, week: int) -> str:
    return "Playoffs" if (season.get("week_count") and week > season["week_count"]) else f"Week {week}"


# ── scouting (pure) ───────────────────────────────────────────────────────────

def unit_values(assignments: dict, stats: dict[int, dict]) -> dict[str, float]:
    """
    What each unit adds to a quarter, by the engine's own weights:
    Surge Backs = Striker component, Conductors = Mid component, Guards =
    turnover bonus + the defense they apply (scaled to points against an
    average offense). assignments: {pos: [{"asset_id": ...} | asset_id]}.
    """
    def pool(pos, stat):
        total = 0.0
        for e in assignments.get(pos, []) or []:
            aid = int(e["asset_id"] if isinstance(e, dict) else e)
            total += float((stats.get(aid) or {}).get(stat, 0))
        return total
    striker = pool("Striker", "VLT") * E.OFFENSE_WEIGHT_PRIMARY + pool("Striker", "SPK") * E.OFFENSE_WEIGHT_SECONDARY
    mid = pool("Mid", "SPK") * E.PLAYMAKING_WEIGHT_PRIMARY + pool("Mid", "INS") * E.PLAYMAKING_WEIGHT_SECONDARY
    guard_ins = pool("Guard", "INS")
    # ~40 voltage of offense a quarter for an average Balanced lineup
    guard = (guard_ins * E.TURNOVER_RATE_PRIMARY + pool("Guard", "VLT") * E.TURNOVER_RATE_SECONDARY
             + 40.0 * min(guard_ins * E.DEFENSE_RATE, E.DEFENSE_CAP))
    return {"Striker": striker, "Mid": mid, "Guard": guard}


def standout_units(values_by_team: dict[str, dict[str, float]]) -> dict[str, tuple[str, int, int]]:
    """{team_id: (unit, rank, of)} -- each team's best-ranked unit across the league (ties -> biggest value)."""
    out = {}
    n = len(values_by_team)
    if not n:
        return out
    ranks: dict[str, dict[str, int]] = {t: {} for t in values_by_team}
    for unit in ("Striker", "Mid", "Guard"):
        order = sorted(values_by_team, key=lambda t: -values_by_team[t][unit])
        for i, t in enumerate(order, 1):
            ranks[t][unit] = i
    for t, r in ranks.items():
        unit = min(r, key=lambda u: (r[u], -values_by_team[t][u]))
        out[t] = (unit, r[unit], n)
    return out


def scouting_line(opp: dict, standout: Optional[tuple[str, int, int]]) -> str:
    name = opp.get("team_name") or "Your opponent"
    if opp.get("is_cpu"):
        return f"{name} is a CPU team with a new random roster every week."
    if not standout:
        return f"{name} hasn't set a lineup yet this season."
    unit, rank, of = standout
    if rank <= 3:
        return f"{name}'s {UNIT_NAMES[unit]} rank {_ordinal(rank)} of {of} in the league."
    return f"{name} has no top-3 unit. Their best is the {UNIT_NAMES[unit]}, {_ordinal(rank)} of {of}."


def drill_menu_lines() -> list[str]:
    return [f"{D.DRILLS[k]['emoji']} **{D.DRILLS[k]['name']}**: {D.DRILLS[k]['summary']} {D.DRILLS[k]['best_with']}."
            for k in D.ORDER]


# ── data (sync; run in a thread) ──────────────────────────────────────────────

def get_week_picks(season_id: str, week: int) -> dict[str, str]:
    """{team_id: drill_key} for a week. Empty if the table doesn't exist yet."""
    try:
        rows = (get_supabase().table(TABLE).select("team_id, drill")
                .eq("season_id", season_id).eq("week_number", week).execute()).data or []
    except Exception as e:
        print(f"[voltball] practice: couldn't read picks ({e!r})")
        return {}
    return {r["team_id"]: r["drill"] for r in rows if r.get("drill") in D.DRILLS}


def save_pick(season_id: str, week: int, team_id: str, drill: str, picked_by: str):
    get_supabase().table(TABLE).upsert({
        "season_id": season_id, "week_number": week, "team_id": team_id, "drill": drill,
        "picked_by": str(picked_by), "picked_at": datetime.now(timezone.utc).isoformat(),
    }, on_conflict="team_id,week_number").execute()


def team_game(season_id: str, week: int, team_id: str) -> Optional[dict]:
    """This week's pairing for a team, or None (bye / no pairings yet)."""
    for p in get_week_pairings(season_id, week):
        if team_id in (p["team_a_id"], p["team_b_id"]):
            return p
    return None


def pick_context(guild_id: str, user_id: int) -> dict:
    """
    Everything a pick needs, or {"error": text}. Checks: a live season, the
    user coaches a team in it, that team has a game this week, and the week
    hasn't opened (picks lock then).
    """
    season = get_active_or_playoff_season(str(guild_id))
    if not season or not season.get("current_week"):
        return {"error": "There's no VoltBall season running right now."}
    teams = get_teams_for_season(season["id"])
    team = next((t for t in teams if str(t.get("owner_discord_id")) == str(user_id) and not t.get("is_cpu")), None)
    if not team:
        return {"error": "Only coaches with a team this season can pick a drill."}
    week = season["current_week"]
    label = _week_label(season, week)
    game = team_game(season["id"], week, team["id"])
    if not game:
        return {"error": f"**{team['team_name']}** has no game in {label}, so there's nothing to practice for."}
    if week_is_open(season["id"], week):
        return {"error": f"Drills for {label} locked when the week opened. Your next pick opens Wednesday."}
    current = get_week_picks(season["id"], week).get(team["id"])
    return {"season": season, "team": team, "week": week, "label": label, "current": current}


def build_post_data(season: dict) -> Optional[dict]:
    """Content for the Wednesday post, or None if there's nothing to post."""
    week = season.get("current_week")
    if not week or week_is_open(season["id"], week):
        return None
    pairings = get_week_pairings(season["id"], week)
    if not pairings:
        return None
    teams = {t["id"]: t for t in get_teams_for_season(season["id"])}

    # Latest lineup per team: this week's if locked already, else last week's.
    lineups = {}
    for tid, t in teams.items():
        if t.get("is_cpu"):
            continue
        lu = get_lineup(tid, week) or (get_lineup(tid, week - 1) if week > 1 else None)
        if lu and lu.get("assignments"):
            lineups[tid] = lu["assignments"]
    ids = sorted({int(e["asset_id"] if isinstance(e, dict) else e)
                  for a in lineups.values() for v in a.values() for e in (v or [])})
    stats = {}
    if ids:
        from zappy_chat_voltball import _stats_for   # season allocation, then the collection
        stats = _stats_for(season["id"], ids)
    values = {tid: unit_values(a, stats) for tid, a in lineups.items()}
    standouts = standout_units(values)

    games = []
    for p in sorted(pairings, key=lambda p: (p["team_a_id"], p["team_b_id"])):
        a, b = teams.get(p["team_a_id"], {}), teams.get(p["team_b_id"], {})
        games.append({"a": a, "b": b,
                      "scout_a": scouting_line(b, standouts.get(b.get("id"))),   # what team A should know
                      "scout_b": scouting_line(a, standouts.get(a.get("id")))})
    return {"season": season, "week": week, "label": _week_label(season, week),
            "condition": condition_for_week(season["id"], week), "games": games}


def _coach(t: dict) -> str:
    name = f"**{t.get('team_name') or 'TBD'}**"
    if t.get("is_cpu") or not t.get("owner_discord_id"):
        return name
    return f"{name} (<@{t['owner_discord_id']}>)"


def build_post(data: dict, bot_mention: str) -> tuple[list[str], discord.Embed]:
    """Message chunks (each under Discord's 2000 limit) + the drill embed."""
    lines = [f"🏈 **PRACTICE DAY · {data['label']}**",
             f"Sunday's forecast: {condition_line(data['condition'])}",
             f"Pick one drill by {LOCK_TEXT}. It counts for this Sunday's game only.", ""]
    for g in data["games"]:
        lines.append(f"{_coach(g['a'])} vs {_coach(g['b'])}")
        if not g["a"].get("is_cpu"):
            lines.append(f"> {g['scout_a']}")
        if not g["b"].get("is_cpu"):
            lines.append(f"> {g['scout_b']}")
    lines += ["", f"Not sure which drill fits? Tag {bot_mention} and ask \"which drill should I pick?\""]

    chunks, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 1 > 1900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)

    embed = discord.Embed(title="This week's drills", colour=ACCENT,
                          description="\n".join(drill_menu_lines())
                          + "\n\nNo pick means no boost and no penalty. You can change your pick until it locks.")
    return chunks, embed


# ── views ─────────────────────────────────────────────────────────────────────

def _drill_options(current: Optional[str]) -> list[discord.SelectOption]:
    return [discord.SelectOption(label=D.DRILLS[k]["name"], value=k, emoji=D.DRILLS[k]["emoji"],
                                 description=D.DRILLS[k]["summary"][:100], default=(k == current))
            for k in D.ORDER]


async def _save_and_confirm(interaction: discord.Interaction, drill: str, edit: bool):
    """Re-checks the lock (a pick can sit open in a menu past Saturday 9 AM), saves, confirms."""
    ctx = await asyncio.to_thread(pick_context, interaction.guild_id, interaction.user.id)
    if "error" in ctx:
        msg = ctx["error"]
    else:
        try:
            await asyncio.to_thread(save_pick, ctx["season"]["id"], ctx["week"], ctx["team"]["id"], drill, interaction.user.id)
            msg = (f"Locked in {D.drill_label(drill)} for **{ctx['team']['team_name']}** in {ctx['label']}. "
                   f"You can change it until {LOCK_TEXT}.")
        except Exception as e:
            print(f"[voltball] practice: saving pick failed: {e!r}")
            msg = "I couldn't save that pick just now. Please try again in a bit."
    if edit:
        await interaction.response.edit_message(content=msg, view=None, embed=None)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


class DrillSelect(discord.ui.Select):
    def __init__(self, current: Optional[str]):
        super().__init__(placeholder="Pick a drill", min_values=1, max_values=1, options=_drill_options(current))

    async def callback(self, interaction: discord.Interaction):
        await _save_and_confirm(interaction, self.values[0], edit=True)


class DrillPickView(discord.ui.View):
    def __init__(self, current: Optional[str]):
        super().__init__(timeout=600)
        self.add_item(DrillSelect(current))


async def send_pick_menu(interaction: discord.Interaction):
    """The private pick menu (button and /voltball_drill both land here)."""
    ctx = await asyncio.to_thread(pick_context, interaction.guild_id, interaction.user.id)
    if "error" in ctx:
        return await interaction.response.send_message(ctx["error"], ephemeral=True)
    now = (f"Your pick right now: {D.drill_label(ctx['current'])}." if ctx["current"]
           else "You haven't picked yet.")
    embed = discord.Embed(title=f"{ctx['team']['team_name']} · {ctx['label']} practice", colour=ACCENT,
                          description="\n".join(drill_menu_lines()) + f"\n\n{now} Picks lock {LOCK_TEXT}.")
    await interaction.response.send_message(embed=embed, view=DrillPickView(ctx["current"]), ephemeral=True)


class PracticePostView(discord.ui.View):
    """Persistent (survives restarts): registered once with bot.add_view."""
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label="How drills work", url=GUIDE_URL, style=discord.ButtonStyle.link))

    @discord.ui.button(label="Pick my drill", style=discord.ButtonStyle.primary, emoji="🏈", custom_id=PICK_BUTTON_ID)
    async def pick(self, interaction: discord.Interaction, button: discord.ui.Button):
        await send_pick_menu(interaction)


class LockInView(discord.ui.View):
    """'Lock in <drill>' under the chat bot's drill advice. Only the coach who asked can press it."""
    def __init__(self, owner_id: int, drill: str):
        super().__init__(timeout=6 * 3600)
        self.owner_id = owner_id
        self.drill = drill
        d = D.DRILLS[drill]
        btn = discord.ui.Button(label=f"Lock in {d['name']}", emoji=d["emoji"], style=discord.ButtonStyle.success)
        btn.callback = self._press
        self.add_item(btn)

    async def _press(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            return await interaction.response.send_message(
                "This button is for the coach who asked. Tap **Pick my drill** on the practice post to pick yours.",
                ephemeral=True)
        await _save_and_confirm(interaction, self.drill, edit=False)


def lock_in_view(owner_id: int, drill: Optional[str]) -> Optional[discord.ui.View]:
    return LockInView(owner_id, drill) if drill in D.DRILLS else None


# ── cog ───────────────────────────────────────────────────────────────────────

class VoltballPracticeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        bot.add_view(PracticePostView())
        self.practice_post.start()
        self.practice_nudge.start()

    def cog_unload(self):
        self.practice_post.cancel()
        self.practice_nudge.cancel()

    @staticmethod
    def _live_seasons() -> list[dict]:
        return (get_supabase().table("voltball_seasons").select("*")
                .in_("status", ["active", "playoffs"]).execute()).data or []

    async def post_for_season(self, season: dict) -> str:
        """Posts the practice post. Returns 'posted' or why it didn't."""
        cfg = await asyncio.to_thread(get_guild_config, season["guild_id"])
        if not cfg.get("announcement_channel_id"):
            return "no announcement channel is set"
        data = await asyncio.to_thread(build_post_data, season)
        if not data:
            return "this week has already opened, or has no games"
        channel = self.bot.get_channel(int(cfg["announcement_channel_id"])) or \
            await self.bot.fetch_channel(int(cfg["announcement_channel_id"]))
        chunks, embed = build_post(data, self.bot.user.mention if self.bot.user else "@Zappy Clash")
        mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
        for c in chunks[:-1]:
            await channel.send(c, allowed_mentions=mentions)
        await channel.send(chunks[-1], embed=embed, view=PracticePostView(), allowed_mentions=mentions)
        print(f"[voltball] practice: posted {data['label']} for season {season['id']}")
        return "posted"

    # Wednesday 1 PM: one post per live season. A time-based loop fires once
    # per day, so a restart never double-posts; a missed post (bot down at
    # 1 PM) can be sent with /voltball_practice_post.
    @tasks.loop(time=PRACTICE_TIME)
    async def practice_post(self):
        if datetime.now(LEAGUE_TIMEZONE).weekday() != PRACTICE_WEEKDAY:
            return
        try:
            seasons = await asyncio.to_thread(self._live_seasons)
        except Exception as e:
            return print(f"[voltball] practice: season lookup failed: {e!r}")
        for s in seasons:
            try:
                await self.post_for_season(s)
            except Exception as e:
                print(f"[voltball] practice: post failed for season {s.get('id')}: {e!r}")

    @practice_post.before_loop
    async def _before_post(self):
        await self.bot.wait_until_ready()

    # Friday 6 PM: one DM to each coach with a game and no pick.
    @tasks.loop(time=NUDGE_TIME)
    async def practice_nudge(self):
        if datetime.now(LEAGUE_TIMEZONE).weekday() != NUDGE_WEEKDAY:
            return
        try:
            seasons = await asyncio.to_thread(self._live_seasons)
        except Exception as e:
            return print(f"[voltball] practice nudge: season lookup failed: {e!r}")
        for s in seasons:
            try:
                await self._nudge_season(s)
            except Exception as e:
                print(f"[voltball] practice nudge failed for season {s.get('id')}: {e!r}")

    @practice_nudge.before_loop
    async def _before_nudge(self):
        await self.bot.wait_until_ready()

    async def _nudge_season(self, season: dict):
        from voltball_reminders import VoltballRemindersCog   # same opt-out as lineup reminders
        week = season.get("current_week")
        if not week or await asyncio.to_thread(week_is_open, season["id"], week):
            return
        pairings = await asyncio.to_thread(get_week_pairings, season["id"], week)
        picks = await asyncio.to_thread(get_week_picks, season["id"], week)
        teams = {t["id"]: t for t in await asyncio.to_thread(get_teams_for_season, season["id"])}
        cond = condition_for_week(season["id"], week)
        label = _week_label(season, week)
        for p in pairings:
            for tid, oid in ((p["team_a_id"], p["team_b_id"]), (p["team_b_id"], p["team_a_id"])):
                t = teams.get(tid) or {}
                owner = t.get("owner_discord_id")
                if t.get("is_cpu") or not owner or tid in picks:
                    continue
                if await asyncio.to_thread(VoltballRemindersCog._opted_out, owner):
                    continue
                opp = (teams.get(oid) or {}).get("team_name") or "your opponent"
                text = (f"🏈 Practice for **{t.get('team_name')}** vs **{opp}** ({label}) closes {LOCK_TEXT}, "
                        f"and you haven't picked a drill yet. Sunday's forecast: {cond['emoji']} {cond['name']}.\n"
                        f"Tap **Pick my drill** on Wednesday's practice post, or use `/voltball_drill`. "
                        f"Turn these off with `/voltball_reminders off`.")
                try:
                    user = self.bot.get_user(int(owner)) or await self.bot.fetch_user(int(owner))
                    await user.send(text)
                except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
                    print(f"[voltball] practice nudge: DM to {owner} failed ({e!r}); skipped")

    # ── commands ──────────────────────────────────────────────────────────────

    @app_commands.command(name="voltball_drill", description="Pick your VoltBall practice drill for this week.")
    async def voltball_drill(self, interaction: discord.Interaction):
        await send_pick_menu(interaction)

    @app_commands.command(name="voltball_practice_post", description="[Admin] Post this week's practice day now (if the Wednesday post was missed).")
    @app_commands.checks.has_permissions(administrator=True)
    async def voltball_practice_post(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        season = await asyncio.to_thread(get_active_or_playoff_season, str(interaction.guild_id))
        if not season:
            return await interaction.followup.send("No VoltBall season is running.", ephemeral=True)
        try:
            outcome = await self.post_for_season(season)
        except Exception as e:
            print(f"[voltball] practice: manual post failed: {e!r}")
            outcome = "something went wrong, check the bot logs"
        await interaction.followup.send("Practice day posted." if outcome == "posted" else f"Not posted: {outcome}.",
                                        ephemeral=True)


def practice_field(season_id: str, week: int, pairings: list[dict], team_lookup: dict) -> Optional[str]:
    """Embed field text for the Saturday week-open post: each team's drill. None if nobody drilled."""
    picks = get_week_picks(season_id, week)
    if not picks:
        return None
    lines = []
    for p in pairings:
        for tid in (p["team_a_id"], p["team_b_id"]):
            t = team_lookup.get(tid) or {}
            if t.get("is_cpu"):
                continue
            lines.append(f"{t.get('team_name') or 'TBD'}: {D.drill_label(picks.get(tid))}")
    text = "\n".join(lines)
    return text if len(text) <= 1024 else text[:1020].rsplit("\n", 1)[0] + "\n…"
