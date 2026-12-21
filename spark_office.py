"""
spark_office.py
----------------
Tier-2 promotion system on top of Spark Jobs. A Spark that's gotten
genuinely lucky in base Jobs (not just grindy — see check_office_eligibility
in database.py) can be sponsored into one of 20 Office seats. Office Sparks
work the same 21 jobs, but at boosted odds/payouts, once a day, with an
active daily check-in requirement.

Promotion is luck-gated both ways: eligibility requires recent hits, not
shift volume, and demotion is a cold streak (consecutive misses), not
inactivity — showing up every day doesn't save a seat that's stopped
hitting. A separate no-show check handles the "you have to actually show
up" side of that.

When all 20 seats are full, a newly-eligible Spark can challenge the seat
with the lowest lifetime hit rate to an async best-of-7 rock/paper/scissors
duel — each side privately submits all 7 picks within an hour (unsubmitted
picks are auto-rolled), then the bot resolves and posts a dramatized
round-by-round reveal.

Env vars required:
  PROMOTION_CHANNEL_ID — where seatings, demotions, and duels get posted
Reuses everything else Spark Jobs already depends on (BOT_WALLET_MNEMONIC,
ALGOD_TOKEN, ALGOD_URL, INDEXER_URL, HOLDER_CHANNEL_ID for tier-ups).
"""

import os
import random
import asyncio
from datetime import datetime, timezone, timedelta, time as dtime

import discord
from discord.ext import commands, tasks
from discord import app_commands

from database import (
    get_wallet,
    get_spark,
    get_sparks_for_wallet,
    push_spark_arc19_upgrade,
    award_spark_job_xp,
    check_office_eligibility,
    get_recent_demotion,
    get_office_seat_count,
    get_office_seat,
    get_office_seats,
    get_lowest_hitrate_seat,
    get_sparks_on_duel_cooldown,
    get_orphaned_in_duel_seats,
    reactivate_orphaned_seat,
    seat_spark,
    vacate_seat,
    create_office_shift,
    get_due_office_jobs,
    complete_office_job,
    get_seats_for_cold_streak_demotion,
    get_seats_for_noshow_demotion,
    get_seats_needing_reminder,
    mark_seat_reminded,
    get_unpaid_office_algo_jobs,
    mark_office_jobs_paid,
    create_office_payout,
    create_office_duel,
    get_pending_duels_for_wallet,
    submit_duel_picks,
    get_expired_pending_duels,
    resolve_office_duel,
    get_office_seats_for_wallet,
    get_working_office_shift,
    get_working_office_shifts_map,
    get_all_office_candidates,
    set_office_shift_time,
    get_active_office_event,
    set_office_event,
    OFFICE_SEAT_CAP,
    OFFICE_SPONSOR_ZAPPY_COUNT,
    OFFICE_ALGO_HIT_CHANCE,
    OFFICE_NFT_HIT_CHANCE,
    OFFICE_PAYOUT_RANGE,
    OFFICE_MAX_SHIFT_PAYOUT,
    OFFICE_MIN_SHIFTS_FOR_DUEL,
    OFFICE_DEMOTION_COOLDOWN_HOURS,
    OFFICE_MIN_SHIFTS,
    OFFICE_WINDOW_SHIFTS,
    OFFICE_HITS_NEEDED,
    OFFICE_DUEL_SUBMIT_HOURS,
    OFFICE_NO_SHOW_GRACE_HOURS,
    OFFICE_FIRST_SHIFT_GRACE_HOURS,
    OFFICE_DEMOTION_MISS_DAYS,
    OFFICE_GAMBLE_HIT_CHANCE_MULT,
    OFFICE_GAMBLE_NFT_CHANCE_MULT,
    OFFICE_GAMBLE_PAYOUT_MULT,
    OFFICE_EVENT_DURATION_HOURS,
)

# Reuse the existing flavor-line banks and small helpers instead of
# duplicating them — Office jobs tell the same 21 stories, just with better
# odds attached.
from spark_jobs import (
    JOBS, JOB_NAMES, JOB_EMOJIS,
    _chunk_lines, _color_for_user, _build_flavor_line,
    TIER_NAMES,
)
from spark_admin import admin_check

PROMOTION_CHANNEL_ID = int(os.environ["PROMOTION_CHANNEL_ID"]) if os.environ.get("PROMOTION_CHANNEL_ID") else None
HOLDER_CHANNEL_ID    = int(os.environ.get("HOLDER_CHANNEL_ID", "1314066280592052244"))

RESOLVER_INTERVAL_MINUTES = 5
# Demotion / duel-expiry / orphaned-seat sweeps run every Nth resolver pass.
HOUSEKEEPING_EVERY_N_PASSES = 3

# Live board — a manual /office-board command always works; this is the
# "shows up on its own" half. Checked every 30 min, ~6% chance each check,
# which averages out to roughly 3-4 unprompted posts a day at random times
# rather than a predictable fixed schedule.
AMBIENT_BOARD_CHECK_MINUTES = 30
AMBIENT_BOARD_CHANCE        = 0.06

# Gossip — pure texture, checked more often than the board since it's cheap
# and low-stakes; ~5% per 45-min check averages a few posts a day.
OFFICE_GOSSIP_CHECK_MINUTES = 45
OFFICE_GOSSIP_CHANCE        = 0.05

# Office-wide events — checked hourly, low chance, so they stay rare and
# feel like a genuine surprise rather than a predictable freebie.
OFFICE_EVENT_CHECK_MINUTES = 60
OFFICE_EVENT_CHANCE        = 0.02

# Twice daily, 12h apart — spaced away from the Clash bracket times (2PM/12AM
# UTC) so a heavy Clash resolution and a promotion sweep don't land at once.
PROMOTION_SWEEP_TIMES = [dtime(hour=6, minute=0, tzinfo=timezone.utc), dtime(hour=18, minute=0, tzinfo=timezone.utc)]

RPS_CHOICES = ["rock", "paper", "scissors"]
RPS_BEATS   = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
RPS_EMOJI   = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
RPS_LABEL   = {"rock": "Rock", "paper": "Paper", "scissors": "Scissors"}

INELIGIBLE_REASONS = {
    "already_seated":     "already holds an Office seat",
    "not_enough_shifts":  "hasn't worked enough base shifts yet",
    "not_lucky_enough":   "hasn't hit enough recently — needs 3+ hits in its last 40 shifts",
    "recently_demoted":   "on cooldown after a recent demotion",
}

SHIFT_SKIP_REASONS = {
    "not_due_yet":      "not due yet",
    "already_working":  "already on shift",
    "in_duel":          "seat tied up in a duel",
}

# Office shifts reuse the same per-job story flavor text as base Jobs, but
# every outcome also gets one of these appended — this is what makes the
# Office actually read like a 9-to-5 rather than just "Jobs with better odds."
# Misses send you home for the day; wins get real workplace praise.
OFFICE_MISS_LINES = [
    "Nothing today — clock out, head home, and get some rest. Same time tomorrow.",
    "Quiet one. Go home, eat some dinner, and recharge — the desk will still be there.",
    "That's a wrap for today. Log off, put your feet up, come back sharp tomorrow.",
    "Slow shift. Head home and decompress — tomorrow's a new day.",
    "No dice this time. Go grab dinner and get some sleep — you've earned the evening off.",
    "Punch out. Rest up tonight and try again tomorrow.",
    "One of those days. Shut the laptop, order something good, and call it early.",
    "Nothing on the books today. Head home — no sense staying late for this.",
    "Coffee didn't help today. Go home, unwind, and reset for tomorrow.",
    "Not every shift's a winner. Go home, get some real rest, and shake it off.",
    "Quiet on the floor. Head out, eat well, and come back fresh.",
    "That one just wasn't in the cards. Go home, relax, try again tomorrow.",
    "Nothing to show for today. Log off early and take the evening for yourself.",
    "Dry spell continues. Go home, get some sleep, don't overthink it.",
    "Long day, short results. Head home and let it go till tomorrow.",
]
OFFICE_ALGO_WIN_LINES = [
    "Outstanding work — that's going in the performance review.",
    "Employee of the Month energy right there.",
    "Management's taking notice. Keep this up.",
    "That's the kind of quarter that gets you a corner office.",
    "Solid close — drinks are on the company tonight.",
    "Someone's getting a raise after that.",
    "Now that's a number worth putting in the newsletter.",
    "That's the kind of day that gets you name-dropped in the town hall.",
    "Numbers like that don't go unnoticed upstairs.",
    "Chalk that up as a career highlight.",
    "That's a bonus-worthy shift if there ever was one.",
    "Someone's putting your name up for the leaderboard.",
    "That's the kind of close that gets applause in the Monday meeting.",
    "Textbook performance. HR's going to want a quote for the newsletter.",
    "That's the shift people talk about at the water cooler.",
]
OFFICE_NFT_WIN_LINES = [
    "That's a career-defining win — frame it for the office wall.",
    "That's the deal that gets you a keynote at the next all-hands.",
    "Landed the big one. That's a corner-office kind of day.",
    "That's how you make partner.",
    "That's the kind of win they name a conference room after.",
    "Legendary quarter. That one's going on the office plaque.",
    "That's the deal of the fiscal year, full stop.",
    "Someone's getting a corner office out of that one.",
    "That's the kind of close that ends up in the annual report.",
]

# Promotion is a bigger moment than any single shift — it's the reward for
# a genuine hot streak, not a grind milestone, so it gets its own bank and
# its own embed treatment rather than a one-line channel post.
OFFICE_PROMOTION_LINES = [
    "The streak got noticed. Welcome to the Office.",
    "That kind of luck doesn't go unnoticed upstairs.",
    "Someone upstairs pulled some strings. New desk, new odds.",
    "Hot hand, corner office. That's how it works around here.",
    "The board took one look at that run and made the call.",
    "Turns out being lucky is a hireable skill.",
    "That's the kind of run that gets you headhunted internally.",
    "Management doesn't ask how, just how often. Welcome aboard.",
    "Somebody pulled a badge and a keycard together real fast.",
]

