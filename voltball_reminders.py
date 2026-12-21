"""
voltball_reminders.py
---------------------
Lineup reminders: about 2 hours before each kickoff, every coach whose
team has no lineup for that week gets one DM. A team without a lineup
still plays, but with an auto-filled lineup and an 18% scoring penalty
each quarter (NO_LINEUP_PENALTY in voltball_engine.py), so a nudge is
worth sending.

- One reminder per team per game. Sent reminders are recorded in the
  voltball_lineup_reminders table so a bot restart doesn't send them
  twice (falls back to memory if the table hasn't been created yet).
- Coaches whose DMs are closed get tagged in the VoltBall announcement
  channel instead.
- /voltball_reminders off|on lets a coach stop or restart them
  (voltball_reminder_prefs table).
- CPU teams and forfeits are skipped.

Tables: see voltball_reminders_setup.sql (run once in Supabase).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from database import get_supabase
import poll_gate
from voltball_conditions import condition_for_week, condition_line
from voltball_cog import _fmt_kickoff_time   # league time, same format as every other post
from voltball_db import get_guild_config
from voltball_engine import NO_LINEUP_PENALTY

SITE_LINEUP_URL = "https://voltball.xyz/lineup.html"
REMIND_BEFORE = timedelta(hours=2)
# Lineups lock when the match resolves, 5 minutes before kickoff. Don't
# send a reminder nobody has time to act on.
MIN_LEAD = timedelta(minutes=15)
CHECK_EVERY_SECONDS = 120
PENALTY_PCT = round((1 - NO_LINEUP_PENALTY) * 100)
ACCENT = discord.Colour.from_rgb(255, 150, 60)


def _parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def lead_text(delta: timedelta) -> str:
    """'2 hours', '1 hour 20 minutes', '45 minutes'."""
    mins = max(0, int(round(delta.total_seconds() / 60)))
    h, m = divmod(mins, 60)
    if h and m >= 5:
        return f"{h} hour{'s' if h != 1 else ''} {m} minutes"
    if h:
        return f"{h} hour{'s' if h != 1 else ''}"
    return f"{m} minutes"


def due_pairings(rows: list[dict], now: datetime) -> list[dict]:
    """Pairings whose kickoff is between MIN_LEAD and REMIND_BEFORE from now."""
    out = []
    for r in rows:
        k = _parse(r.get("scheduled_kickoff_at"))
        if not k or r.get("resolved_at") or r.get("is_forfeit"):
            continue
        if MIN_LEAD <= k - now <= REMIND_BEFORE:
            out.append(r)
    return out


def build_reminder_embed(team_name: str, opp_name: str, kickoff_local: str, lead: str,
                         condition: dict | None, week_label: str) -> discord.Embed:
    e = discord.Embed(
        title=f"⏰ Your lineup isn't set: kickoff in {lead}",
        description=(
            f"**{team_name}** vs **{opp_name}** ({week_label}) kicks off at **{kickoff_local}** Central.\n"
            f"Without a lineup, your team plays an auto-filled one with a {PENALTY_PCT}% scoring penalty each quarter."
        ),
        colour=ACCENT,
    )
    if condition:
        e.add_field(name="Match-day condition", value=condition_line(condition), inline=False)
    e.set_footer(text="One reminder per game · /voltball_reminders off to stop them")
    return e


def lineup_button() -> discord.ui.View:
    v = discord.ui.View()
    v.add_item(discord.ui.Button(label="Set my lineup", url=SITE_LINEUP_URL, style=discord.ButtonStyle.link))
    return v


class VoltballRemindersCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._sent_mem: set[tuple[str, str]] = set()
        self._table_ok = True      # flips off if voltball_lineup_reminders doesn't exist yet
        # Only read when a reminder window is about to open (see poll_gate.py);
        # with no active season that's one read every 10 minutes.
        self._gate = poll_gate.gate("voltball_reminders")
        self.lineup_reminders.start()

    def cog_unload(self):
        self.lineup_reminders.cancel()

    # ── data (sync; run in a thread) ──────────────────────────────────────────

    def _load_due(self, now: datetime):
        db = get_supabase()
        seasons = (db.table("voltball_seasons").select("*")
                   .in_("status", ["active", "playoffs"]).execute()).data or []
        by_id = {s["id"]: s for s in seasons}
        if not by_id:
            return [], {}
        # Looks MAX_IDLE past the reminder window so the read gate knows
        # when the next window opens.
        hi = self._gate.horizon(now + REMIND_BEFORE + timedelta(minutes=1)).isoformat()
        rows = (db.table("voltball_schedule").select("*")
                .in_("season_id", list(by_id))
                .is_("resolved_at", "null")
                .not_.is_("scheduled_kickoff_at", "null")
                .lte("scheduled_kickoff_at", hi)
                .execute()).data or []
        due = due_pairings(rows, now)
        nxt = poll_gate.earliest(
            k - REMIND_BEFORE for k in (_parse(r.get("scheduled_kickoff_at")) for r in rows)
            if k and k - now > REMIND_BEFORE)
        self._next_window = nxt
        return due, by_id

    def _already_sent(self, schedule_id: str, team_id: str) -> bool:
        if (schedule_id, team_id) in self._sent_mem:
            return True
        if not self._table_ok:
            return False
        try:
            rows = (get_supabase().table("voltball_lineup_reminders").select("schedule_id")
                    .eq("schedule_id", schedule_id).eq("team_id", team_id).execute()).data or []
            if rows:
                self._sent_mem.add((schedule_id, team_id))   # don't re-read it every loop
            return bool(rows)
        except Exception as e:
            print(f"[voltball] reminders: sent-log table unavailable, using memory ({e!r})")
            self._table_ok = False
            return False

    def _mark_sent(self, schedule_id: str, team_id: str, how: str):
        self._sent_mem.add((schedule_id, team_id))
        if not self._table_ok:
            return
        try:
            get_supabase().table("voltball_lineup_reminders").insert(
                {"schedule_id": schedule_id, "team_id": team_id, "sent_via": how}).execute()
        except Exception as e:
            print(f"[voltball] reminders: couldn't record sent reminder ({e!r})")

    @staticmethod
    def _opted_out(discord_user_id: str) -> bool:
        try:
            rows = (get_supabase().table("voltball_reminder_prefs").select("opted_out")
                    .eq("discord_user_id", str(discord_user_id)).execute()).data or []
            return bool(rows and rows[0].get("opted_out"))
        except Exception:
            return False   # table not created yet: everyone gets reminders

    @staticmethod
    def _team(team_id: str) -> dict:
        rows = (get_supabase().table("voltball_teams").select("*").eq("id", team_id).execute()).data or []
        return rows[0] if rows else {}

    @staticmethod
    def _has_lineup(team_id: str, week: int) -> bool:
        rows = (get_supabase().table("voltball_lineups").select("id")
                .eq("team_id", team_id).eq("week_number", week).execute()).data or []
        return bool(rows)

    # ── loop ──────────────────────────────────────────────────────────────────

    @tasks.loop(seconds=CHECK_EVERY_SECONDS)
    async def lineup_reminders(self):
        now = datetime.now(timezone.utc)
        if not self._gate.ready(now):
            return
        try:
            self._next_window = None
            due, seasons = await asyncio.to_thread(self._load_due, now)
            for p in due:
                for side, other in (("team_a_id", "team_b_id"), ("team_b_id", "team_a_id")):
                    try:
                        await self._remind_one(p, p[side], p[other], seasons.get(p["season_id"]) or {}, now)
                    except Exception as e:
                        print(f"[voltball] reminders: pairing {p.get('id')} {side} failed: {e!r}")
            # Anyone in an open window not yet settled (sent, has a lineup,
            # opted out) gets checked again next tick, as before.
            open_left = any(
                p.get(side) and (p["id"], p[side]) not in self._sent_mem
                for p in due for side in ("team_a_id", "team_b_id"))
            if open_left:
                self._gate.wake()
            else:
                self._gate.schedule(self._next_window, now)
        except Exception as e:
            wait = self._gate.failed(now)
            print(f"[voltball] reminders loop error (next try in {int(wait.total_seconds())}s): {e!r}")

    @lineup_reminders.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()

    async def _remind_one(self, pairing: dict, team_id: str, opp_id: str, season: dict, now: datetime):
        if not team_id:
            return
        sid = pairing["id"]
        if await asyncio.to_thread(self._already_sent, sid, team_id):
            return
        team = await asyncio.to_thread(self._team, team_id)
        owner = team.get("owner_discord_id")
        if not team or team.get("is_cpu") or not owner:
            self._sent_mem.add((sid, team_id))   # CPU / no coach: never reminded
            return
        week = pairing["week_number"]
        if await asyncio.to_thread(self._has_lineup, team_id, week):
            self._sent_mem.add((sid, team_id))   # lineup is in: nothing to remind, don't re-read
            return
        if await asyncio.to_thread(self._opted_out, owner):
            self._sent_mem.add((sid, team_id))   # don't re-check every loop
            return

        opp = await asyncio.to_thread(self._team, opp_id) if opp_id else {}
        kickoff = _parse(pairing["scheduled_kickoff_at"])
        kickoff_local = _fmt_kickoff_time(pairing["scheduled_kickoff_at"])
        week_label = "Playoffs" if pairing.get("is_playoff") else f"Week {week}"
        try:
            cond = condition_for_week(season.get("id") or pairing["season_id"], week)
        except Exception:
            cond = None
        embed = build_reminder_embed(team.get("team_name") or "Your team", opp.get("team_name") or "your opponent",
                                     kickoff_local, lead_text(kickoff - now), cond, week_label)

        how = None
        try:
            user = self.bot.get_user(int(owner)) or await self.bot.fetch_user(int(owner))
            await user.send(embed=embed, view=lineup_button())
            how = "dm"
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
            print(f"[voltball] reminders: DM to {owner} failed ({e!r}); trying the channel")
            how = await self._tag_in_channel(season.get("guild_id") or team.get("guild_id"), owner,
                                             team.get("team_name"), opp.get("team_name"), kickoff_local)
        if how:
            await asyncio.to_thread(self._mark_sent, sid, team_id, how)
            print(f"[voltball] reminders: lineup reminder for team {team_id} ({how})")

    async def _tag_in_channel(self, guild_id, owner, team_name, opp_name, kickoff_local) -> str | None:
        if not guild_id:
            return None
        cfg = await asyncio.to_thread(get_guild_config, str(guild_id))
        ch_id = cfg.get("announcement_channel_id")
        if not ch_id:
            return None
        channel = self.bot.get_channel(int(ch_id)) or await self.bot.fetch_channel(int(ch_id))
        await channel.send(
            f"<@{owner}> your lineup for **{team_name or 'your team'}** vs **{opp_name or 'your opponent'}** "
            f"({kickoff_local} Central) isn't set yet. Set it here: <{SITE_LINEUP_URL}>",
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        return "channel"

    # ── /voltball_reminders ───────────────────────────────────────────────────

    @app_commands.command(name="voltball_reminders", description="Turn your VoltBall lineup reminders on or off.")
    @app_commands.describe(setting="off stops the 2-hour lineup reminders; on starts them again")
    @app_commands.choices(setting=[app_commands.Choice(name="off", value="off"),
                                   app_commands.Choice(name="on", value="on")])
    async def voltball_reminders(self, interaction: discord.Interaction, setting: app_commands.Choice[str]):
        off = setting.value == "off"
        try:
            await asyncio.to_thread(lambda: get_supabase().table("voltball_reminder_prefs").upsert({
                "discord_user_id": str(interaction.user.id), "opted_out": off,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).execute())
        except Exception as e:
            print(f"[voltball] reminders: saving preference failed: {e!r}")
            return await interaction.response.send_message(
                "I couldn't save that just now. Please try again later.", ephemeral=True)
        await interaction.response.send_message(
            "Lineup reminders are off. Turn them back on any time with `/voltball_reminders on`." if off
            else "Lineup reminders are on. You'll get a DM about 2 hours before kickoff if your lineup isn't set.",
            ephemeral=True)
