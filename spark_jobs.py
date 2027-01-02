"""
spark_jobs.py
-------------
Daily opt-in work system for Sparks. Holders run /spark-job to send every
eligible Spark they hold out on a random shift; each shift resolves 8 hours
later with an independent ALGO-hit / NFT-hit roll, tier-weighted like the
Clash reward system.

Two-part storytelling:
  1. Clock-in — immediate response when /spark-job runs.
  2. Payday   — resolved automatically by the background loop and posted
                to the jobs channel as a live trickle throughout the day.

Payouts go out as real on-chain Algorand transactions to each holder's
linked wallet ADDRESS (spark_holdings.wallet / the same address /link
stores) — there is no internal Supabase balance ledger involved. ALGO
goes out via algo_layer's bot wallet sender (BOT_WALLET_MNEMONIC), the
same wallet that already funds Clash/GP payouts, sent automatically by
the resolver with no action needed from the winner. NFT hits reuse the
existing Zone 5 claim flow (nft_rewards.award_nft_prize / /claimnft) —
a random NFT from whatever's actually sitting in the reward wallet right
now is recorded as a pending prize, and the winner claims it with the
same /claimnft command they already know, once they've opted in.

Env vars required:
  SPARK_JOBS_CHANNEL_ID — channel /spark-job posts clock-ins and the resolver
                           posts payday results to
Existing env vars this depends on (already set for token/nft rewards):
  BOT_WALLET_MNEMONIC, ALGOD_TOKEN, ALGOD_URL, INDEXER_URL
"""

import os
import random
import asyncio
from datetime import datetime, timezone, time as dtime

import discord
from discord.ext import commands, tasks
from discord import app_commands

from database import (
    get_wallet,
    get_eligible_sparks_for_job,
    create_spark_job,
    get_due_jobs,
    complete_job,
    get_unpaid_algo_jobs,
    mark_jobs_paid,
    create_job_payout,
    award_spark_job_xp,
    push_spark_arc19_upgrade,
    get_weekly_luck_leaders,
)

JOBS_CHANNEL_ID = int(os.environ["SPARK_JOBS_CHANNEL_ID"]) if os.environ.get("SPARK_JOBS_CHANNEL_ID") else None

# Same channel bot.py's HOLDER_CHANNEL points at (same default, independently
# read here rather than imported — importing from bot.py would be circular,
# since bot.py is the one that imports SparkJobsCog).
HOLDER_CHANNEL_ID = int(os.environ.get("HOLDER_CHANNEL_ID", "1314066280592052244"))

# Optional artwork for win embeds — set these once you have images (any hosted
# URL: Imgur, GitHub raw, IPFS gateway, etc.) and wins will pick them up on the
# next resolver pass, no redeploy needed beyond the env var.
ALGO_WIN_IMAGE_URL = os.environ.get("SPARK_JOB_ALGO_WIN_IMAGE_URL")
NFT_WIN_IMAGE_URL  = os.environ.get("SPARK_JOB_NFT_WIN_IMAGE_URL")

RESOLVER_INTERVAL_MINUTES = 5

# Weekly shoutout — checked daily at a fixed time, only actually posts on
# the target weekday. Rolling 7-day window underneath (see
# get_weekly_luck_leaders), so it doesn't matter which day it lands on.
WEEKLY_SHOUTOUT_TIME    = dtime(hour=17, minute=0, tzinfo=timezone.utc)
WEEKLY_SHOUTOUT_WEEKDAY = 0  # Monday (datetime.weekday(): Mon=0 ... Sun=6)

# ─────────────────────────────────────────────
# Odds / payout table (tier-weighted, same target as before:
# 6 Sparks ~25% chance of at least one ALGO hit, ~2% NFT hit per batch)
# ─────────────────────────────────────────────
ALGO_HIT_CHANCE  = {1: 0.040, 2: 0.047, 3: 0.055}
NFT_HIT_CHANCE   = {1: 0.0025, 2: 0.0034, 3: 0.0045}

# Zappese is funded by splitting the Spark Jobs budget: set
# SPARK_JOBS_PAYOUT_SCALE=0.5 on Railway when Zappese goes live, and every
# ALGO hit pays half as much (the odds stay the same). Unset = 1.0 = today's
# payouts, so merging this changes nothing until the variable is set.
def _payout_scale() -> float:
    try:
        scale = float(os.environ.get("SPARK_JOBS_PAYOUT_SCALE", "1.0"))
    except ValueError:
        return 1.0
    return min(max(scale, 0.0), 1.0)