# Gossip — pure atmosphere, never tied to a roll or a stat. Posts at random
# on its own, same "small chance each check" trick as the ambient board.
OFFICE_GOSSIP_SOLO_LINES = [
    "Rumor has it {name} is up for a raise.",
    "Word around the office is {name} brought homemade cookies today. No one's seen them since.",
    "{name} has been suspiciously quiet during meetings lately.",
    "Someone saw {name} practicing their acceptance speech in the break room mirror.",
    "{name} keeps 'accidentally' cc'ing management on everything.",
    "Overheard: '{name} definitely knows something we don't.'",
    "{name} has a suspiciously tidy desk this week. Something's up.",
    "{name} has been first in, last out all week. Someone's angling for something.",
    "There's a rumor {name} has a standing lunch with the board now.",
]
OFFICE_GOSSIP_DUO_LINES = [
    "{name} and {name2} were seen arguing over the good stapler again.",
    "{name} is covering for {name2}, who's out 'sick' for the third time this month.",
    "Rumor has it {name} and {name2} are in a fierce competition for employee of the month.",
    "{name} keeps taking credit for {name2}'s work in the group chat.",
    "{name} and {name2} were spotted whispering by the printer. Nobody knows why.",
    "{name} and {name2} have matching coffee orders now. Make of that what you will.",
]

# Office-wide events — every seated Spark's odds get boosted at once, for a
# full day, independent of anyone's individual roll.
OFFICE_EVENTS = [
    {"name": "☕ Free Coffee in the Break Room", "algo_bonus": 0.020, "nft_bonus": 0.000},
    {"name": "🎉 Casual Friday Energy",           "algo_bonus": 0.015, "nft_bonus": 0.002},
    {"name": "📈 Good Quarter Vibes Company-Wide", "algo_bonus": 0.025, "nft_bonus": 0.000},
    {"name": "🍕 Pizza Party in the Break Room",   "algo_bonus": 0.020, "nft_bonus": 0.001},
    {"name": "🏆 CEO's in a Good Mood Today",      "algo_bonus": 0.010, "nft_bonus": 0.003},
]

# High-stakes gamble — 6 rotating scenario names/emoji, same underlying
# mechanic and flavor banks either way. Only the name changes, so it
# doesn't feel like the exact same button offer every time.
GAMBLE_SCENARIOS = [
    {"emoji": "🎤", "name": "Big Pitch Meeting"},
    {"emoji": "📊", "name": "Quarterly Business Review"},
    {"emoji": "💼", "name": "Client Negotiation"},
    {"emoji": "🤝", "name": "Merger Talks"},
    {"emoji": "🎯", "name": "Performance Review"},
    {"emoji": "📽️", "name": "Board Presentation"},
]
GAMBLE_SCENARIO_BY_NAME = {s["name"]: s for s in GAMBLE_SCENARIOS}
OFFICE_GAMBLE_OFFER_CHANCE = 0.25  # chance the reminder also offers a gamble button

# Kept scenario-neutral so the same bank reads fine under any of the 6
# names above — nothing here references "pitch" specifically.
GAMBLE_CLOCK_IN_LINES = [
    "walks in, notes in hand, ready for whatever's about to happen.",
    "takes a breath and steps into the room.",
    "double-checks the numbers one more time before walking in.",
    "straightens their collar and heads in.",
    "brought the good font for this one. It's that kind of day.",
]
GAMBLE_WIN_LINES = [
    "Knocked it out of the park.",
    "The room went silent, then erupted.",
    "That's the kind of moment that gets framed on the wall.",
    "Standing ovation. Actual standing ovation.",
    "Someone's already drafting the case study.",
]
GAMBLE_MISS_LINES = [
    "Swung big and missed. Back to the drawing board.",
    "The room was polite about it, which is somehow worse.",
    "Slides crashed halfway through. Rough one.",
    "Nobody asked a single follow-up question. Never good.",
    "Live to fight another day.",
]


def _append_office_line(base: str, addition: str) -> str:
    """
    Appends office-flavor text after the base job-story line, making sure
    there's real sentence-ending punctuation between them first. Without
    this, a base line ending mid-clause (no trailing period) runs straight
    into the next sentence with no separation — e.g. "...no luck Quiet on
    the floor." instead of "...no luck. Quiet on the floor."
    """
    base = base.rstrip()
    if base and base[-1] not in ".!?":
        base += "."
    return f"{base} {addition}"


def _build_gamble_flavor_line(scenario_emoji: str, scenario_name: str, spark_name: str,
                               algo_hit: bool, amount: float | None, nft_name: str | None) -> str:
    """
    Gamble shifts aren't one of the 21 random jobs, so this doesn't go
    through _build_flavor_line (which expects a real JOBS dict key) —
    it's its own flavor entirely, built around whichever of the 6 gamble
    scenarios this particular shift landed on.
    """
    if nft_name:
        return f"{scenario_emoji} **{spark_name}** crushed the {scenario_name} and walked out with **{nft_name}**! {random.choice(GAMBLE_WIN_LINES)}"
    if algo_hit:
        return f"{scenario_emoji} **{spark_name}** crushed the {scenario_name} for **{amount} ALGO**! {random.choice(GAMBLE_WIN_LINES)}"
    return f"{scenario_emoji} **{spark_name}** walked into the {scenario_name}... {random.choice(GAMBLE_MISS_LINES)}"

# Images — same pattern as grand_prix_cog: files committed directly into
# the repo (Railway deploys them to disk, no external hosting needed),
# loaded locally and attached to the message. Missing a file just logs a
# warning and sends without the image rather than breaking anything.
OFFICE_IMAGES_DIR = "office_images"
OFFICE_IMAGE_FILES = {
    "alarm":     "alarm.jpg",
    "board":     "board.jpg",
    "promotion": "promotion.jpg",
}


def _office_image_file(kind: str) -> discord.File | None:
    filename = OFFICE_IMAGE_FILES.get(kind)
    if not filename:
        return None
    path = os.path.join(OFFICE_IMAGES_DIR, filename)
    if not os.path.exists(path):
        print(f"[spark_office] image missing: {path}")
        return None
    return discord.File(path, filename=filename)


def _attach_office_image(embed: discord.Embed, kind: str) -> discord.File | None:
    """Loads the image (if present) and wires it into the embed's set_image
    reference — caller still needs to pass the returned File to the actual
    send() call, Discord requires both together."""
    file = _office_image_file(kind)
    if file:
        embed.set_image(url=f"attachment://{file.filename}")
    return file


def _roll_office_hits(
    spark_tier: int, gamble: bool = False,
    event_algo_bonus: float = 0.0, event_nft_bonus: float = 0.0,
) -> tuple[bool, bool, float | None]:
    algo_chance = OFFICE_ALGO_HIT_CHANCE.get(spark_tier, 0)
    nft_chance  = OFFICE_NFT_HIT_CHANCE.get(spark_tier, 0)
    lo, hi = OFFICE_PAYOUT_RANGE.get(spark_tier, (0.1, 0.3))
    cap = OFFICE_MAX_SHIFT_PAYOUT

    if gamble:
        algo_chance *= OFFICE_GAMBLE_HIT_CHANCE_MULT
        nft_chance  *= OFFICE_GAMBLE_NFT_CHANCE_MULT
        lo *= OFFICE_GAMBLE_PAYOUT_MULT
        hi *= OFFICE_GAMBLE_PAYOUT_MULT
        cap *= OFFICE_GAMBLE_PAYOUT_MULT

    # Office-wide event bonus applies to everyone's roll, gambling or not.
    algo_chance += event_algo_bonus
    nft_chance  += event_nft_bonus

    algo_hit = random.random() < algo_chance
    nft_hit  = random.random() < nft_chance
    amount = None
    if algo_hit:
        amount = round(min(random.uniform(lo, hi), cap), 3)
    return algo_hit, nft_hit, amount


def _judge_round(a: str, b: str) -> int:
    """1 if a beats b, -1 if b beats a, 0 if tie."""
    if a == b:
        return 0
    return 1 if RPS_BEATS[a] == b else -1


def _resolve_rps(challenger_picks: list, defender_picks: list) -> tuple[str, list]:
    """
    Best of 7. Returns ("challenger" | "defender", rounds_detail). If tied
    after 7 (possible when several rounds tie), plays sudden-death rounds
    with fresh random picks on both sides until it's decided.
    """
    rounds = []
    c_wins = d_wins = 0
    for i in range(7):
        a, b = challenger_picks[i], defender_picks[i]
        result = _judge_round(a, b)
        if result == 1:
            c_wins += 1
        elif result == -1:
            d_wins += 1
        rounds.append({"round": i + 1, "challenger": a, "defender": b, "result": result})

    while c_wins == d_wins:
        a, b = random.choice(RPS_CHOICES), random.choice(RPS_CHOICES)
        result = _judge_round(a, b)
        if result == 1:
            c_wins += 1
        elif result == -1:
            d_wins += 1
        rounds.append({"round": len(rounds) + 1, "challenger": a, "defender": b, "result": result, "sudden_death": True})

    return ("challenger" if c_wins > d_wins else "defender"), rounds


def _format_duel_rounds(rounds: list, challenger_name: str, defender_name: str) -> str:
    """
    One line per round instead of a packed emoji string — the old format
    (e.g. "✂️📄📄✂️✂️📄🪨") was genuinely hard to parse, and 🪨 in
    particular reads as a blob/cloud at small size. Word labels alongside
    the emoji remove any ambiguity about which pick was which.
    """
    lines = []
    for r in rounds:
        c_pick = f"{RPS_EMOJI[r['challenger']]} {RPS_LABEL[r['challenger']]}"
        d_pick = f"{RPS_EMOJI[r['defender']]} {RPS_LABEL[r['defender']]}"
        if r["result"] == 1:
            outcome = f"→ **{challenger_name}**"
        elif r["result"] == -1:
            outcome = f"→ **{defender_name}**"
        else:
            outcome = "→ Tie"
        sd_tag = " *(sudden death)*" if r.get("sudden_death") else ""
        lines.append(f"**Round {r['round']}{sd_tag}:** {c_pick} vs {d_pick} {outcome}")
    return "\n".join(lines)