PAYOUT_SCALE     = _payout_scale()
_BASE_RANGE      = {1: (0.1, 0.4), 2: (0.2, 0.7), 3: (0.3, 1.0)}
PAYOUT_RANGE     = {t: (lo * PAYOUT_SCALE, hi * PAYOUT_SCALE) for t, (lo, hi) in _BASE_RANGE.items()}
MAX_SHIFT_PAYOUT = 1.0 * PAYOUT_SCALE  # hard cap, ALGO

TIER_NAMES = {1: "Spark", 2: "Flare", 3: "Blaze"}

# Clock-in embeds get a color band per person, deterministically hashed from
# their Discord ID — same person always gets the same color across every
# post, so in a busy channel you can visually track "that's them again"
# without re-reading the mention every time.
CLOCK_IN_COLORS = [0x5865F2, 0x57F287, 0xFEE75C, 0xEB459E, 0xED4245, 0x1ABC9C, 0xE67E22, 0x9B59B6]


def _color_for_user(discord_user_id: str | None) -> int:
    if not discord_user_id:
        return CLOCK_IN_COLORS[0]
    return CLOCK_IN_COLORS[int(discord_user_id) % len(CLOCK_IN_COLORS)]

# ─────────────────────────────────────────────
# Jobs — flavor line banks
# ─────────────────────────────────────────────
JOBS = {
    "Electrical": {
        "clock_in": [
            "heads out to run cable for the day",
            "grabs a tool belt and heads for the junction box",
            "clocks in for a wiring job across town",
        ],
        "hit": [
            "hit a live wire, clocks out with {amt} ALGO",
            "found a fat severance bonus in the breaker panel, {amt} ALGO",
            "got hazard pay for the day — {amt} ALGO",
        ],
        "miss": [
            "rewired a breaker box, quiet shift",
            "spent the day untangling conduit, nothing to show",
            "flipped switches until sundown, no bonus this time",
        ],
    },
    "The Forge": {
        "clock_in": [
            "reports to the forge",
            "heads down to stoke the coals",
            "clocks in at the forge floor",
        ],
        "hit": [
            "pulls a glowing ingot worth {amt} ALGO",
            "strikes something valuable in the slag, {amt} ALGO",
            "the foreman slips them a bonus — {amt} ALGO",
        ],
        "miss": [
            "kept the coals hot, nothing to show",
            "hammered scrap all day, no luck",
            "quiet shift at the anvil",
        ],
    },
    "Fortune Table": {
        "clock_in": [
            "sits down at the fortune table",
            "pulls up a chair at the fortune table",
            "joins the game at the fortune table",
        ],
        "hit": [
            "calls the right card, walks with {amt} ALGO",
            "reads the table perfectly, cashes out {amt} ALGO",
            "the deck runs hot tonight — {amt} ALGO",
        ],
        "miss": [
            "the cards stayed quiet all shift",
            "folded early, nothing gained",
            "the table ran cold tonight",
        ],
    },
    "The Garden": {
        "clock_in": [
            "heads to tend the garden",
            "grabs a trowel and heads for the garden",
            "clocks in for a shift in the garden",
        ],
        "hit": [
            "digs up {amt} ALGO buried in the roots",
            "finds something shiny under the soil, {amt} ALGO",
            "the harvest pays out — {amt} ALGO",
        ],
        "miss": [
            "watered the garden, quiet day",
            "pulled weeds all afternoon, nothing buried today",
            "tended the rows, no luck digging",
        ],
    },
    "The Mainframe": {
        "clock_in": [
            "clocks into the mainframe",
            "jacks into the mainframe for the shift",
            "reports to the server room",
        ],
        "hit": [
            "finds an exploit worth {amt} ALGO",
            "cracks a stray wallet key, {amt} ALGO",
            "the exploit pays out clean — {amt} ALGO",
        ],
        "miss": [
            "chased a null pointer all shift, no luck",
            "patched firewalls all day, nothing found",
            "ran diagnostics all shift, quiet",
        ],
    },
    "Night Security": {
        "clock_in": [
            "takes the night security shift",
            "clocks in for the night watch",
            "heads out on night security",
        ],
        "hit": [
            "shakes down a shadow for {amt} ALGO",
            "catches something worth {amt} ALGO in the dark",
            "the night pays off — {amt} ALGO",
        ],
        "miss": [
            "patrolled all night, nothing moved",
            "walked the perimeter, quiet shift",
            "kept watch till dawn, no incidents",
        ],
    },
    "The Docks": {
        "clock_in": [
            "heads down to the docks for a loading shift",
            "clocks in on the docks",
            "reports for a shift hauling crates on the docks",
        ],
        "hit": [
            "finds a crate that was never on the manifest, {amt} ALGO",
            "a foreman slips them a cut off the top — {amt} ALGO",
            "pries open the wrong crate and gets very lucky, {amt} ALGO",
        ],
        "miss": [
            "hauled crates all shift, nothing but splinters",
            "watched the tide come in, quiet dock",
            "loaded the boat, nothing worth mentioning",
        ],
    },
    "The Vault": {
        "clock_in": [
            "pulls a shift guarding the vault",
            "clocks in at the vault door",
            "reports for vault duty",
        ],
        "hit": [
            "finds a miscounted drawer, pockets {amt} ALGO",
            "the vault audit comes up short in their favor — {amt} ALGO",
            "cracks the tumblers just to see, walks with {amt} ALGO",
        ],
        "miss": [
            "counted the same stack twice, nothing off",
            "stood by the door all shift, uneventful",
            "the vault stayed locked and boring",
        ],
    },
    "The Switchboard": {
        "clock_in": [
            "clocks in at the switchboard",
            "takes a shift routing calls at the switchboard",
            "reports to the switchboard room",
        ],
        "hit": [
            "patches through a call that pays out {amt} ALGO",
            "overhears a tip worth {amt} ALGO",
            "reroutes a stray signal into {amt} ALGO",
        ],
        "miss": [
            "routed calls all shift, nothing interesting",
            "static all night, no luck",
            "kept the lines open, quiet shift",
        ],
    },
    "The Greenhouse": {
        "clock_in": [
            "heads into the greenhouse for a shift",
            "clocks in among the glass and vines",
            "reports to the greenhouse",
        ],
        "hit": [
            "a rare bloom fetches {amt} ALGO",
            "finds a buyer waiting at the door, {amt} ALGO",
            "the greenhouse yields something special — {amt} ALGO",
        ],
        "miss": [
            "misted the leaves all shift, nothing bloomed",
            "pruned vines all day, no luck",
            "kept the glass clean, quiet shift",
        ],
    },
    "The Arcade": {
        "clock_in": [
            "clocks in running the arcade floor",
            "takes a shift at the arcade",
            "reports to the arcade counter",
        ],
        "hit": [
            "hits the jackpot machine for {amt} ALGO",
            "a high score pays out {amt} ALGO",
            "the token cashout runs hot — {amt} ALGO",
        ],
        "miss": [
            "restocked tokens all shift, nothing hit",
            "watched the machines blink, quiet floor",
            "swept up all night, no jackpot",
        ],
    },
    "The Scrapyard": {
        "clock_in": [
            "heads out to the scrapyard",
            "clocks in sorting scrap",
            "reports for a shift at the yard",
        ],
        "hit": [
            "finds something valuable buried in the pile, {amt} ALGO",
            "a scrap buyer overpays for a haul — {amt} ALGO",
            "strikes something worth salvaging, {amt} ALGO",
        ],
        "miss": [
            "sorted scrap all day, nothing but rust",
            "hauled metal all shift, no luck",
            "picked through the pile, quiet day",
        ],
    },
    "The Observatory": {
        "clock_in": [
            "clocks in at the observatory",
            "heads up to the observatory for a night shift",
            "reports for a shift at the observatory",
        ],
        "hit": [
            "spots something worth reporting, {amt} ALGO in finder's fee",
            "the telescope pays for itself tonight — {amt} ALGO",
            "logs a rare sighting, cashes out {amt} ALGO",
        ],
        "miss": [
            "logged stars all night, nothing unusual",
            "clouded over, quiet shift",
            "watched the sky all night, no luck",
        ],
    },
    "The Kitchen": {
        "clock_in": [
            "clocks in for a shift in the kitchen",
            "heads back to run the kitchen",
            "reports to the kitchen line",
        ],
        "hit": [
            "a big table tips {amt} ALGO",
            "the special sells out and the owner shares {amt} ALGO",
            "gets a fat tip from a regular, {amt} ALGO",
        ],
        "miss": [
            "worked the line all shift, standard tips",
            "burned through the rush, nothing extra",
            "kept the kitchen running, quiet night",
        ],
    },
    "The Print Shop": {
        "clock_in": [
            "clocks in at the print shop",
            "takes a shift running the presses",
            "reports to the print shop",
        ],
        "hit": [
            "a rush job pays out {amt} ALGO",
            "finds a smudged bill in their favor, {amt} ALGO",
            "the press run comes in over budget — {amt} ALGO",
        ],
        "miss": [
            "ran the presses all shift, standard pay",
            "reset the ink all day, nothing extra",
            "kept the pages moving, quiet shift",
        ],
    },
    "The Tannery": {
        "clock_in": [
            "heads out to the tannery",
            "clocks in at the tannery",
            "reports for a shift at the tannery",
        ],
        "hit": [
            "cures a hide worth {amt} ALGO",
            "a buyer overpays for the batch, {amt} ALGO",
            "finds a rare pelt in the pile, {amt} ALGO",
        ],
        "miss": [
            "worked the hides all shift, nothing special",
            "kept the vats running, quiet day",
            "cured leather all shift, no luck",
        ],
    },
    "The Mines": {
        "clock_in": [
            "heads down into the mines",
            "clocks in for a shift in the mines",
            "reports underground for the mines",
        ],
        "hit": [
            "strikes a vein worth {amt} ALGO",
            "pulls a rich ore cart, {amt} ALGO",
            "finds something glittering in the rock, {amt} ALGO",
        ],
        "miss": [
            "swung a pick all shift, nothing but stone",
            "hauled ore carts all day, no luck",
            "worked the tunnel, quiet shift",
        ],
    },
    "The Lighthouse": {
        "clock_in": [
            "heads out to the lighthouse",
            "clocks in keeping the lighthouse",
            "reports for a shift at the lighthouse",
        ],
        "hit": [
            "guides in a grateful trader for {amt} ALGO",
            "finds something washed up worth {amt} ALGO",
            "the keeper's cut pays out {amt} ALGO",
        ],
        "miss": [
            "kept the light burning, quiet shift",
            "watched the water all night, nothing washed up",
            "logged the ships passing, no luck",
        ],
    },
    "The Pit": {
        "clock_in": [
            "heads down to the pit",
            "clocks in working the pit",
            "reports for a shift at the pit",
        ],
        "hit": [
            "wins big on a side bet, {amt} ALGO",
            "the crowd pays out {amt} ALGO on a good call",
            "makes a killing running the book tonight — {amt} ALGO",
        ],
        "miss": [
            "worked the crowd all night, nothing extra",
            "ran the book, no big bets landed",
            "kept the pit running, quiet night",
        ],
    },
    "The Courier Run": {
        "clock_in": [
            "picks up a courier run",
            "clocks in for a delivery run",
            "heads out on a courier job",
        ],
        "hit": [
            "the client tips big on delivery, {amt} ALGO",
            "finds a shortcut and still gets paid full plus a bonus — {amt} ALGO",
            "delivers early, earns a rush bonus of {amt} ALGO",
        ],
        "miss": [
            "made the delivery on time, standard pay",
            "ran the route all shift, nothing extra",
            "delivered the package, quiet run",
        ],
    },
    "The Black Market": {
        "clock_in": [
            "slips into the black market for a shift",
            "clocks in at a black market stall",
            "reports to a back-alley stall",
        ],
        "hit": [
            "moves a shady deal for {amt} ALGO",
            "flips something rare for {amt} ALGO",
            "a deal goes better than expected — {amt} ALGO",
        ],
        "miss": [
            "worked the stall all night, no takers",
            "kept an eye out for trouble, quiet shift",
            "sat on inventory all night, no buyers",
        ],
    },
}

JOB_NAMES = list(JOBS.keys())

JOB_EMOJIS = {
    "Electrical":       "⚡",
    "The Forge":        "🔥",
    "Fortune Table":    "🎴",
    "The Garden":       "🌱",
    "The Mainframe":    "🖥️",
    "Night Security":   "🌙",
    "The Docks":        "🚢",
    "The Vault":        "🔐",
    "The Switchboard":  "☎️",
    "The Greenhouse":   "🌿",
    "The Arcade":       "🕹️",
    "The Scrapyard":    "♻️",
    "The Observatory":  "🔭",
    "The Kitchen":      "🍳",
    "The Print Shop":   "🖨️",
    "The Tannery":      "🧵",
    "The Mines":        "⛏️",
    "The Lighthouse":   "🗼",
    "The Pit":          "🥊",
    "The Courier Run":  "📦",
    "The Black Market": "🕶️",
}


def _chunk_lines(lines: list, limit: int = 1800) -> list:
    """
    Groups lines into chunks that stay under Discord's message content limit
    (2000 chars) — used anywhere a holder's Spark count could produce a
    message longer than that (clock-in lists, payday digests, summaries).

    Also hard-splits any INDIVIDUAL line that's longer than `limit` on its
    own (e.g. a single summary line joining many skipped entries) — without
    this, a lone oversized line would become its own chunk that still
    exceeds Discord's cap, since the running-length check below only fires
    when appending to a chunk that already has content in it.
    """
    chunks, current, length = [], [], 0
    for line in lines:
        if current and length + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current, length = [], 0

        if len(line) > limit:
            # This single line alone is too big — flush whatever's pending,
            # then hard-split the line itself into limit-sized pieces.
            if current:
                chunks.append("\n".join(current))
                current, length = [], 0
            for i in range(0, len(line), limit):
                chunks.append(line[i:i + limit])
            continue

        current.append(line)
        length += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