class DuelPickView(discord.ui.View):
    """Ephemeral RPS picker — click one of 3 buttons per round, 7 rounds total."""

    def __init__(self, duel_id: int, side: str, spark_name: str):
        super().__init__(timeout=OFFICE_DUEL_SUBMIT_HOURS * 3600)
        self.duel_id    = duel_id
        self.side       = side
        self.spark_name = spark_name
        self.picks: list[str] = []

    def _progress_text(self) -> str:
        made = " ".join(RPS_EMOJI[p] for p in self.picks) or "—"
        return f"**{self.spark_name}** — round {len(self.picks) + 1} of 7\nSo far: {made}"

    async def _handle_pick(self, interaction: discord.Interaction, choice: str):
        self.picks.append(choice)
        if len(self.picks) < 7:
            await interaction.response.edit_message(content=self._progress_text(), view=self)
            return

        await asyncio.to_thread(submit_duel_picks, self.duel_id, self.side, self.picks)
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=f"✅ All 7 picks locked in for **{self.spark_name}**. Waiting on the other side...",
            view=self,
        )
        self.stop()

    @discord.ui.button(label="Rock", emoji="🪨", style=discord.ButtonStyle.secondary)
    async def rock(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_pick(interaction, "rock")

    @discord.ui.button(label="Paper", emoji="📄", style=discord.ButtonStyle.secondary)
    async def paper(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_pick(interaction, "paper")

    @discord.ui.button(label="Scissors", emoji="✂️", style=discord.ButtonStyle.secondary)
    async def scissors(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handle_pick(interaction, "scissors")


class DuelChoiceSelect(discord.ui.Select):
    """Only shown when a wallet has more than one pending duel at once —
    the common case (exactly one) skips this entirely."""

    def __init__(self, wallet: str, duels: list):
        self.wallet = wallet
        self.duels_by_id = {d["id"]: d for d in duels}
        options = []
        for d in duels:
            if d["challenger_wallet"] == wallet:
                name, opp = d["challenger_name"], d["defender_name"]
            else:
                name, opp = d["defender_name"], d["challenger_name"]
            options.append(discord.SelectOption(label=f"{name} vs {opp}", value=str(d["id"])))
        super().__init__(placeholder="Choose which duel to respond to", options=options[:25])

    async def callback(self, interaction: discord.Interaction):
        duel = self.duels_by_id[int(self.values[0])]
        if duel["challenger_wallet"] == self.wallet:
            side, name, already = "challenger", duel["challenger_name"], duel.get("challenger_picks")
        else:
            side, name, already = "defender", duel["defender_name"], duel.get("defender_picks")

        if already:
            await interaction.response.edit_message(content="✅ You've already submitted picks for this duel.", view=None)
            return

        view = DuelPickView(duel["id"], side, name)
        await interaction.response.edit_message(content=view._progress_text(), view=view)


class DuelChoiceView(discord.ui.View):
    def __init__(self, wallet: str, duels: list):
        super().__init__(timeout=300)
        self.add_item(DuelChoiceSelect(wallet, duels))


class ShiftTimeSelect(discord.ui.Select):
    """24 fixed hourly UTC slots — Discord has no native time picker, and
    this avoids free-text parsing/validation entirely. Applies the chosen
    time to every seat passed in, in one shot — no need to pick per-Spark."""

    def __init__(self, seats: list[tuple[int, str]]):
        options = [discord.SelectOption(label=f"{h:02d}:00 UTC", value=str(h)) for h in range(24)]
        super().__init__(placeholder="Choose your daily shift time (UTC)", options=options)
        self.seats = seats

    async def callback(self, interaction: discord.Interaction):
        hour = int(self.values[0])
        for asa, _ in self.seats:
            await asyncio.to_thread(set_office_shift_time, asa, hour, 0)
        names = ", ".join(f"**{name}**" for _, name in self.seats)
        await interaction.response.edit_message(
            content=f"✅ Daily shift time set to **{hour:02d}:00 UTC** for {names}. "
                    f"Shifts open at this time every day from now on.",
            view=None,
        )


class ShiftTimeSelectView(discord.ui.View):
    def __init__(self, seats: list[tuple[int, str]]):
        super().__init__(timeout=300)
        self.add_item(ShiftTimeSelect(seats))


class OfficeClockInButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"office_reminder_clock_in:(?P<uid>[0-9]+)",
):
    """
    The safe option — always present on a reminder. Bulk-clocks in every
    due seat the wallet holds.

    A DynamicItem instead of a plain static-custom_id Button: the old
    version's custom_id ("office_reminder_clock_in") was identical on
    every single reminder ever posted, for every user, which meant the
    button had no idea who it was actually for — anyone who clicked any
    reminder's button just triggered their OWN due Sparks, regardless of
    whose name/ping was on that particular card. Embedding the intended
    recipient's Discord user ID in the custom_id (and checking it in the
    callback below) is what lets a click be rejected if it's not from
    the person the reminder was actually sent to. DynamicItem is what
    makes that survive a bot restart — Discord.py reconstructs this exact
    button, with the embedded ID intact, by matching the regex `template`
    against the custom_id on the incoming interaction, no pre-registration
    of every possible user needed. Requires discord.py 2.4+.
    """

    def __init__(self, target_user_id: str):
        super().__init__(
            discord.ui.Button(
                label="Clock In", emoji="🕐", style=discord.ButtonStyle.primary,
                custom_id=f"office_reminder_clock_in:{target_user_id}",
            )
        )
        self.target_user_id = target_user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["uid"])

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.target_user_id:
            await interaction.response.send_message(
                "❌ This reminder isn't for your wallet — it only works for the Spark(s) it was sent for.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return
        cog = interaction.client.get_cog("SparkOfficeCog")
        if not cog:
            await interaction.followup.send("❌ Office system isn't loaded right now — try again shortly.", ephemeral=True)
            return
        result = await cog._clock_in_all_due(user_id, wallet)
        await interaction.followup.send(cog._format_clock_in_result(result), ephemeral=True)


class OfficeGambleButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"office_gamble_btn_(?P<scenario>[0-9]+):(?P<uid>[0-9]+)",
):
    """
    The risky option — only shows up ~25% of the time (see
    OFFICE_GAMBLE_OFFER_CHANCE), rotating through 6 scenario names so it
    doesn't read as the same button every time. Bulk-gambles every due
    seat the wallet holds, same "everyone at once" behavior as the safe
    button, just riskier — which is exactly why it matters most here:
    without the same per-recipient check as the Clock In button, anyone
    could accidentally commit their own Sparks to a real gamble by
    clicking a red button on a reminder that was never meant for them.
    """

    def __init__(self, scenario_index: int, target_user_id: str):
        scenario = GAMBLE_SCENARIOS[scenario_index]
        super().__init__(
            discord.ui.Button(
                label=scenario["name"], emoji=scenario["emoji"],
                style=discord.ButtonStyle.danger,
                custom_id=f"office_gamble_btn_{scenario_index}:{target_user_id}",
            )
        )
        self.scenario_index = scenario_index
        self.target_user_id = target_user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(int(match["scenario"]), match["uid"])

    async def callback(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.target_user_id:
            await interaction.response.send_message(
                "❌ This reminder isn't for your wallet — it only works for the Spark(s) it was sent for.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return
        cog = interaction.client.get_cog("SparkOfficeCog")
        if not cog:
            await interaction.followup.send("❌ Office system isn't loaded right now — try again shortly.", ephemeral=True)
            return
        scenario = GAMBLE_SCENARIOS[self.scenario_index]
        result = await cog._gamble_in_all_due(user_id, wallet, scenario)
        await interaction.followup.send(cog._format_gamble_result(result, scenario), ephemeral=True)


class OfficeReminderView(discord.ui.View):
    """
    Persistent (timeout=None). Always carries the safe Clock In button;
    when gamble_scenario_index is given, also carries the riskier option
    for that specific scenario. Both buttons are DynamicItems keyed to
    target_user_id (see above) — Discord.py matches them back by regex
    on custom_id after a restart, so no fixed set of pre-registered
    combinations is needed anymore (cog_load just registers the two
    DynamicItem classes once).
    """

    def __init__(self, target_user_id: str, gamble_scenario_index: int | None = None):
        super().__init__(timeout=None)
        self.add_item(OfficeClockInButton(target_user_id))
        if gamble_scenario_index is not None:
            self.add_item(OfficeGambleButton(gamble_scenario_index, target_user_id))


class SparkOfficeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.resolver.start()
        self.promotion_sweep.start()
        self.ambient_board.start()
        self.office_gossip.start()
        self.office_event_check.start()

    async def cog_load(self):
        # DynamicItems are matched back to a live button by regex on their
        # custom_id (see the classes above), not by pre-registering a fixed
        # set of view instances — so this replaces the old loop that had to
        # register all 7 (recipient-less) user/scenario combinations.
        self.bot.add_dynamic_items(OfficeClockInButton, OfficeGambleButton)

    def cog_unload(self):
        self.resolver.cancel()
        self.promotion_sweep.cancel()
        self.ambient_board.cancel()
        self.office_gossip.cancel()
        self.office_event_check.cancel()

    def _promotion_channel(self) -> discord.TextChannel | None:
        if not PROMOTION_CHANNEL_ID:
            return None
        return self.bot.get_channel(PROMOTION_CHANNEL_ID)

    @staticmethod
    def _shift_time_picker_message(seats: list[tuple]) -> str:
        """
        Message shown alongside the shift-time picker. UTC is confusing to
        pick blind, so this lists every hour slot next to Discord's <t:...>
        timestamp tag — Discord renders that in each viewer's own local
        time automatically, so this works correctly for anyone regardless
        of timezone without us needing to know or ask what it is.
        """
        names = ", ".join(f"**{name}**" for _, name in seats)
        now = datetime.now(timezone.utc)
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        ref_lines = [
            f"`{h:02d}:00 UTC` → <t:{int((today_midnight + timedelta(hours=h)).timestamp())}:t> your time"
            for h in range(24)
        ]
        return (
            f"Pick a daily shift time for {names}.\n"
            f"-# Each UTC slot below, shown in your own local time:\n"
            + "\n".join(ref_lines)
        )

    @staticmethod
    def _promotion_celebration_embed(spark_name: str, discord_user_id: str | None, hits_seen: int | None = None) -> discord.Embed:
        """
        Shared celebration embed for both the manual /office-promote path
        and the auto-sweep — a promotion is the payoff for a genuine hot
        streak, so it earns real fanfare instead of a plain one-line post.
        """
        who = f"<@{discord_user_id}>" if discord_user_id else "Someone"
        line = random.choice(OFFICE_PROMOTION_LINES)
        stat = f"\n\n🔥 {hits_seen} hits in its last 40 shifts." if hits_seen is not None else ""
        embed = discord.Embed(
            title="🎉 PROMOTED TO THE OFFICE!",
            description=f"**{spark_name}** just earned a seat. {who}'s Spark is moving up.\n\n*{line}*{stat}",
            color=0xFFD700,
        )
        embed.set_footer(text="🏢 The Office · run /office-set-shift-time to pick a clock-in time")
        return embed

    # ──────────────────────────────────────────
    # /office-promote — the entry point. Seats directly if a spot is open,
    # otherwise challenges the lowest hit-rate seat on your behalf. asset_id
    # is optional — omit it and every Spark in your wallet gets checked and
    # attempted at once, same "don't make me look up an ID" philosophy as
    # /office-shift.
    # ──────────────────────────────────────────
    @app_commands.command(name="office-promote", description="Try to promote your eligible Spark(s) into the Office")
    @app_commands.describe(asset_id="Optional — ASA ID of one specific Spark. Omit to check your whole wallet.")
    async def office_promote(self, interaction: discord.Interaction, asset_id: int | None = None):
        await interaction.response.defer(ephemeral=True)
        user_id = str(interaction.user.id)

        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return

        if asset_id is not None:
            spark = await asyncio.to_thread(get_spark, asset_id)
            if not spark or spark.get("wallet") != wallet:
                await interaction.followup.send("❌ That Spark isn't registered to your wallet.", ephemeral=True)
                return
            candidates = [spark]
        else:
            candidates = await asyncio.to_thread(get_sparks_for_wallet, wallet)
            if not candidates:
                await interaction.followup.send("❌ No Sparks found on your wallet.", ephemeral=True)
                return
            # get_sparks_for_wallet only selects asset_id/name/spark_type/tier/xp —
            # wallet and discord_user_id aren't in that row, so stamp them on
            # explicitly since every downstream function expects them.
            for spark in candidates:
                spark["wallet"] = wallet
                spark["discord_user_id"] = user_id

        # Filter down to not-already-seated + currently eligible, luckiest first.
        eligible, skipped = [], {}
        for spark in candidates:
            asa = spark["asset_id"]
            if await asyncio.to_thread(get_office_seat, asa):
                skipped[asa] = "already_seated"
                continue
            check = await asyncio.to_thread(check_office_eligibility, asa)
            if not check["eligible"]:
                skipped[asa] = check["reason"]
                continue
            eligible.append((spark, check))
        eligible.sort(key=lambda pair: pair[1]["hits_seen"], reverse=True)

        if not eligible:
            if asset_id is not None:
                reason = INELIGIBLE_REASONS.get(skipped.get(asset_id, "not_eligible"), "not eligible right now")
                await interaction.followup.send(f"❌ Not eligible — {reason}.", ephemeral=True)
            else:
                await interaction.followup.send("❌ None of your Sparks are currently eligible for promotion.", ephemeral=True)
            return

        # Sponsorship is wallet-level — one check covers every eligible Spark this run.
        from algorand_lookup import link_wallet as verify_wallet
        ownership = await verify_wallet(user_id, wallet)
        if ownership.get("error"):
            await interaction.followup.send(f"❌ Couldn't verify wallet holdings: {ownership['error']}", ephemeral=True)
            return
        zappy_count = len(ownership.get("zappies", [])) + len(ownership.get("heroes", [])) + len(ownership.get("collabs", []))
        if zappy_count < OFFICE_SPONSOR_ZAPPY_COUNT:
            await interaction.followup.send(
                f"❌ Needs {OFFICE_SPONSOR_ZAPPY_COUNT} Zappies in your wallet to sponsor a promotion "
                f"— you have {zappy_count}. ({len(eligible)} Spark(s) otherwise ready to go.)",
                ephemeral=True,
            )
            return

        results = []
        newly_seated = []  # (asa, spark_name) — used to offer the shift-time picker after
        for spark, check in eligible:
            asa = spark["asset_id"]
            spark_name = spark.get("name") or spark["spark_type"].capitalize()
            seat_count = await asyncio.to_thread(get_office_seat_count)

            if seat_count < OFFICE_SEAT_CAP:
                try:
                    await asyncio.to_thread(seat_spark, {**spark, "asset_id": asa})
                except Exception as e:
                    # Lost a race to another seating happening at the same
                    # moment — the DB-level cap trigger caught it. Fall
                    # through to the duel path below instead of crashing.
                    print(f"[spark_office] seat_spark race lost for {asa}: {e}")
                else:
                    newly_seated.append((asa, spark_name))
                    results.append(f"🎉 **{spark_name}** promoted into an open seat!")
                    promo_embed = self._promotion_celebration_embed(spark_name, user_id, check["hits_seen"])
                    promo_file = _attach_office_image(promo_embed, "promotion")
                    await self._post_promotion_channel(content=f"<@{user_id}>", embed=promo_embed, file=promo_file)
                    continue

            duel_cooldown = await asyncio.to_thread(get_sparks_on_duel_cooldown)
            if asa in duel_cooldown:
                results.append(f"⏳ **{spark_name}** was just in a duel — needs a bit before challenging again.")
                continue

            target = await asyncio.to_thread(get_lowest_hitrate_seat)
            target = target if (target and target["wallet"] != wallet) else None
            if not target:
                results.append(f"⏳ **{spark_name}** is eligible, but there's no valid seat to challenge right now.")
                continue

            try:
                duel = await asyncio.to_thread(create_office_duel, {**spark, "asset_id": asa}, target)
            except Exception as e:
                print(f"[spark_office] create_office_duel failed for {asa}: {e}")
                results.append(f"⏳ **{spark_name}** is eligible, but couldn't start a duel right now — try again shortly.")
                continue
            results.append(
                f"⚔️ **{spark_name}** is challenging **{target.get('spark_name') or target['spark_type']}** for their seat!"
            )
            await self._post_duel_challenge(duel)

        if skipped:
            results.append(
                f"\nSkipped ({len(skipped)}): "
                + ", ".join(f"`{asa}` ({INELIGIBLE_REASONS.get(r, r)})" for asa, r in skipped.items())
            )

        for chunk in _chunk_lines(results):
            await interaction.followup.send(chunk, ephemeral=True)

        if newly_seated:
            await interaction.followup.send(
                self._shift_time_picker_message(newly_seated),
                view=ShiftTimeSelectView(newly_seated),
                ephemeral=True,
            )

    # ──────────────────────────────────────────
    # /office-progress — see how close every Spark in your wallet is to
    # Office eligibility, without actually attempting a promotion. No ASA
    # needed — checks your whole wallet like the bulk commands do.
    # ──────────────────────────────────────────
    @app_commands.command(name="office-progress", description="See how close your Sparks are to Office eligibility")
    async def office_progress(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return

        sparks = await asyncio.to_thread(get_sparks_for_wallet, wallet)
        if not sparks:
            await interaction.followup.send("❌ No Sparks found on your wallet.", ephemeral=True)
            return

        lines = []
        for spark in sparks:
            asa = spark["asset_id"]
            name = spark.get("name") or spark.get("spark_type", "Spark").capitalize()

            if await asyncio.to_thread(get_office_seat, asa):
                lines.append(f"🏢 **{name}** — already in the Office")
                continue

            demotion = await asyncio.to_thread(get_recent_demotion, asa)
            if demotion:
                demoted_at = datetime.fromisoformat(demotion["demoted_at"])
                cooldown_ends = demoted_at + timedelta(hours=OFFICE_DEMOTION_COOLDOWN_HOURS)
                now = datetime.now(timezone.utc)
                if now < cooldown_ends:
                    hours_left = round((cooldown_ends - now).total_seconds() / 3600, 1)
                    lines.append(f"⏳ **{name}** — on cooldown, {hours_left}h left after a recent demotion")
                    continue

            check = await asyncio.to_thread(check_office_eligibility, asa)
            shifts, hits = check["shifts_seen"], check["hits_seen"]

            if check["eligible"]:
                lines.append(f"✅ **{name}** — eligible now! ({hits} hits in its last {shifts} shifts)")
            elif shifts < OFFICE_MIN_SHIFTS:
                lines.append(f"📊 **{name}** — {shifts}/{OFFICE_MIN_SHIFTS} shifts worked (hits don't count yet)")
            else:
                needed = OFFICE_HITS_NEEDED - hits
                lines.append(
                    f"📊 **{name}** — {hits}/{OFFICE_HITS_NEEDED} hits in its last {shifts} shifts "
                    f"(needs {needed} more)"
                )

        for chunk in _chunk_lines(lines):
            await interaction.followup.send(chunk, ephemeral=True)

    # ──────────────────────────────────────────
    # /office-shift — clocks in EVERY due, active Office seat you hold in
    # one shot. No asset_id needed — same "no picker, send everything"
    # philosophy as /spark-job.
    # ──────────────────────────────────────────
    async def _clock_in_all_due(self, user_id: str, wallet: str) -> dict:
        """Returns {"clocked": [lines...], "skipped": {asa: reason}, "count": n, "no_seats": bool}."""
        seats = await asyncio.to_thread(get_office_seats_for_wallet, wallet)
        if not seats:
            return {"clocked": [], "skipped": {}, "count": 0, "no_seats": True}

        now = datetime.now(timezone.utc)
        clocked_lines = []
        skipped = {}

        for seat in seats:
            if seat["status"] != "active":
                skipped[seat["spark_asa"]] = "in_duel"
                continue

            due = datetime.fromisoformat(seat["next_shift_due_at"])
            if now < due:
                skipped[seat["spark_asa"]] = "not_due_yet"
                continue

            working = await asyncio.to_thread(get_working_office_shift, seat["spark_asa"])
            if working:
                skipped[seat["spark_asa"]] = "already_working"
                continue

            job = random.choice(JOB_NAMES)
            spark_name = seat.get("spark_name") or seat["spark_type"].capitalize()
            emoji = JOB_EMOJIS.get(job, "🔧")
            line = f"{emoji} **{spark_name}** (Office) " + random.choice(JOBS[job]["clock_in"])
            await asyncio.to_thread(create_office_shift, seat, job, line)
            clocked_lines.append(line)

        if clocked_lines:
            channel = self._promotion_channel()
            if channel:
                bullet_lines = [f"• {l}" for l in clocked_lines]
                chunks = _chunk_lines(bullet_lines)
                color = _color_for_user(user_id)
                for i, chunk in enumerate(chunks):
                    embed = discord.Embed(
                        title=f"🕐 Clocking In — {len(clocked_lines)} Office Spark(s)" if i == 0 else "🕐 Clocking In (cont.)",
                        description=chunk,
                        color=color,
                    )
                    await channel.send(content=f"<@{user_id}>" if i == 0 else None, embed=embed)

        return {"clocked": clocked_lines, "skipped": skipped, "count": len(clocked_lines), "no_seats": False}

    def _format_clock_in_result(self, result: dict) -> str:
        if result["no_seats"]:
            return "❌ You don't hold any Office seats."
        if result["count"] == 0 and not result["skipped"]:
            return "❌ You don't hold any Office seats."
        lines = [f"✅ Clocked in **{result['count']}** Office Spark(s)." if result["count"]
                  else "⏳ Nothing to clock in right now."]
        if result["skipped"]:
            lines.append(f"\nSkipped ({len(result['skipped'])}):")
            for asa, reason in result["skipped"].items():
                lines.append(f"  · ASA `{asa}` — {SHIFT_SKIP_REASONS.get(reason, reason)}")
        return "\n".join(lines)

    async def _gamble_in_all_due(self, user_id: str, wallet: str, scenario: dict) -> dict:
        """
        Bulk version of /office-gamble, used by the reminder's gamble
        button — every due, active seat this wallet holds goes into the
        SAME scenario at once, mirroring how the safe Clock In button
        bulk-clocks everyone in rather than picking one at random.
        """
        seats = await asyncio.to_thread(get_office_seats_for_wallet, wallet)
        if not seats:
            return {"gambled": [], "skipped": {}, "count": 0, "no_seats": True}

        now = datetime.now(timezone.utc)
        gambled_lines = []
        skipped = {}

        for seat in seats:
            if seat["status"] != "active":
                skipped[seat["spark_asa"]] = "in_duel"
                continue
            due = datetime.fromisoformat(seat["next_shift_due_at"])
            if now < due:
                skipped[seat["spark_asa"]] = "not_due_yet"
                continue
            working = await asyncio.to_thread(get_working_office_shift, seat["spark_asa"])
            if working:
                skipped[seat["spark_asa"]] = "already_working"
                continue

            spark_name = seat.get("spark_name") or seat["spark_type"].capitalize()
            line = f"{scenario['emoji']} **{spark_name}** (Office) " + random.choice(GAMBLE_CLOCK_IN_LINES)
            await asyncio.to_thread(create_office_shift, seat, scenario["name"], line, True)
            gambled_lines.append(line)

        if gambled_lines:
            channel = self._promotion_channel()
            if channel:
                bullet_lines = [f"• {l}" for l in gambled_lines]
                color = _color_for_user(user_id)
                for i, chunk in enumerate(_chunk_lines(bullet_lines)):
                    embed = discord.Embed(
                        title=f"{scenario['emoji']} {scenario['name']} — {len(gambled_lines)} Office Spark(s)"
                              if i == 0 else f"{scenario['emoji']} {scenario['name']} (cont.)",
                        description=chunk,
                        color=color,
                    )
                    await channel.send(content=f"<@{user_id}>" if i == 0 else None, embed=embed)

        return {"gambled": gambled_lines, "skipped": skipped, "count": len(gambled_lines), "no_seats": False}

    def _format_gamble_result(self, result: dict, scenario: dict) -> str:
        if result["no_seats"]:
            return "❌ You don't hold any Office seats."
        if result["count"] == 0 and not result["skipped"]:
            return "❌ You don't hold any Office seats."
        lines = [f"🎲 Sent **{result['count']}** Spark(s) into the {scenario['name']}." if result["count"]
                  else "⏳ Nothing to send in right now."]
        if result["skipped"]:
            lines.append(f"\nSkipped ({len(result['skipped'])}):")
            for asa, reason in result["skipped"].items():
                lines.append(f"  · ASA `{asa}` — {SHIFT_SKIP_REASONS.get(reason, reason)}")
        return "\n".join(lines)

    @app_commands.command(name="office-shift", description="Clock in all your due Office Spark(s) for today")
    async def office_shift(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        user_id = str(interaction.user.id)
        wallet  = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return
        result = await self._clock_in_all_due(user_id, wallet)
        for chunk in _chunk_lines(self._format_clock_in_result(result).split("\n")):
            await interaction.followup.send(chunk, ephemeral=True)

    # ──────────────────────────────────────────
    # /office-duel-respond — submit picks for a pending duel. No ASA
    # needed — auto-detects which of your Sparks (if any) is in a pending
    # duel. Only shows a picker in the rare case you've got more than one
    # going at once.
    # ──────────────────────────────────────────
    @app_commands.command(name="office-duel-respond", description="Submit your picks for a pending Office duel")
    async def office_duel_respond(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)   # DB lookups below can exceed Discord's 3 s ack window
        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return

        duels = await asyncio.to_thread(get_pending_duels_for_wallet, wallet)
        if not duels:
            await interaction.followup.send("❌ No pending duel found for your Sparks.", ephemeral=True)
            return

        if len(duels) > 1:
            await interaction.followup.send(
                "You've got more than one duel going — pick which one:",
                view=DuelChoiceView(wallet, duels),
                ephemeral=True,
            )
            return

        duel = duels[0]
        if duel["challenger_wallet"] == wallet:
            side, name, already = "challenger", duel["challenger_name"], duel.get("challenger_picks")
        else:
            side, name, already = "defender", duel["defender_name"], duel.get("defender_picks")

        if already:
            await interaction.followup.send("✅ You've already submitted picks for this duel.", ephemeral=True)
            return

        view = DuelPickView(duel["id"], side, name)
        await interaction.followup.send(view._progress_text(), view=view, ephemeral=True)

    # ──────────────────────────────────────────
    # /office-set-shift-time — pick/change a seat's fixed daily anchor.
    # Covers both existing seat-holders (their time was auto-backfilled
    # from the old rolling system and they may want to actually choose
    # one) and anyone who skipped the inline picker after promotion.
    # ──────────────────────────────────────────
    @app_commands.command(name="office-set-shift-time", description="Choose your daily Office clock-in time for all your seated Sparks")
    async def office_set_shift_time(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)   # DB lookups below can exceed Discord's 3 s ack window
        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return

        seats = await asyncio.to_thread(get_office_seats_for_wallet, wallet)
        seats = [s for s in seats if s.get("status") == "active"]
        if not seats:
            await interaction.followup.send("❌ You don't hold any Office seats.", ephemeral=True)
            return

        seat_list = [(s["spark_asa"], s.get("spark_name") or s["spark_type"].capitalize()) for s in seats]
        await interaction.followup.send(
            self._shift_time_picker_message(seat_list),
            view=ShiftTimeSelectView(seat_list),
            ephemeral=True,
        )

    # ──────────────────────────────────────────
    # /office-board — live snapshot of who's seated and what they're doing.
    # Same embed also posts on its own at random intervals (ambient_board,
    # below) so the Office has visible activity without anyone having to ask.
    # ──────────────────────────────────────────
    @app_commands.command(name="office-board", description="See who's working the Office right now")
    async def office_board(self, interaction: discord.Interaction):
        await interaction.response.defer()
        embed = await self._build_office_board_embed()
        board_file = _attach_office_image(embed, "board")
        await interaction.followup.send(embed=embed, file=board_file)

    @staticmethod
    def _progress_bar(filled: int, total: int, length: int = 10) -> str:
        filled_blocks = round(filled / total * length) if total else 0
        return "▰" * filled_blocks + "▱" * (length - filled_blocks)

    def _next_sweep_time(self, now: datetime) -> datetime:
        candidates = []
        for t in PROMOTION_SWEEP_TIMES:
            candidate = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            candidates.append(candidate)
        return min(candidates)

    async def _build_office_board_embed(self) -> discord.Embed:
        seats = await asyncio.to_thread(get_office_seats)  # already sorted lowest hit-rate first
        working_map = await asyncio.to_thread(get_working_office_shifts_map)
        event = await asyncio.to_thread(get_active_office_event)
        now = datetime.now(timezone.utc)
        seat_count = len(seats)
        bar = self._progress_bar(seat_count, OFFICE_SEAT_CAP)
        event_line = ""
        if event:
            expires = datetime.fromisoformat(event["expires_at"])
            event_line = f"\n{event['event_name']} — boosted odds until <t:{int(expires.timestamp())}:R>"

        if not seats:
            embed = discord.Embed(
                title="🏢 The Office — Live Board",
                description=f"{bar}  **0/{OFFICE_SEAT_CAP}** seats filled{event_line}\n\nEmpty right now — be the first with `/office-promote`.",
                color=0x5865F2,
            )
            return embed

        board_lines = [f"{bar}  **{seat_count}/{OFFICE_SEAT_CAP}** seats filled{event_line}", ""]

        by_owner: dict[str | None, list] = {}
        for seat in seats:
            by_owner.setdefault(seat.get("discord_user_id"), []).append(seat)

        # Owners with more seats surface first; otherwise alphabetical by
        # their first Spark's name, just for a stable, predictable order.
        owner_groups = sorted(
            by_owner.items(),
            key=lambda kv: (-len(kv[1]), (kv[1][0].get("spark_name") or "").lower())
        )

        for owner_id, owner_seats in owner_groups:
            owner_tag = f"<@{owner_id}>" if owner_id else "*Unknown owner*"
            board_lines.append(f"__{owner_tag}__")

            for seat in owner_seats:
                name  = seat.get("spark_name") or seat["spark_type"].capitalize()
                shifts, hits, misses = seat["shifts_completed"], seat["hits"], seat["consecutive_misses"]
                rate  = f"{(hits / shifts * 100):.0f}%" if shifts else "—"
                cold_flag = " ❄️" if misses >= max(OFFICE_DEMOTION_MISS_DAYS - 2, 1) else ""

                if seat["status"] == "in_duel":
                    status = "⚔️ duel"
                elif seat["spark_asa"] in working_map:
                    resolve_at = datetime.fromisoformat(working_map[seat["spark_asa"]]["resolve_at"])
                    status = f"🔧 back <t:{int(resolve_at.timestamp())}:R>"
                else:
                    due = datetime.fromisoformat(seat["next_shift_due_at"]) if seat.get("next_shift_due_at") else now
                    status = f"💤 due <t:{int(due.timestamp())}:R>" if now < due else "⏳ due now"

                # Ideographic space (U+3000) for a visual indent — Discord
                # collapses leading regular spaces, this doesn't.
                board_lines.append(f"　🪑 **{name}** — {status} · `{hits}/{shifts}` ({rate}){cold_flag}")

            board_lines.append("")

        # Embed description caps at 4096 chars — 20 short seat lines never
        # comes close, so no chunking/fields needed (embed fields cap at
        # 1024 chars each, which _chunk_lines' default 1800 could exceed).
        embed = discord.Embed(title="🏢 The Office — Live Board", description="\n".join(board_lines), color=0x5865F2)

        # Reuse the same selection logic a real duel spawn uses — seats[0]
        # here is just "lowest raw hit rate," which a brand-new seat (0/0
        # defaults to a rate of 0.0) always wins even though it's actually
        # protected from challenges until OFFICE_MIN_SHIFTS_FOR_DUEL. Showing
        # that seat as "Duel target" is misleading about who can really be
        # challenged right now.
        real_target = await asyncio.to_thread(get_lowest_hitrate_seat)
        if real_target:
            target_name = real_target.get("spark_name") or real_target["spark_type"].capitalize()
            target_rate = (
                f"{(real_target['hits'] / real_target['shifts_completed'] * 100):.0f}%"
                if real_target["shifts_completed"] else "—"
            )
            footer = f"⚔️ Duel target: {target_name} ({target_rate})"
        else:
            footer = "⚔️ No valid duel target right now"
        next_sweep = self._next_sweep_time(now)
        if seat_count >= OFFICE_SEAT_CAP:
            footer += f" · Next auto-sweep <t:{int(next_sweep.timestamp())}:R>"
        embed.set_footer(text=footer)

        return embed

    # ──────────────────────────────────────────
    # Admin — troubleshooting
    # ──────────────────────────────────────────
    @app_commands.command(name="office-force-resolve", description="[Admin] Force-resolve a working Office shift with a chosen outcome")
    @app_commands.describe(
        asset_id="Spark ASA currently on an Office shift",
        outcome="Force this outcome",
        amount="Override ALGO amount (optional — only used for 'algo')",
    )
    @app_commands.choices(outcome=[
        app_commands.Choice(name="ALGO hit", value="algo"),
        app_commands.Choice(name="NFT hit", value="nft"),
        app_commands.Choice(name="Miss", value="miss"),
    ])
    async def office_force_resolve(
        self, interaction: discord.Interaction, asset_id: int,
        outcome: app_commands.Choice[str], amount: float | None = None,
    ):
        if not await admin_check(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        row = await asyncio.to_thread(get_working_office_shift, asset_id)
        if not row:
            await interaction.followup.send("❌ No working Office shift found for that Spark right now.", ephemeral=True)
            return

        resolved = await self._resolve_and_settle([row], forced_outcome=outcome.value, forced_amount=amount)
        if resolved:
            await self._process_algo_payouts()
            await self._post_digest(resolved)
        await interaction.followup.send(f"✅ Force-resolved ASA `{asset_id}` as **{outcome.value}**.", ephemeral=True)

    @app_commands.command(name="office-force-seat", description="[Admin] Manually seat a specific Spark into the Office")
    @app_commands.describe(asset_id="Spark ASA to seat")
    async def office_force_seat(self, interaction: discord.Interaction, asset_id: int):
        if not await admin_check(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        if await asyncio.to_thread(get_office_seat, asset_id):
            await interaction.followup.send("❌ That Spark already holds a seat.", ephemeral=True)
            return

        spark = await asyncio.to_thread(get_spark, asset_id)
        if not spark:
            await interaction.followup.send("❌ Couldn't find that Spark.", ephemeral=True)
            return

        seat_data = {
            "asset_id":        asset_id,
            "wallet":          spark["wallet"],
            "discord_user_id": spark.get("discord_user_id"),
            "name":            spark.get("name"),
            "spark_type":      spark.get("spark_type", ""),
            "tier":            spark.get("tier", 1),
        }
        # admin_override=True — a human deliberately running this command
        # bypasses the cap check entirely, regardless of what else is
        # happening (e.g. another duel independently pending right now).
        await asyncio.to_thread(seat_spark, seat_data, False, True)

        spark_name = spark.get("name") or spark.get("spark_type", "Spark").capitalize()
        await interaction.followup.send(f"✅ **{spark_name}** manually seated in the Office.", ephemeral=True)
        embed = self._promotion_celebration_embed(spark_name, spark.get("discord_user_id"))
        promo_file = _attach_office_image(embed, "promotion")
        await self._post_promotion_channel(embed=embed, file=promo_file)

    # ──────────────────────────────────────────
    # Promotion channel helpers
    # ──────────────────────────────────────────
    async def _post_promotion_channel(self, content: str = None, embed: discord.Embed = None, file: discord.File = None):
        channel = self._promotion_channel()
        if channel:
            await channel.send(content=content, embed=embed, file=file)

    async def _post_duel_challenge(self, duel: dict):
        embed = discord.Embed(
            title="⚔️ Office Duel — Challenge Issued",
            description=(
                f"**{duel['challenger_name']}** (<@{duel['challenger_discord_id']}>) challenges "
                f"**{duel['defender_name']}** (<@{duel['defender_discord_id']}>) for their Office seat.\n\n"
                f"Best of 7, rock/paper/scissors. Both sides run `/office-duel-respond` to submit — "
                f"{OFFICE_DUEL_SUBMIT_HOURS}h to lock in picks or the bot rolls for you."
            ),
            color=0xE67E22,
        )
        ping = f"<@{duel['challenger_discord_id']}> <@{duel['defender_discord_id']}>"
        await self._post_promotion_channel(content=ping, embed=embed)

    # ──────────────────────────────────────────
    # Resolver — shifts, reminders, no-shows, cold-streak demotions, duel expiry
    # ──────────────────────────────────────────
    @tasks.loop(minutes=RESOLVER_INTERVAL_MINUTES)
    async def resolver(self):
        try:
            due = await asyncio.to_thread(get_due_office_jobs)
            resolved = await self._resolve_and_settle(due)
            if resolved:
                await self._process_algo_payouts()
                await self._post_digest(resolved)

            await self._process_shift_reminders()

            # The four sweeps below are each a read, every 5 minutes, and
            # almost always find nothing. Every third pass (15 minutes) is
            # plenty for demotions, duel expiry and seat clean-up.
            self._sweep_pass = (getattr(self, "_sweep_pass", -1) + 1) % HOUSEKEEPING_EVERY_N_PASSES
            if self._sweep_pass == 0:
                await self._process_noshow_demotions()
                await self._process_coldstreak_demotions()
                await self._process_expired_duels()
                await self._process_orphaned_in_duel_seats()

        except Exception as e:
            print(f"[spark_office] resolver error: {e}")

    @resolver.before_loop
    async def before_resolver(self):
        await self.bot.wait_until_ready()
        # Office and base Jobs both resolve on a 5-min cadence. Firing at the
        # exact same instant every cycle doubles simultaneous AlgoNode load
        # (payouts + wallet lookups) — a direct contributor to the July 17
        # quota-exhaustion incident. This offset alone doesn't fix quota
        # exhaustion (algo_quota_guard does that), but there's no reason to
        # keep spiking both loops together on top of it.
        await asyncio.sleep(150)  # 2.5 minutes

    # ──────────────────────────────────────────
    # Auto-promotion sweep — twice daily. Checks every Spark, luckiest
    # first: open seats get auto-filled, and once seats are full, an
    # eligible candidate auto-spawns a duel against the lowest hit-rate
    # seat. Neither side chooses the moment, so both get equal footing —
    # this mirrors /office-promote exactly, just run on everyone at once
    # instead of one Spark at a time on request.
    # ──────────────────────────────────────────
    @tasks.loop(time=PROMOTION_SWEEP_TIMES)
    async def promotion_sweep(self):
        try:
            await self._run_promotion_sweep()
        except Exception as e:
            print(f"[spark_office] promotion sweep error: {e}")

    @promotion_sweep.before_loop
    async def before_promotion_sweep(self):
        await self.bot.wait_until_ready()

    # ──────────────────────────────────────────
    # Ambient board — same embed as /office-board, but shows up on its own.
    # Checked every 30 min with a small independent chance each time, so
    # posts land at random points through the day rather than a predictable
    # schedule. Skips quietly if the Office is empty — no point announcing
    # nothing.
    # ──────────────────────────────────────────
    @tasks.loop(minutes=AMBIENT_BOARD_CHECK_MINUTES)
    async def ambient_board(self):
        try:
            if random.random() >= AMBIENT_BOARD_CHANCE:
                return
            seat_count = await asyncio.to_thread(get_office_seat_count)
            if seat_count == 0:
                return
            embed = await self._build_office_board_embed()
            board_file = _attach_office_image(embed, "board")
            await self._post_promotion_channel(embed=embed, file=board_file)
        except Exception as e:
            print(f"[spark_office] ambient board error: {e}")

    @ambient_board.before_loop
    async def before_ambient_board(self):
        await self.bot.wait_until_ready()

    # ──────────────────────────────────────────
    # Gossip — pure atmosphere, never touches odds/payouts/stats. References
    # currently-seated Sparks by name so the room feels populated rather
    # than 20 people soloing in parallel.
    # ──────────────────────────────────────────
    @tasks.loop(minutes=OFFICE_GOSSIP_CHECK_MINUTES)
    async def office_gossip(self):
        try:
            if random.random() >= OFFICE_GOSSIP_CHANCE:
                return
            seats = await asyncio.to_thread(get_office_seats)
            if not seats:
                return
            names = [s.get("spark_name") or s["spark_type"].capitalize() for s in seats]

            if len(names) >= 2 and random.random() < 0.4:
                a, b = random.sample(names, 2)
                line = random.choice(OFFICE_GOSSIP_DUO_LINES).format(name=a, name2=b)
            else:
                line = random.choice(OFFICE_GOSSIP_SOLO_LINES).format(name=random.choice(names))

            embed = discord.Embed(description=f"💬 *{line}*", color=0x95A5A6)
            await self._post_promotion_channel(embed=embed)
        except Exception as e:
            print(f"[spark_office] gossip error: {e}")

    @office_gossip.before_loop
    async def before_office_gossip(self):
        await self.bot.wait_until_ready()

    # ──────────────────────────────────────────
    # Office-wide events — every seated Spark's odds get boosted at once for
    # a full day, independent of anyone's individual roll. Rare on purpose
    # (2% per hourly check) so it stays a genuine surprise, and only one can
    # be active at a time.
    # ──────────────────────────────────────────
    @tasks.loop(minutes=OFFICE_EVENT_CHECK_MINUTES)
    async def office_event_check(self):
        try:
            # Roll first: 98% of checks end here without reading anything.
            if random.random() >= OFFICE_EVENT_CHANCE:
                return
            active = await asyncio.to_thread(get_active_office_event)
            if active:
                return
            seat_count = await asyncio.to_thread(get_office_seat_count)
            if seat_count == 0:
                return

            event = random.choice(OFFICE_EVENTS)
            await asyncio.to_thread(
                set_office_event, event["name"], event["algo_bonus"], event["nft_bonus"], OFFICE_EVENT_DURATION_HOURS
            )
            embed = discord.Embed(
                title=event["name"],
                description=f"Every seated Spark gets boosted odds for the next {OFFICE_EVENT_DURATION_HOURS}h!",
                color=0x2ECC71,
            )
            await self._post_promotion_channel(embed=embed)
        except Exception as e:
            print(f"[spark_office] event check error: {e}")

    @office_event_check.before_loop
    async def before_office_event_check(self):
        await self.bot.wait_until_ready()

    async def _run_promotion_sweep(self):
        from algorand_lookup import verify_wallet_owns_zappy

        candidates = await asyncio.to_thread(get_all_office_candidates)
        if not candidates:
            return

        for c in candidates:
            wallet = c["wallet"]
            spark_name = c.get("name") or c["spark_type"].capitalize()

            # Re-check seat count fresh each iteration — an earlier candidate
            # in this same sweep may have just filled the last open seat.
            seat_count = await asyncio.to_thread(get_office_seat_count)

            ownership = await verify_wallet_owns_zappy(wallet)
            if ownership.get("error"):
                continue  # couldn't verify this pass, will retry next sweep
            zappy_count = (
                len(ownership.get("zappies", []))
                + len(ownership.get("heroes", []))
                + len(ownership.get("collabs", []))
            )
            if zappy_count < OFFICE_SPONSOR_ZAPPY_COUNT:
                continue  # not sponsored — skip silently, eligible again next sweep

            if seat_count < OFFICE_SEAT_CAP:
                try:
                    await asyncio.to_thread(seat_spark, c)
                except Exception as e:
                    print(f"[spark_office] seat_spark race lost for {c['asset_id']}: {e}")
                else:
                    promo_embed = self._promotion_celebration_embed(spark_name, c.get("discord_user_id"), c["hits_seen"])
                    promo_file = _attach_office_image(promo_embed, "promotion")
                    promo_ping = f"<@{c['discord_user_id']}>" if c.get("discord_user_id") else None
                    await self._post_promotion_channel(content=promo_ping, embed=promo_embed, file=promo_file)
                    continue

            # Seats are full — spawn a duel against the current lowest
            # hit-rate seat. Can't challenge your own seat, and can't
            # challenge again if this Spark was just in a duel.
            duel_cooldown = await asyncio.to_thread(get_sparks_on_duel_cooldown)
            if c["asset_id"] in duel_cooldown:
                continue  # just in a duel — skip this sweep, eligible again next one

            target = await asyncio.to_thread(get_lowest_hitrate_seat)
            if not target or target["wallet"] == wallet:
                continue  # no valid target this pass — try again next sweep

            try:
                duel = await asyncio.to_thread(create_office_duel, c, target)
            except Exception as e:
                print(f"[spark_office] create_office_duel failed for {c['asset_id']}: {e}")
                continue
            await self._post_duel_challenge(duel)

    async def _resolve_and_settle(self, rows: list, forced_outcome: str | None = None, forced_amount: float | None = None) -> list:
        """
        forced_outcome ('algo' | 'nft' | 'miss'), if given, skips the random
        roll — used only by /office-force-resolve for testing. The normal
        resolver loop never passes it, so live play always rolls for real.
        """
        from nft_rewards import award_nft_prize

        event = None if forced_outcome is not None else await asyncio.to_thread(get_active_office_event)
        event_algo_bonus = event["bonus_algo_pct"] if event else 0.0
        event_nft_bonus = event["bonus_nft_pct"] if event else 0.0

        resolved = []
        for row in rows:
            spark_name = row.get("spark_name") or row["spark_type"]
            is_gamble = row.get("is_gamble", False)

            if forced_outcome is not None:
                algo_hit = forced_outcome == "algo"
                nft_hit  = forced_outcome == "nft"
                amount = None
                if algo_hit:
                    lo, hi = OFFICE_PAYOUT_RANGE.get(row["spark_tier"], (0.1, 0.3))
                    amount = forced_amount if forced_amount is not None else round(min(random.uniform(lo, hi), OFFICE_MAX_SHIFT_PAYOUT), 3)
            else:
                algo_hit, nft_hit, amount = _roll_office_hits(
                    row["spark_tier"], gamble=is_gamble,
                    event_algo_bonus=event_algo_bonus, event_nft_bonus=event_nft_bonus,
                )

            nft_asa, nft_name = None, None
            if nft_hit:
                prize = await award_nft_prize(row.get("discord_user_id"), row["wallet"], source="spark_office")
                if prize.get("success"):
                    nft_asa, nft_name = prize["asset_id"], prize["name"]

            outcome = "nft" if nft_asa else ("algo" if algo_hit else "miss")

            if is_gamble:
                gamble_scenario = GAMBLE_SCENARIO_BY_NAME.get(row["job"], GAMBLE_SCENARIOS[0])
                flavor_line = _build_gamble_flavor_line(
                    gamble_scenario["emoji"], gamble_scenario["name"], spark_name, algo_hit, amount, nft_name
                )
                if nft_name:
                    flavor_line += " Opt in to the ASA and run `/claimnft` to collect it!"
            else:
                flavor_line = _build_flavor_line(row["job"], spark_name, algo_hit, amount, nft_name)
                if nft_name:
                    flavor_line = _append_office_line(flavor_line, random.choice(OFFICE_NFT_WIN_LINES))
                    flavor_line += " Opt in to the ASA and run `/claimnft` to collect it!"
                elif algo_hit:
                    flavor_line = _append_office_line(flavor_line, random.choice(OFFICE_ALGO_WIN_LINES))
                else:
                    flavor_line = _append_office_line(flavor_line, random.choice(OFFICE_MISS_LINES))

            await asyncio.to_thread(
                complete_office_job, row["id"], row["spark_asa"], outcome, amount, nft_asa, flavor_line
            )

            xp_result = await asyncio.to_thread(award_spark_job_xp, row["spark_asa"])
            if xp_result.get("upgraded"):
                await asyncio.to_thread(
                    push_spark_arc19_upgrade, row["spark_asa"], xp_result["spark_type"], xp_result["tier_after"]
                )
                await self._post_tier_upgrade(row, xp_result)

            resolved.append({**row, "outcome": outcome, "amount": amount, "nft_asa": nft_asa, "flavor_line": flavor_line})

        return resolved

    async def _post_tier_upgrade(self, row: dict, xp_result: dict):
        channel = self.bot.get_channel(HOLDER_CHANNEL_ID)
        if not channel or not row.get("discord_user_id"):
            return
        new_tier  = xp_result["tier_after"]
        tier_name = TIER_NAMES.get(new_tier, f"T{new_tier}")
        spark_name = row.get("spark_name") or row["spark_type"]
        await channel.send(
            f"🌟 **SPARK UPGRADE!** <@{row['discord_user_id']}>'s **{spark_name}** has evolved to "
            f"**T{new_tier} {tier_name}** working an Office shift! ({xp_result['new_xp']} XP total)"
        )

    async def _process_algo_payouts(self):
        from algo_layer import _send_algo
        from algo_quota_guard import is_quota_blocked

        if await asyncio.to_thread(is_quota_blocked):
            print("[spark_office] Skipping ALGO payout pass — quota block active.")
            # _send_algo would catch this per-wallet anyway (it self-guards),
            # but skipping the whole pass here avoids N redundant "will
            # retry" log lines and Supabase reads every 5-min tick while
            # blocked. Unpaid rows stay unpaid in Supabase — nothing lost,
            # next unblocked pass pays out everything that piled up.
            return

        unpaid = await asyncio.to_thread(get_unpaid_office_algo_jobs)
        if not unpaid:
            return

        by_wallet: dict[str, list] = {}
        for row in unpaid:
            by_wallet.setdefault(row["wallet"], []).append(row)

        for wallet, rows in by_wallet.items():
            total = round(sum(r["amount"] for r in rows), 3)
            if total <= 0:
                continue
            job_ids = [r["id"] for r in rows]
            micro = int(round(total * 1_000_000))
            try:
                txid = await asyncio.to_thread(_send_algo, wallet, micro, f"sparkoffice:payout:{wallet[:8]}")
                await asyncio.to_thread(mark_office_jobs_paid, job_ids)
                await asyncio.to_thread(create_office_payout, wallet, total, len(rows), job_ids, txid)
                print(f"[spark_office] Paid {total} ALGO to {wallet[:8]}... ({len(rows)} shifts) txid={txid}")
            except Exception as e:
                print(f"[spark_office] ALGO payout failed for {wallet}: {e} — will retry next pass")

    async def _post_digest(self, resolved: list):
        channel = self._promotion_channel()
        if not channel:
            return

        misses = [r for r in resolved if r["outcome"] == "miss"]
        wins   = [r for r in resolved if r["outcome"] in ("algo", "nft")]

        for r in wins:
            await self._post_win_embed(r)

        if misses:
            no_ping = discord.AllowedMentions(users=False)
            by_owner: dict[str | None, list] = {}
            for r in misses:
                by_owner.setdefault(r.get("discord_user_id"), []).append(r)
            for owner_id, rows in by_owner.items():
                lines = [
                    f"{GAMBLE_SCENARIO_BY_NAME.get(r['job'], GAMBLE_SCENARIOS[0])['emoji'] if r.get('is_gamble') else JOB_EMOJIS.get(r['job'], '🔧')} {r['flavor_line']}"
                    for r in rows
                ]
                color = _color_for_user(owner_id)
                for i, chunk in enumerate(_chunk_lines(lines)):
                    embed = discord.Embed(
                        title="💤 Office — End of Shift" if i == 0 else "💤 Office — End of Shift (cont.)",
                        description=chunk,
                        color=color,
                    )
                    content = f"<@{owner_id}>" if owner_id else None
                    await channel.send(content=content, embed=embed, allowed_mentions=no_ping)

    async def _post_win_embed(self, r: dict):
        channel = self._promotion_channel()
        if not channel:
            return
        gamble_scenario = GAMBLE_SCENARIO_BY_NAME.get(r["job"], GAMBLE_SCENARIOS[0]) if r.get("is_gamble") else None
        job_emoji  = gamble_scenario["emoji"] if gamble_scenario else JOB_EMOJIS.get(r["job"], "🔧")
        job_label  = gamble_scenario["name"] if gamble_scenario else r["job"]
        spark_name = r.get("spark_name") or r["spark_type"]

        if r["outcome"] == "nft":
            embed = discord.Embed(title=f"🎁 OFFICE NFT DROP — {spark_name}", description=r["flavor_line"], color=0xB833FF)
        else:
            embed = discord.Embed(title=f"💰 OFFICE ALGO HIT — {spark_name}", description=r["flavor_line"], color=0xFFD700)
        embed.set_footer(text=f"{job_emoji} {job_label} · The Office")

        content = f"<@{r['discord_user_id']}>" if r.get("discord_user_id") else None
        await channel.send(content=content, embed=embed)

    async def _process_shift_reminders(self):
        seats = await asyncio.to_thread(get_seats_needing_reminder)
        if not seats:
            return

        # One button already clocks in every due seat for a wallet, so
        # multiple due Sparks on the same wallet get ONE combined alarm
        # instead of a separate embed+button per Spark.
        by_wallet: dict[str, list] = {}
        for seat in seats:
            by_wallet.setdefault(seat["wallet"], []).append(seat)

        for wallet_seats in by_wallet.values():
            await self._send_shift_reminder(wallet_seats)
            for seat in wallet_seats:
                await asyncio.to_thread(mark_seat_reminded, seat["spark_asa"], datetime.now(timezone.utc))

    async def _send_shift_reminder(self, seats: list[dict]):
        discord_id = seats[0].get("discord_user_id")
        mention = f"<@{discord_id}>" if discord_id else None
        names = ", ".join(f"**{s.get('spark_name') or s['spark_type'].capitalize()}**" for s in seats)
        plural = len(seats) > 1

        gamble_index = random.randrange(len(GAMBLE_SCENARIOS)) if random.random() < OFFICE_GAMBLE_OFFER_CHANCE else None

        # A brand-new seat's first shift gets the longer grace, so the alarm
        # should quote that window, not the standard one.
        first_shift = any((s.get("shifts_completed") or 0) == 0 for s in seats)
        grace_hours = OFFICE_FIRST_SHIFT_GRACE_HOURS if first_shift else OFFICE_NO_SHOW_GRACE_HOURS

        description = (
            f"The following Office shift{'s are' if plural else ' is'} open: {names}.\n"
            f"Tap below within **{grace_hours}h** or the seat{'s' if plural else ''} open{'s' if not plural else ''} up."
        )
        if gamble_index is not None:
            scenario = GAMBLE_SCENARIOS[gamble_index]
            description += (
                f"\n\n{scenario['emoji']} **Rare opportunity:** a **{scenario['name']}** just opened up — "
                f"go big instead of playing it safe. Lower odds, way bigger payout."
            )

        embed = discord.Embed(title="⏰ Alarm — time to clock in!", description=description, color=0xE67E22)
        alarm_file = _attach_office_image(embed, "alarm")
        channel = self._promotion_channel()
        if channel:
            # No discord_user_id on record means there's no one to scope the
            # buttons to — send the alarm without them rather than a button
            # that can never legitimately be clicked by anyone.
            view = OfficeReminderView(str(discord_id), gamble_index) if discord_id else None
            await channel.send(content=mention, embed=embed, view=view, file=alarm_file)

    async def _process_noshow_demotions(self):
        no_shows = await asyncio.to_thread(get_seats_for_noshow_demotion)
        for seat in no_shows:
            try:
                # Diagnostic: if a seat ever gets no-showed sooner than
                # expected, these fields show exactly which grace rule fired.
                print(
                    f"[spark_office] no-show vacate: asa={seat['spark_asa']} "
                    f"seated_at={seat.get('seated_at')} "
                    f"shifts_completed={seat.get('shifts_completed')} "
                    f"next_shift_due_at={seat.get('next_shift_due_at')}"
                )
                await asyncio.to_thread(vacate_seat, seat["spark_asa"], "no_show")
                name = seat.get("spark_name") or seat["spark_type"]
                embed = discord.Embed(
                    title="🚪 Seat Vacated — No-Show",
                    description=f"**{name}** (<@{seat.get('discord_user_id')}>) didn't clock in in time. A seat just opened up.",
                    color=0xE74C3C,
                )
                ping = f"<@{seat['discord_user_id']}>" if seat.get("discord_user_id") else None
                await self._post_promotion_channel(content=ping, embed=embed)
            except Exception as e:
                # Don't let one failure (e.g. a Discord hiccup posting the
                # embed) stop the rest of this batch from being processed —
                # matches the guarding pattern used for duels elsewhere in
                # the resolver.
                print(f"[spark_office] no-show demotion failed for {seat.get('spark_asa')}: {e}")

    async def _process_coldstreak_demotions(self):
        cold = await asyncio.to_thread(get_seats_for_cold_streak_demotion)
        for seat in cold:
            try:
                await asyncio.to_thread(vacate_seat, seat["spark_asa"], "cold_streak")
                name = seat.get("spark_name") or seat["spark_type"]
                embed = discord.Embed(
                    title="❄️ Seat Vacated — Cold Streak",
                    description=(
                        f"**{name}** (<@{seat.get('discord_user_id')}>) ran cold — "
                        f"{seat['consecutive_misses']} shifts with no hit. A seat just opened up."
                    ),
                    color=0xE74C3C,
                )
                ping = f"<@{seat['discord_user_id']}>" if seat.get("discord_user_id") else None
                await self._post_promotion_channel(content=ping, embed=embed)
            except Exception as e:
                print(f"[spark_office] cold-streak demotion failed for {seat.get('spark_asa')}: {e}")

    async def _process_expired_duels(self):
        expired = await asyncio.to_thread(get_expired_pending_duels)
        for duel in expired:
            try:
                await self._resolve_one_expired_duel(duel)
            except Exception as e:
                # Whatever went wrong, don't let it block the rest of this
                # batch — resolve_office_duel already ran inside the helper
                # before anything risky, so this duel won't get re-picked-up
                # and retried forever even if something here failed.
                print(f"[spark_office] failed to fully process expired duel {duel.get('id')}: {e}")

    async def _resolve_one_expired_duel(self, duel: dict):
        c_picks = duel.get("challenger_picks") or [random.choice(RPS_CHOICES) for _ in range(7)]
        d_picks = duel.get("defender_picks") or [random.choice(RPS_CHOICES) for _ in range(7)]

        winner_side, rounds = _resolve_rps(c_picks, d_picks)
        winner_asa = duel["challenger_asa"] if winner_side == "challenger" else duel["defender_asa"]
        await asyncio.to_thread(resolve_office_duel, duel["id"], winner_asa, rounds)

        seat_grant_failed = False
        if winner_side == "challenger":
            # Challenger takes the seat — defender is vacated, challenger seated in its place.
            # Duel rows only carry names, not type/tier, so pull the Spark's current
            # record fresh rather than guessing — it may have tiered up since the challenge.
            challenger_spark = await asyncio.to_thread(get_spark, duel["challenger_asa"])
            await asyncio.to_thread(vacate_seat, duel["defender_asa"], "duel_loss")
            challenger_seat_data = {
                "asset_id":        duel["challenger_asa"],
                "wallet":          duel["challenger_wallet"],
                "discord_user_id": duel["challenger_discord_id"],
                "name":            duel["challenger_name"],
                "spark_type":      challenger_spark.get("spark_type", "") if challenger_spark else "",
                "tier":            challenger_spark.get("tier", 1) if challenger_spark else 1,
            }
            try:
                await asyncio.to_thread(seat_spark, challenger_seat_data)
            except Exception as e:
                # Rare timing collision — retry once allowing a single
                # overflow seat (21 max) rather than deny an earned duel
                # win. Every other seating path never sets this flag, so
                # the Office still can't grow past 21 from anywhere else.
                print(f"[spark_office] duel-win seat_spark rejected, retrying with overflow allowed: {e}")
                try:
                    await asyncio.to_thread(seat_spark, challenger_seat_data, True)
                except Exception as e2:
                    print(f"[spark_office] duel-win overflow seat_spark also rejected for {duel['challenger_asa']}: {e2}")
                    seat_grant_failed = True
            winner_name, winner_discord_id = duel["challenger_name"], duel["challenger_discord_id"]
            loser_name, loser_discord_id = duel["defender_name"], duel["defender_discord_id"]
        else:
            # Defender keeps the seat — just clear its in_duel status.
            try:
                from database import get_supabase
                db = await asyncio.to_thread(get_supabase)
                await asyncio.to_thread(
                    lambda: db.table("spark_office_seats").update({"status": "active"}).eq("spark_asa", duel["defender_asa"]).execute()
                )
            except Exception as e:
                # Duel is already resolved either way — worst case the
                # defender's seat stays flagged 'in_duel' until something
                # else touches it, but nothing here should crash the batch.
                print(f"[spark_office] defender reactivation failed for {duel['defender_asa']}: {e}")
            winner_name, winner_discord_id = duel["defender_name"], duel["defender_discord_id"]
            loser_name, loser_discord_id = duel["challenger_name"], duel["challenger_discord_id"]

        round_lines = _format_duel_rounds(rounds, duel["challenger_name"], duel["defender_name"])
        winner_tag = f"**{winner_name}** (<@{winner_discord_id}>)" if winner_discord_id else f"**{winner_name}**"
        loser_tag  = f"**{loser_name}** (<@{loser_discord_id}>)" if loser_discord_id else f"**{loser_name}**"
        # "takes the seat" is only true for a challenger win — the defender
        # never lost it in the first place. Using that phrasing either way
        # makes a successful defense (an established seat, still fully
        # duel-eligible, just fending off the latest challenger) read like
        # a brand-new promotion, which is misleading about the seat's real
        # history.
        if winner_side == "challenger":
            desc = f"{winner_tag} defeats {loser_tag} and takes the seat!\n\n{round_lines}"
        else:
            desc = f"{winner_tag} defends their seat against {loser_tag}!\n\n{round_lines}"
        if seat_grant_failed:
            desc += "\n\n⚠️ The seat was already gone by the time this resolved — no seat granted this time."
        embed = discord.Embed(title="⚔️ Office Duel Resolved", description=desc, color=0xFFD700)
        ping_ids = {duel["challenger_discord_id"], duel["defender_discord_id"]} - {None}
        ping = " ".join(f"<@{did}>" for did in ping_ids) or None
        await self._post_promotion_channel(content=ping, embed=embed)

    async def _process_orphaned_in_duel_seats(self):
        """
        Safety net — reactivates any seat stuck in 'in_duel' with no
        matching pending duel. Should be rare now that duel processing is
        properly guarded, but this makes sure a stuck seat can never
        permanently eat capacity even if some future edge case causes one.
        """
        orphaned = await asyncio.to_thread(get_orphaned_in_duel_seats)
        for seat in orphaned:
            await asyncio.to_thread(reactivate_orphaned_seat, seat["spark_asa"])
            name = seat.get("spark_name") or seat.get("spark_type", "Spark")
            print(f"[spark_office] reactivated orphaned in_duel seat: {name} (ASA {seat['spark_asa']})")


async def setup(bot: commands.Bot):
    await bot.add_cog(SparkOfficeCog(bot))