# Lucky Shifts — a small chance any ALGO hit doubles its payout. Rolled
# per-shift (not per-day like anything in the Office), which fits Jobs'
# high-frequency, no-cooldown rhythm — something to hope for on literally
# any given roll instead of a once-a-day event.
LUCKY_SHIFT_CHANCE     = 0.12
LUCKY_SHIFT_MULTIPLIER = 2.0

# Easter eggs — a rare miss instead turns up something quirky and
# worthless. Zero mechanics, zero payout, purely a "huh, neat" moment to
# break up the miss digest.
EASTER_EGG_CHANCE = 0.03
EASTER_EGG_LINES = [
    "found a suspiciously shiny bottle cap. Not ALGO, but hey.",
    "found a rubber duck wedged behind the machinery.",
    "found a note that just says 'good job' in someone else's handwriting.",
    "found half a sandwich. Still good, probably.",
    "found a single sock. The mystery deepens.",
    "found a mysterious key that doesn't fit anything nearby.",
    "found a coupon for 10% off somewhere that closed years ago.",
    "found a very confident spider. Left it alone.",
]


def _roll_hits(spark_tier: int) -> tuple[bool, bool, float | None]:
    """Roll ALGO + NFT independently, tier-weighted. Returns (algo_hit, nft_hit, amount)."""
    algo_hit = random.random() < ALGO_HIT_CHANCE.get(spark_tier, 0)
    nft_hit  = random.random() < NFT_HIT_CHANCE.get(spark_tier, 0)

    amount = None
    if algo_hit:
        lo, hi = PAYOUT_RANGE.get(spark_tier, (0.05, 0.12))
        amount = round(min(random.uniform(lo, hi), MAX_SHIFT_PAYOUT), 3)

    return algo_hit, nft_hit, amount


def _build_flavor_line(job: str, spark_name: str, algo_hit: bool, amount: float | None, nft_name: str | None) -> str:
    bank = JOBS[job]
    if nft_name:
        # NFT hit overrides the line regardless of whether ALGO also hit — but the
        # ALGO amount (if any) is still paid separately; this only changes the text.
        return f"**{spark_name}** stumbles onto something on the {job} shift and walks away with **{nft_name}**."
    if algo_hit:
        return f"**{spark_name}** " + random.choice(bank["hit"]).format(amt=amount)
    return f"**{spark_name}** " + random.choice(bank["miss"])


class SparkJobsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.resolver.start()
        self.weekly_shoutout.start()

    def cog_unload(self):
        self.resolver.cancel()
        self.weekly_shoutout.cancel()

    def _jobs_channel(self) -> discord.TextChannel | None:
        if not JOBS_CHANNEL_ID:
            return None
        return self.bot.get_channel(JOBS_CHANNEL_ID)

    # ──────────────────────────────────────────
    # /spark-job
    # ──────────────────────────────────────────
    @app_commands.command(name="spark-job", description="Send your Sparks to work for the day")
    async def spark_job(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        user_id = str(interaction.user.id)
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
            return

        result = await asyncio.to_thread(get_eligible_sparks_for_job, wallet)
        eligible, skipped = result["eligible"], result["skipped"]

        if not eligible and not skipped:
            await interaction.followup.send("You don't have any registered Sparks. Use `/spark-register` first.", ephemeral=True)
            return

        if not eligible:
            reasons = set(skipped.values())
            if reasons == {"already_working"}:
                msg = "All your Sparks are already on shift — check back later for payday."
            elif reasons == {"office_seat"}:
                msg = "All your Sparks are working the Office — check that channel instead."
            else:
                msg = "None of your Sparks are eligible to work right now."
            await interaction.followup.send(f"⏳ {msg}", ephemeral=True)
            return

        clock_in_lines = []
        for spark in eligible:
            job = random.choice(JOB_NAMES)
            display_name = spark.get("name") or spark["spark_type"].capitalize()
            emoji = JOB_EMOJIS.get(job, "🔧")
            line = f"{emoji} **{display_name}** " + random.choice(JOBS[job]["clock_in"])
            await asyncio.to_thread(create_spark_job, spark, job, line)
            clock_in_lines.append(line)

        channel = self._jobs_channel()
        if channel:
            bullet_lines = [f"• {l}" for l in clock_in_lines]
            chunks = _chunk_lines(bullet_lines)
            color = _color_for_user(user_id)
            ping  = f"🕐 <@{user_id}> sends **{len(eligible)}** Spark(s) to work:"

            for i, chunk in enumerate(chunks):
                embed = discord.Embed(description=chunk, color=color)
                # Ping/header stays as normal message content above the embed —
                # the colored embed card is what visually separates this batch
                # from whatever posted right before or after it.
                await channel.send(content=ping if i == 0 else None, embed=embed)

        summary_lines = [f"✅ Sent **{len(eligible)}** Spark(s) to work — back in 8 hours."]
        if skipped:
            summary_lines.append(f"\nSkipped ({len(skipped)}):")
            for asa, reason in skipped.items():
                readable = {
                    "wallet_transfer_cooldown": "recently transferred, on cooldown",
                    "already_working": "already on shift",
                    "office_seat": "promoted to the Office",
                }.get(reason, reason)
                summary_lines.append(f"  · ASA `{asa}` — {readable}")

        for chunk in _chunk_lines(summary_lines):
            await interaction.followup.send(chunk, ephemeral=True)

    # ──────────────────────────────────────────
    # Resolver — runs every few minutes, resolves due jobs, awards XP,
    # pays out, posts digest
    # ──────────────────────────────────────────
    @tasks.loop(minutes=RESOLVER_INTERVAL_MINUTES)
    async def resolver(self):
        try:
            due = await asyncio.to_thread(get_due_jobs)
            resolved = await self._resolve_and_settle(due)

            if resolved:
                await self._process_algo_payouts()
                await self._post_digest(resolved)

        except Exception as e:
            print(f"[spark_jobs] resolver error: {e}")

    @resolver.before_loop
    async def before_resolver(self):
        await self.bot.wait_until_ready()
        # Don't resolve the post-restart backlog the instant the bot connects.
        # Every deploy leaves due shifts waiting; resolving them at t=0 stacked
        # their payout / NFT-prize / wallet lookups on top of the other boot-time
        # work. Spark Office waits 150s, so wait a different 60s here and the two
        # resolvers never fire together.
        await asyncio.sleep(60)

    # ──────────────────────────────────────────
    # Weekly shoutout — luckiest Spark(s) over the trailing 7 days.
    # ──────────────────────────────────────────
    @tasks.loop(time=WEEKLY_SHOUTOUT_TIME)
    async def weekly_shoutout(self):
        try:
            if datetime.now(timezone.utc).weekday() != WEEKLY_SHOUTOUT_WEEKDAY:
                return
            leaders = await asyncio.to_thread(get_weekly_luck_leaders, 3)
            if not leaders:
                return

            medals = ["🥇", "🥈", "🥉"]
            lines = [
                f"{medals[i] if i < len(medals) else '🏅'} **{l['spark_name']}** "
                f"(<@{l['discord_user_id']}>) — {l['hits']} hits this week"
                if l.get("discord_user_id") else
                f"{medals[i] if i < len(medals) else '🏅'} **{l['spark_name']}** — {l['hits']} hits this week"
                for i, l in enumerate(leaders)
            ]
            embed = discord.Embed(
                title="🏆 Luckiest Sparks This Week",
                description="\n".join(lines),
                color=0xFFD700,
            )
            channel = self._jobs_channel()
            if channel:
                await channel.send(embed=embed)
        except Exception as e:
            print(f"[spark_jobs] weekly shoutout error: {e}")

    @weekly_shoutout.before_loop
    async def before_weekly_shoutout(self):
        await self.bot.wait_until_ready()

    async def _resolve_and_settle(self, rows: list) -> list:
        """
        Given 'working' spark_job_log rows, roll + resolve + award XP for
        each. Used by the scheduled resolver loop.

        NFT hits reuse the same pending-claim flow as Zone 5 drops
        (nft_rewards.award_nft_prize) — it picks a random NFT from whatever's
        actually in the reward wallet right now and writes a pending row to
        nft_prizes, keyed off the winner's discord_user_id (copied onto
        spark_job_log from spark_holdings at clock-in time, same field
        /spark-register keeps current). The winner then runs the same
        /claimnft they already know from Zone 5 once they've opted in —
        no separate send/retry logic needed here.
        """
        from nft_rewards import award_nft_prize

        resolved = []
        for row in rows:
            spark_name = row.get("spark_name") or row["spark_type"]
            algo_hit, nft_hit, amount = _roll_hits(row["spark_tier"])

            nft_asa, nft_name = None, None
            if nft_hit:
                prize = await award_nft_prize(
                    row.get("discord_user_id"), row["wallet"], source="spark_jobs"
                )
                if prize.get("success"):
                    nft_asa, nft_name = prize["asset_id"], prize["name"]
                # If the wallet's NFT inventory is empty, award_nft_prize
                # returns success=False and this just quietly doesn't award
                # an NFT — the ALGO roll (if any) still stands.

            outcome = "nft" if nft_asa else ("algo" if algo_hit else "miss")

            is_lucky = False
            if algo_hit and amount is not None and random.random() < LUCKY_SHIFT_CHANCE:
                is_lucky = True
                # _roll_hits already capped `amount` at MAX_SHIFT_PAYOUT, but
                # that cap was enforced before this multiplier — doubling
                # afterward could pay out up to 2x the documented hard cap.
                # Re-apply it here so MAX_SHIFT_PAYOUT actually holds for
                # every payout, lucky or not.
                amount = round(min(amount * LUCKY_SHIFT_MULTIPLIER, MAX_SHIFT_PAYOUT), 3)

            is_egg = False
            if outcome == "miss" and random.random() < EASTER_EGG_CHANCE:
                is_egg = True
                flavor_line = f"🥚 **{spark_name}** " + random.choice(EASTER_EGG_LINES)
            else:
                flavor_line = _build_flavor_line(row["job"], spark_name, algo_hit, amount, nft_name)
                if is_lucky:
                    flavor_line += " 🍀 **Lucky shift — payout doubled!**"
                if nft_name:
                    flavor_line += " Opt in to the ASA and run `/claimnft` to collect it!"

            await asyncio.to_thread(complete_job, row["id"], outcome, amount, nft_asa, flavor_line)

            # Flat XP for every completed shift, win or miss.
            xp_result = await asyncio.to_thread(award_spark_job_xp, row["spark_asa"])
            if xp_result.get("upgraded"):
                await asyncio.to_thread(
                    push_spark_arc19_upgrade, row["spark_asa"], xp_result["spark_type"], xp_result["tier_after"]
                )
                await self._post_tier_upgrade(row, xp_result)

            resolved.append({
                **row, "outcome": outcome, "amount": amount, "nft_asa": nft_asa,
                "flavor_line": flavor_line, "is_lucky": is_lucky, "is_egg": is_egg,
            })

        return resolved

    async def _post_tier_upgrade(self, row: dict, xp_result: dict):
        """Public announcement in the holder channel when a Spark tiers up from Jobs XP (mirrors Clash's tier-up announcement)."""
        channel = self.bot.get_channel(HOLDER_CHANNEL_ID)
        if not channel or not row.get("discord_user_id"):
            return

        new_tier   = xp_result["tier_after"]
        tier_name  = TIER_NAMES.get(new_tier, f"T{new_tier}")
        spark_name = row.get("spark_name") or row["spark_type"]

        await channel.send(
            f"🌟 **SPARK UPGRADE!** <@{row['discord_user_id']}>'s "
            f"**{spark_name}** has evolved to **T{new_tier} {tier_name}** working a Spark Jobs shift! "
            f"({xp_result['new_xp']} XP total)"
        )


    async def _process_algo_payouts(self):
        """
        Group unpaid ALGO-hit rows by wallet, send ONE real on-chain ALGO
        payment per wallet straight from the bot's reward wallet to the
        holder's Algorand address — same mechanism as GP/Clash payouts,
        not a Supabase balance field. `wallet` here is the address stored
        on spark_holdings (the same address /link records).
        """
        from algo_layer import _send_algo
        from algo_quota_guard import is_quota_blocked

        if await asyncio.to_thread(is_quota_blocked):
            print("[spark_jobs] Skipping ALGO payout pass — quota block active.")
            return

        unpaid = await asyncio.to_thread(get_unpaid_algo_jobs)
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
                txid = await asyncio.to_thread(_send_algo, wallet, micro, f"sparkjobs:payout:{wallet[:8]}")
                await asyncio.to_thread(mark_jobs_paid, job_ids)
                await asyncio.to_thread(create_job_payout, wallet, total, len(rows), job_ids, txid)
                print(f"[spark_jobs] Paid {total} ALGO to {wallet[:8]}... ({len(rows)} shifts) txid={txid}")
            except Exception as e:
                print(f"[spark_jobs] ALGO payout failed for {wallet}: {e} — will retry next pass")

    async def _post_digest(self, resolved: list):
        channel = self._jobs_channel()
        if not channel:
            return

        misses = [r for r in resolved if r["outcome"] == "miss"]
        wins   = [r for r in resolved if r["outcome"] in ("algo", "nft")]

        # Wins get their own embed each, posted first — rare enough that they
        # deserve a real ping and some visual weight instead of blending into
        # the miss list below.
        for r in wins:
            await self._post_win_embed(r)

        # Multi-hit celebration — only possible in Jobs, since Office never
        # resolves more than one shift per seat per day. If the same wallet
        # landed 2+ hits in this exact pass, call that out on top of the
        # individual win embeds above.
        wins_by_wallet: dict[str, list] = {}
        for r in wins:
            wins_by_wallet.setdefault(r["wallet"], []).append(r)
        for wallet, rows in wins_by_wallet.items():
            if len(rows) >= 2:
                await self._post_multi_hit_celebration(rows)

        # Misses stay quiet — no ping, no fanfare, this is most of what
        # happens on any given pass. But grouped by owner into the same
        # colored-card treatment clock-ins get, instead of one giant plain
        # list mixing everyone's Sparks together — that's what actually made
        # this hard to read, more than any single line's lack of color.
        if misses:
            no_ping = discord.AllowedMentions(users=False)
            by_owner: dict[str | None, list] = {}
            for r in misses:
                by_owner.setdefault(r.get("discord_user_id"), []).append(r)

            for owner_id, rows in by_owner.items():
                lines = []
                for r in rows:
                    if r.get("is_egg"):
                        lines.append(r["flavor_line"])  # already carries its own 🥚 prefix
                    else:
                        job_emoji = JOB_EMOJIS.get(r["job"], "🔧")
                        lines.append(f"💤 {job_emoji} {r['flavor_line']}")

                color = _color_for_user(owner_id)
                for chunk in _chunk_lines(lines):
                    embed = discord.Embed(description=chunk, color=color)
                    content = f"<@{owner_id}>" if owner_id else None
                    await channel.send(content=content, embed=embed, allowed_mentions=no_ping)

    async def _post_multi_hit_celebration(self, rows: list):
        channel = self._jobs_channel()
        if not channel:
            return
        discord_id = rows[0].get("discord_user_id")
        names = ", ".join(f"**{r.get('spark_name') or r['spark_type']}**" for r in rows)
        total_algo = round(sum(r["amount"] for r in rows if r.get("amount")), 3)
        extra = f" — {total_algo} ALGO combined" if total_algo else ""
        embed = discord.Embed(
            title="🎊 Multi-Hit Day!",
            description=f"{names} all hit in the same batch{extra}!",
            color=0xFF66CC,
        )
        content = f"<@{discord_id}>" if discord_id else None
        await channel.send(content=content, embed=embed)

    async def _post_win_embed(self, r: dict):
        channel = self._jobs_channel()
        if not channel:
            return

        job_emoji = JOB_EMOJIS.get(r["job"], "🔧")
        spark_name = r.get("spark_name") or r["spark_type"]

        if r["outcome"] == "nft":
            embed = discord.Embed(
                title=f"🎁 NFT DROP — {spark_name}",
                description=r["flavor_line"],
                color=0xB833FF,
            )
            if NFT_WIN_IMAGE_URL:
                embed.set_image(url=NFT_WIN_IMAGE_URL)
        elif r.get("is_lucky"):
            embed = discord.Embed(
                title=f"🍀 LUCKY HIT (DOUBLED!) — {spark_name}",
                description=r["flavor_line"],
                color=0x2ECC71,
            )
            if ALGO_WIN_IMAGE_URL:
                embed.set_image(url=ALGO_WIN_IMAGE_URL)
        else:
            embed = discord.Embed(
                title=f"💰 ALGO HIT — {spark_name}",
                description=r["flavor_line"],
                color=0xFFD700,
            )
            if ALGO_WIN_IMAGE_URL:
                embed.set_image(url=ALGO_WIN_IMAGE_URL)

        embed.set_footer(text=f"{job_emoji} {r['job']} shift · Spark Jobs")

        content = f"<@{r['discord_user_id']}>" if r.get("discord_user_id") else None
        await channel.send(content=content, embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(SparkJobsCog(bot))
