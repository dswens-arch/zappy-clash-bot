# -*- coding: utf-8 -*-
"""
bot.py
------
Zappy Clash Discord bot - main entry point.

Commands:
  /link     - Connect your Algorand wallet
  /clash    - Register for the current bracket
  /stats    - View your Zappy's stats
  /rank     - View your CP and rank
  /top      - Leaderboard
  /streak   - View your daily streak

Scheduled sessions:
  9:00 AM Central - Morning Bracket
  7:00 PM Central - Night Bracket

Setup:
  1. Copy .env.example to .env and fill in your keys
  2. Run: pip install -r requirements.txt
  3. Run: python bot.py
"""

import os
import random
import asyncio
import discord
from discord.ext import commands, tasks
from discord import app_commands
from datetime import datetime, timezone, time as dtime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from clash_auction import setup_auction_commands, auction_checker
import grand_prix_cog
from grand_prix_cog import GrandPrixCog
from spark_admin import SparkAdminCog
from spark_jobs  import SparkJobsCog
from spark_office import SparkOfficeCog
from voltball_cog import VoltballCog
from voltball_reminders import VoltballRemindersCog
from voltball_practice import VoltballPracticeCog
from market_sync import MarketSyncCog

# Count every request to AlgoNode/Nodely by caller (diagnostic; see algo_call_audit.py)
import algo_call_audit
algo_call_audit.install()

# Our modules
from algorand_lookup import link_wallet as verify_wallet, fetch_zappy_traits
from clash_flex_card  import render_flex_card
from clash_flex_blurb import build_flex_blurb
from battle_engine   import build_fighter, resolve_battle
from token_rewards   import award_win_tokens, award_streak_tokens
from expedition_engine import (
    start_run, get_run, end_run, advance_beat, check_nft_drop,
    build_scene_embed, build_outcome_embed, build_run_complete_embed,
    ExpeditionView, ZoneSelectView, ZappySelectView, get_collection_bonus,
    # Zone 5 Apex Summit mechanics
    advance_momentum_beat, start_encounter, advance_encounter_round,
    advance_resource_beat, advance_press_luck,
    MomentumView, EncounterView, ResourceView, PressLuckView,
    build_momentum_scene_embed, build_encounter_intro_embed,
    build_encounter_round_embed, build_resource_bet_embed, build_press_luck_embed,
)
from expedition_events import ZONES, get_eligible_zones, get_highest_zone
from nft_rewards       import award_nft_prize, claim_nft_prize
from buddy_rewards     import check_buddy_drop, award_buddy, claim_buddy
from clash_chaos_modifiers import apply_all_modifiers, freaky_friday_reveal
from clash_entry_card import render_entry_card
from clash_winner_card import render_winner_card
from recap_generator import generate_champion_recap
from database        import (
    link_wallet as db_link_wallet,
    get_wallet,
    register_for_bracket,
    get_bracket_entries,
    is_registered,
    close_registration,
    save_battle_result,
    award_cp, get_leaderboard, get_player_rank,
    update_streak, get_streak,
    seed_bracket,
    get_zappy_record,
    CP_WIN, CP_LOSS, CP_UPSET_BONUS, CP_BRACKET_WIN,
)

# ---------------------------------------------
# Config
# ---------------------------------------------
load_dotenv()
BOT_TOKEN       = os.environ["DISCORD_BOT_TOKEN"]
GUILD_ID        = int(os.environ["DISCORD_GUILD_ID"])
CLASH_CHANNEL      = int(os.environ["CLASH_CHANNEL_ID"])    # #zappy-clash channel ID
ANNOUNCE_CHANNEL   = int(os.environ.get("ANNOUNCE_CHANNEL_ID", CLASH_CHANNEL))
ADMIN_NOTIFY_ID    = int(os.environ["ADMIN_NOTIFY_USER_ID"]) if os.environ.get("ADMIN_NOTIFY_USER_ID") else None  # e.g. dano's Discord user ID
EXPEDITION_CHANNEL = int(os.environ["EXPEDITION_CHANNEL_ID"]) if os.environ.get("EXPEDITION_CHANNEL_ID") else None   # Optional - if not set, works anywhere
APEX_TEST_CHANNEL  = int(os.environ["APEX_TEST_CHANNEL_ID"])  if os.environ.get("APEX_TEST_CHANNEL_ID")  else None   # Optional - test channel for /expedition_test
HOLDER_CHANNEL     = int(os.environ.get("HOLDER_CHANNEL_ID", "1314066280592052244"))  # All NFT win claim announcements (buddy/clash/zone5/spark jobs)
PROMOTION_CHANNEL  = int(os.environ["PROMOTION_CHANNEL_ID"]) if os.environ.get("PROMOTION_CHANNEL_ID") else None  # Office seatings/demotions/duels

# Session timing -- wall-clock time in US Central (America/Chicago), so the
# sessions stay at 9 AM / 7 PM through daylight saving changes. (They used to
# be fixed UTC hours, which drifted an hour earlier in local time each fall.)
SESSION_TZ      = ZoneInfo("America/Chicago")

MORNING_OPEN    = dtime( 9,  0)
MORNING_CLOSE   = dtime( 9, 30)   # 30 min registration window
MORNING_RESOLVE = dtime( 9, 35)

EVENING_OPEN    = dtime(19,  0)
EVENING_CLOSE   = dtime(19, 30)
EVENING_RESOLVE = dtime(19, 35)

# ---------------------------------------------
# Bot setup
# ---------------------------------------------
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

# NOTE: _ipfs_url() (rewrote any IPFS URL to the AlgoNode Pera gateway)
# was removed once every image_url in zappy_collection.py / algorand_lookup.py
# was migrated to self-hosted GitHub-raw URLs (see sync-zappy-images.yml).
# Nothing here points at a raw IPFS CID anymore, so the rewrite is dead
# weight -- and AlgoNode's IPFS gateway also counted against the same
# daily quota as payouts/wallet lookups, so removing it is a real win,
# not just cleanup.

bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# ─────────────────────────────────────────────
# Discord Role IDs
# ─────────────────────────────────────────────
ROLE_ON_A_ROLL      = 1487259866031456356   # 3 day streak
ROLE_CHARGED_UP     = 1487260106721857698   # 7 day streak
ROLE_VETERAN_ZAPPY  = 1487260202368499853   # 14 day streak
ROLE_HALL_OF_FAME   = 1487260318852710551   # 30 day streak
ROLE_CLASH_CHAMPION = 1487260496951509114   # current bracket winner
ROLE_CP_1000        = 1487260807371690114   # 1,000 CP milestone
ROLE_CP_5000        = 1487260907615551729   # 5,000 CP milestone
ROLE_CP_10000       = 1487261099685445702   # 10,000 CP milestone
ROLE_BUDDY_FINDER   = 1487261184565448886   # found a Zappy buddy
ROLE_SPARK_HOLDER    = 1524584464229863695  # 1-5 Sparks
ROLE_SPARK_FAMILY    = 1524584686163197952  # 6+ Sparks

# Spark ownership roles in order — only highest is kept
SPARK_ROLES = [
    (1, ROLE_SPARK_HOLDER),
    (6, ROLE_SPARK_FAMILY),
]

# Streak roles in order — only highest is kept
STREAK_ROLES = [
    (3,  ROLE_ON_A_ROLL),
    (7,  ROLE_CHARGED_UP),
    (14, ROLE_VETERAN_ZAPPY),
    (30, ROLE_HALL_OF_FAME),
]

# CP milestone roles in order
CP_ROLES = [
    (1000,  ROLE_CP_1000),
    (5000,  ROLE_CP_5000),
    (10000, ROLE_CP_10000),
]

# When a wallet's ZAPP balance can't be verified (Algorand quota block / indexer down) and
# nothing trustworthy is cached, let the player in anyway. The entry fee is deducted from
# the run's rewards regardless, so this can't be used to avoid paying it. Set False to
# block Zones 2-5 instead whenever the balance is unknowable.
EXPEDITION_FAIL_OPEN = True

# Expedition entry fees by zone (Zone 1 is free)
EXPEDITION_FEES = {
    1: 0,
    2: 100,
    3: 250,
    4: 500,
    5: 1000,
}



def check_clash_channel(interaction: discord.Interaction) -> bool:
    """Returns True if the interaction is in the clash channel."""
    return interaction.channel_id == CLASH_CHANNEL


def check_holder_channel(interaction: discord.Interaction) -> bool:
    """Returns True if the interaction is in the holder channel."""
    return interaction.channel_id == HOLDER_CHANNEL


def check_expedition_channel(interaction: discord.Interaction) -> bool:
    """Returns True if expedition channel is set and matches, or if no channel is set (works anywhere)."""
    if EXPEDITION_CHANNEL is None:
        return True
    return interaction.channel_id == EXPEDITION_CHANNEL

# Track active bracket state
active_bracket_id: str | None = None
registration_open: bool = False

# Tracks the posted entry-card message per (discord_user_id, bracket_id), so a
# re-entry (switching Zappy/Spark) can delete the old card before posting the
# new one. Cleared when registration closes for a bracket.
_entry_card_messages: dict[tuple[str, str], discord.Message] = {}


# ---------------------------------------------
# Helper: get current bracket ID
# ---------------------------------------------
def get_bracket_id(session: str) -> str:
    today = datetime.now(timezone.utc).date().isoformat()
    return f"{session}_{today}"


# ---------------------------------------------
# SHARED UI: Zappy dropdown picker
# ---------------------------------------------
# Used by /stats, /clash, and /expedition ("see more") to let a player pick
# a Zappy from a dropdown instead of typing an ASA number. Discord selects
# cap out at 25 options, so this paginates automatically for bigger wallets,
# and optionally offers a manual ASA-entry modal as a fallback / for looking
# up a Zappy that isn't in the list at all.

def _zappy_option_desc(z: dict) -> str:
    """Build the short stat line shown under each dropdown option."""
    stats = z.get("stats") or {}
    if stats:
        return f"VLT {stats.get('VLT','?')} · INS {stats.get('INS','?')} · SPK {stats.get('SPK','?')}"
    return f"ASA {z.get('asset_id', '?')}"


class ManualAsaModal(discord.ui.Modal, title="Enter a Zappy's ASA Number"):
    asa_field = discord.ui.TextInput(
        label="ASA ID",
        placeholder="e.g. 12345678",
        min_length=1,
        max_length=20,
        required=True,
    )

    def __init__(self, on_submit_id):
        super().__init__()
        self._on_submit_id = on_submit_id

    async def on_submit(self, interaction: discord.Interaction):
        raw = self.asa_field.value.strip()
        if not raw.isdigit():
            await interaction.response.send_message(
                "❌ That doesn't look like a valid ASA ID — numbers only.", ephemeral=True
            )
            return
        await self._on_submit_id(interaction, int(raw))


class ZappyDropdownView(discord.ui.View):
    """
    Generic dropdown Zappy picker.
    - zappies: list of dicts with at least 'asset_id' and 'name' (and ideally 'stats')
    - on_pick(interaction, asset_id): called once a Zappy is chosen from the dropdown
    - on_manual(interaction, asset_id): called when a manually-typed ASA is submitted
      (defaults to on_pick if not provided). Pass allow_manual=False to hide the button.
    """
    PAGE_SIZE = 25

    def __init__(self, zappies: list, on_pick, *, on_manual=None,
                 allow_manual=True, placeholder="Choose a Zappy...", timeout=120):
        super().__init__(timeout=timeout)
        self.zappies     = zappies
        self.on_pick     = on_pick
        self.on_manual   = on_manual or on_pick
        self.allow_manual = allow_manual
        self.placeholder = placeholder
        self.page        = 0
        self.total_pages = max(1, (len(zappies) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.resolved    = False
        self._render()

    def _render(self):
        self.clear_items()
        start = self.page * self.PAGE_SIZE
        page_zappies = self.zappies[start:start + self.PAGE_SIZE]

        options = []
        for z in page_zappies:
            name = z.get("name", z.get("unit_name", f"ASA {z['asset_id']}"))
            options.append(discord.SelectOption(
                label=str(name)[:100],
                description=_zappy_option_desc(z)[:100],
                value=str(z["asset_id"]),
            ))

        label = self.placeholder
        if self.total_pages > 1:
            label = f"{self.placeholder} (page {self.page + 1}/{self.total_pages})"

        select = discord.ui.Select(placeholder=label[:150], options=options, row=0)
        select.callback = self._select_callback
        self.add_item(select)

        if self.total_pages > 1:
            if self.page > 0:
                prev_btn = discord.ui.Button(label="◀ Prev", style=discord.ButtonStyle.secondary, row=1)
                prev_btn.callback = self._prev
                self.add_item(prev_btn)
            if self.page < self.total_pages - 1:
                next_btn = discord.ui.Button(label="Next ▶", style=discord.ButtonStyle.secondary, row=1)
                next_btn.callback = self._next
                self.add_item(next_btn)

        if self.allow_manual:
            manual_btn = discord.ui.Button(label="🔍 Enter ASA number", style=discord.ButtonStyle.secondary, row=2)
            manual_btn.callback = self._manual_button
            self.add_item(manual_btn)

    async def _select_callback(self, interaction: discord.Interaction):
        if self.resolved:
            await interaction.response.send_message("Already picked!", ephemeral=True)
            return
        asset_id = int(interaction.data["values"][0])
        self.resolved = True
        for item in self.children:
            item.disabled = True
        try:
            await interaction.response.defer(ephemeral=True)
        except discord.errors.NotFound:
            return
        await self.on_pick(interaction, asset_id)

    async def _prev(self, interaction: discord.Interaction):
        self.page -= 1
        self._render()
        await interaction.response.edit_message(view=self)

    async def _next(self, interaction: discord.Interaction):
        self.page += 1
        self._render()
        await interaction.response.edit_message(view=self)

    async def _manual_button(self, interaction: discord.Interaction):
        if self.resolved:
            await interaction.response.send_message("Already picked!", ephemeral=True)
            return

        async def _handle(modal_inter: discord.Interaction, asset_id: int):
            if self.resolved:
                await modal_inter.response.send_message("Already picked!", ephemeral=True)
                return
            self.resolved = True
            for item in self.children:
                item.disabled = True
            try:
                await modal_inter.response.defer(ephemeral=True)
            except discord.errors.NotFound:
                return
            await self.on_manual(modal_inter, asset_id)

        await interaction.response.send_modal(ManualAsaModal(_handle))


# ---------------------------------------------
# SLASH COMMANDS
# ---------------------------------------------

@tree.command(name="link", description="Connect your Algorand wallet to play Zappy Clash")
@app_commands.describe(wallet="Your Algorand wallet address (starts with A-Z)")
async def cmd_link(interaction: discord.Interaction, wallet: str):
    """Link a wallet and verify Zappy ownership."""
    await interaction.response.defer(ephemeral=True)

    user_id = str(interaction.user.id)

    # Basic address validation
    if len(wallet) != 58 or not wallet.isupper():
        await interaction.followup.send(
            "❌ That doesn't look like a valid Algorand address. "
            "It should be 58 uppercase characters.",
            ephemeral=True
        )
        return

    # Clear cache (both local and Supabase-backed layers) so /link always
    # does a fresh on-chain check
    from algorand_lookup import clear_wallet_cache
    clear_wallet_cache(wallet)

    # Verify wallet on-chain
    await interaction.followup.send("🔍 Checking your wallet on Algorand...", ephemeral=True)
    result = await verify_wallet(user_id, wallet)

    if result.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {result['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not result["owns"]:
        await interaction.followup.send(
            "❌ No Zappies found in that wallet. Make sure you're using the wallet "
            "that holds your Zappy ASA.",
            ephemeral=True
        )
        return

    # Save to database
    db_link_wallet(user_id, wallet)

    # Build response
    zappies   = result["zappies"]
    heroes    = result["heroes"]
    collabs   = result["collabs"]

    lines = [f"✅ Wallet linked! Found **{len(zappies)} Zappy/Zappies**"]
    if heroes:
        lines.append(f"🦸 **{len(heroes)} Hero(es):** {', '.join(h['hero_type'] for h in heroes)}")
    if collabs:
        lines.append(f"🐱 **Collab token detected:** ShittyKitties crossover!")

    lines.append("")
    lines.append("Use `/clash` when registration opens to enter the next bracket.")
    lines.append("Use `/stats` to preview your Zappy's battle stats.")

    await interaction.followup.send("\n".join(lines), ephemeral=True)


@tree.command(name="clash", description="Enter your Zappy into the current bracket")
async def cmd_clash(interaction: discord.Interaction):
    """Register for the active bracket — shows top 5 Zappies as buttons."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    try:
        await interaction.response.defer(ephemeral=True)
    except discord.errors.NotFound:
        return  # Interaction expired — user can try again

    user_id = str(interaction.user.id)

    # Check registration is open
    if not registration_open or not active_bracket_id:
        await interaction.followup.send(
            "⏳ Registration isn't open right now. Watch for the announcement in "
            f"<#{CLASH_CHANNEL}> when the next bracket opens!",
            ephemeral=True
        )
        return

    # Check wallet is linked
    wallet = await asyncio.to_thread(get_wallet, user_id)
    if not wallet:
        await interaction.followup.send(
            "❌ You haven't linked your wallet yet. Use `/link` first!",
            ephemeral=True
        )
        return

    # Check if already registered — this is now informational, not a block:
    # re-running /clash swaps the entry (new Zappy and/or new Spark) instead
    # of being rejected, as long as registration is still open.
    is_reentry = await asyncio.to_thread(is_registered, user_id, active_bracket_id)

    # Verify ownership — verify_wallet caches internally (local + Supabase),
    # so this either returns instantly from cache or does one live check.
    from algorand_lookup import HERO_ASSET_IDS, COLLAB_ASSET_IDS
    from stats_engine import calculate_stats, get_hero_stats, get_collab_stats
    from zappy_collection import ZAPPY_COLLECTION
    await interaction.followup.send("⚡ Verifying your Zappies...", ephemeral=True)
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send(
            "❌ No Zappies found in your linked wallet. "
            "Use `/link` to update your wallet address.",
            ephemeral=True
        )
        return

    all_assets = (
        ownership["zappies"] +
        [{"asset_id": h["asset_id"], "unit_name": h["hero_type"]} for h in ownership["heroes"]] +
        [{"asset_id": c["asset_id"], "unit_name": "ShittyKitties"} for c in ownership["collabs"]]
    )

    # Score each Zappy by total stats (VLT+INS+SPK) to rank them
    scored = []
    for z in all_assets:
        asset_id = z["asset_id"]

        # Skip if on champion cooldown
        cooldown = await asyncio.to_thread(check_champion_cooldown, asset_id)
        if cooldown["on_cooldown"]:
            continue

        if asset_id in HERO_ASSET_IDS:
            hero_type = HERO_ASSET_IDS[asset_id]
            data = get_hero_stats(hero_type)
            if data:
                from algorand_lookup import HERO_IMAGES
                scored.append({
                    "asset_id":  asset_id,
                    "name":      f"Hero — {hero_type}",
                    "stats":     data,
                    "score":     data["VLT"] + data["INS"] + data["SPK"],
                    "image_url": HERO_IMAGES.get(hero_type, ""),
                })
        elif asset_id in COLLAB_ASSET_IDS:
            collab_type = COLLAB_ASSET_IDS[asset_id]
            data = get_collab_stats(collab_type)
            if data:
                from algorand_lookup import COLLAB_IMAGES
                scored.append({
                    "asset_id":  asset_id,
                    "name":      collab_type,
                    "stats":     data,
                    "score":     data["VLT"] + data["INS"] + data["SPK"],
                    "image_url": COLLAB_IMAGES.get(collab_type, ""),
                })
        else:
            entry = ZAPPY_COLLECTION.get(asset_id)
            if entry:
                traits = {
                    "background": entry.get("background",""),
                    "body":       entry.get("body",""),
                    "earring":    entry.get("earring","None"),
                    "eyes":       entry.get("eyes",""),
                    "eyewear":    entry.get("eyewear","None"),
                    "head":       entry.get("head",""),
                    "mouth":      entry.get("mouth",""),
                    "skin":       entry.get("skin",""),
                }
                stats = calculate_stats(traits)
                scored.append({
                    "asset_id":  asset_id,
                    "name":      entry.get("name", f"Zappy #{asset_id}"),
                    "stats":     stats,
                    "score":     stats["VLT"] + stats["INS"] + stats["SPK"],
                    "image_url": entry.get("image_url",""),
                })

    if not scored:
        await interaction.followup.send(
            "❌ No eligible Zappies found (they may all be on cooldown or not in collection).",
            ephemeral=True
        )
        return

    # Rank all eligible Zappies (dropdown shows all of them, not just a top 5)
    ranked_all = sorted(scored, key=lambda x: x["score"], reverse=True)

    embed = discord.Embed(
        title="⚡ Choose your Zappy for the Clash!",
        description=(
            f"You have **{len(ranked_all)}** eligible Zappy(ies). "
            "Pick one from the dropdown below to enter the bracket."
        ),
        color=0xF5E642,
    )

    # Build a lookup dict of all eligible asset_ids for ASA manual entry validation
    scored_ids = {z["asset_id"]: z for z in scored}

    # ── Shared registration helper (used by both pick paths) ──────────────────
    async def _do_register(inter: discord.Interaction, zappy: dict):
        """Register a zappy and send confirmation."""
        asset_id = zappy["asset_id"]
        stats    = zappy["stats"]
        name     = zappy["name"]

        # ── Check for Sparks in wallet ────────────────────────────────────────
        from database import get_sparks_for_wallet
        sparks = await asyncio.to_thread(get_sparks_for_wallet, wallet)

        if sparks:
            # Show Spark selection UI
            spark_embed = discord.Embed(
                title="🌟 Equip a Spark companion?",
                description=(
                    f"**{name}** is ready for battle.\n\n"
                    "You have Sparks available. Equip one to gain a battle ability, or skip to enter without one."
                ),
                color=0xA855F7,
            )

            PAGE_SIZE = 6  # most holders have 6 or fewer — this is the common case, not the paginated one

            class SparkSelectView(discord.ui.View):
                def __init__(self):
                    super().__init__(timeout=60)
                    self.chosen_spark = None
                    self.resolved     = False
                    self.page         = 0
                    self.total_pages  = (len(sparks) + PAGE_SIZE - 1) // PAGE_SIZE
                    self._render()

                def _render(self):
                    self.clear_items()
                    start = self.page * PAGE_SIZE
                    page_sparks = sparks[start:start + PAGE_SIZE]

                    # Up to 6 Spark buttons — 4 on row 0, 2 on row 1, matching the
                    # common case exactly (most holders never see a second page).
                    for i, s in enumerate(page_sparks):
                        btn = discord.ui.Button(
                            label=f"{s['name'] or s['spark_type'].capitalize()} T{s['tier']}"[:80],
                            style=discord.ButtonStyle.primary,
                            custom_id=str(s["asset_id"]),
                            row=i // 4,
                        )
                        btn.callback = self._make_callback(s)
                        self.add_item(btn)

                    # Prev/Next only appear at all if there's more than one page —
                    # for the 6-or-fewer majority these never show up.
                    if self.total_pages > 1:
                        if self.page > 0:
                            prev_btn = discord.ui.Button(label="◀ Prev", style=discord.ButtonStyle.secondary, row=1)
                            prev_btn.callback = self._prev
                            self.add_item(prev_btn)
                        if self.page < self.total_pages - 1:
                            next_btn = discord.ui.Button(label="Next ▶", style=discord.ButtonStyle.secondary, row=1)
                            next_btn.callback = self._next
                            self.add_item(next_btn)

                    # Skip button — own row at the bottom
                    skip_btn = discord.ui.Button(
                        label="⚡ No Spark", style=discord.ButtonStyle.secondary, row=2
                    )
                    skip_btn.callback = self._skip
                    self.add_item(skip_btn)

                def _make_callback(self, spark_data):
                    async def callback(inter: discord.Interaction):
                        if self.resolved:
                            await inter.response.send_message("Already selected!", ephemeral=True)
                            return
                        try:
                            await inter.response.defer(ephemeral=True)
                        except discord.errors.NotFound:
                            return
                        self.resolved     = True
                        self.chosen_spark = spark_data
                        for item in self.children:
                            item.disabled = True
                        await _finalize_register(inter, zappy, spark_data)
                    return callback

                async def _next(self, inter: discord.Interaction):
                    self.page += 1
                    self._render()
                    await inter.response.edit_message(view=self)

                async def _prev(self, inter: discord.Interaction):
                    self.page -= 1
                    self._render()
                    await inter.response.edit_message(view=self)

                async def _skip(self, inter: discord.Interaction):
                    if self.resolved:
                        await inter.response.send_message("Already selected!", ephemeral=True)
                        return
                    try:
                        await inter.response.defer(ephemeral=True)
                    except discord.errors.NotFound:
                        return
                    self.resolved = True
                    for item in self.children:
                        item.disabled = True
                    await _finalize_register(inter, zappy, None)

            await inter.followup.send(embed=spark_embed, view=SparkSelectView(), ephemeral=True)
        else:
            # No Sparks — register directly
            await _finalize_register(inter, zappy, None)

    async def _finalize_register(inter: discord.Interaction, zappy: dict, spark: dict | None):
        """Complete registration with optional Spark."""
        asset_id = zappy["asset_id"]
        stats    = zappy["stats"]
        name     = zappy["name"]

        # Store spark choice alongside bracket entry
        spark_asa  = spark["asset_id"]  if spark else None
        spark_type = spark["spark_type"] if spark else None
        spark_tier = spark["tier"]       if spark else 0

        await asyncio.to_thread(
            register_for_bracket, user_id, asset_id, active_bracket_id,
            spark_asa=spark_asa, spark_type=spark_type, spark_tier=spark_tier
        )

        confirm = discord.Embed(
            title=f"✅ {name} is in the bracket!" if not is_reentry else f"🔁 Entry updated — now {name}!",
            description=f"⚡ VLT {stats.get('VLT','?')} · 🛡️ INS {stats.get('INS','?')} · 🎲 SPK {stats.get('SPK','?')}",
            color=0xF5E642,
        )
        if spark:
            confirm.add_field(
                name=f"🌟 Spark Equipped",
                value=f"**{spark['spark_type'].capitalize()}** T{spark['tier']} — ability ready for battle.",
                inline=False,
            )
        if stats.get("combo"):
            confirm.add_field(name="Combo", value=stats["combo"], inline=False)
        for ab in stats.get("abilities", []) or []:
            if isinstance(ab, dict):
                confirm.add_field(name=f"⚡ {ab.get('name','Ability')}", value=ab.get("desc",""), inline=False)
        if zappy.get("image_url"):
            confirm.set_thumbnail(url=zappy["image_url"])
        confirm.set_footer(text=f"Fights start when registration closes · Watch <#{CLASH_CHANNEL}>")
        await inter.followup.send(embed=confirm, ephemeral=True)

        clash_ch = bot.get_channel(CLASH_CHANNEL)
        if clash_ch:
            zappy_record = await asyncio.to_thread(get_zappy_record, zappy.get("asset_id", 0))

            # Build Spark image URL for entry card
            _T1_CIDS = {
                "zolt":"bafkreign5ydt5zj4mltsays47lsp7d6stdzje756zvzehzx7tryqxmqv6q",
                "scorch":"bafkreihpdkwbg6gvn4zutkohrmig67zalqtprg4wln624zkukw5nlo4f3q",
                "jinx":"bafkreierm7ti75i2hdpngztupgqpr5w7lbjull262outivdaanz4lshd7u",
                "moss":"bafkreib2iprbja2zhfdxflulcgqyav2m5i4z5behc3n6kt4qglus36dqqm",
                "glitch":"bafkreidtjpiu4k44u5soltmqsfo6oyykef2p7mytw4jte6tn47dedrwhye",
                "null":"bafkreif7otb4ifgcgkqqsvxu3jgxe62yrvdwrgnbe37b5vwr4l5ypnmnpe",
            }
            spark_img_url = ""
            if spark and spark.get("spark_type"):
                cid = _T1_CIDS.get(spark["spark_type"], "")
                if cid:
                    spark_img_url = f"https://scarlet-written-scallop-153.mypinata.cloud/ipfs/{cid}"

            card_buf = await render_entry_card(
                display_name=inter.user.display_name,
                zappy_name=name,
                stats=stats,
                image_url=zappy.get("image_url", ""),
                record=zappy_record,
                spark_type=spark["spark_type"] if spark else None,
                spark_tier=spark["tier"] if spark else 0,
                spark_image_url=spark_img_url,
            )

            # Swapping entries — remove the previously posted card for this
            # user+bracket before posting the new one, so the channel only
            # ever shows their current pick, not a trail of old attempts.
            card_key = (user_id, active_bracket_id)
            old_card = _entry_card_messages.get(card_key)
            if old_card is not None:
                try:
                    await old_card.delete()
                except (discord.errors.NotFound, discord.errors.Forbidden):
                    pass  # already gone, or we lost perms — not worth failing the new post over

            new_card = await clash_ch.send(file=discord.File(card_buf, filename="entry.png"))
            _entry_card_messages[card_key] = new_card

    # ── Confirm/Cancel view shown after manual ASA lookup ─────────────────────
    class ConfirmAsaView(discord.ui.View):
        def __init__(self, zappy: dict):
            super().__init__(timeout=60)
            self.zappy    = zappy
            self.resolved = False

        @discord.ui.button(label="✅ Confirm — Enter Bracket", style=discord.ButtonStyle.success)
        async def confirm(self, inter: discord.Interaction, button: discord.ui.Button):
            if self.resolved:
                await inter.response.send_message("Already confirmed!", ephemeral=True)
                return
            try:
                await inter.response.defer(ephemeral=True)
            except discord.errors.NotFound:
                return
            self.resolved = True
            for item in self.children:
                item.disabled = True
            await _do_register(inter, self.zappy)

        @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
        async def cancel(self, inter: discord.Interaction, button: discord.ui.Button):
            self.resolved = True
            for item in self.children:
                item.disabled = True
            await inter.response.edit_message(
                content="Cancelled. You can still pick from the dropdown above.",
                embed=None,
                view=self,
            )

    # ── Dropdown pick ───────────────────────────────────────────────────────
    async def on_pick(pick_inter: discord.Interaction, picked_id: int):
        zappy = scored_ids.get(picked_id)
        if not zappy:
            await pick_inter.followup.send("❌ That Zappy isn't eligible right now.", ephemeral=True)
            return
        await _do_register(pick_inter, zappy)

    # ── Manual ASA entry — still validated + shown with a confirm step ────────
    async def on_manual(manual_inter: discord.Interaction, entered_id: int):
        zappy = scored_ids.get(entered_id)
        if not zappy:
            all_asset_ids = [z["asset_id"] for z in (
                ownership["zappies"] +
                [{"asset_id": h["asset_id"]} for h in ownership.get("heroes", [])] +
                [{"asset_id": c["asset_id"]} for c in ownership.get("collabs", [])]
            )]
            if entered_id not in all_asset_ids:
                msg = "❌ That ASA isn't in your linked wallet."
            else:
                msg = "❌ That Zappy is on cooldown or isn't in the collection data."
            await manual_inter.followup.send(msg, ephemeral=True)
            return

        stats = zappy["stats"]
        name  = zappy["name"]
        preview = discord.Embed(
            title=f"🔍 {name}",
            description=(
                f"⚡ VLT {stats.get('VLT','?')} · "
                f"🛡️ INS {stats.get('INS','?')} · "
                f"🎲 SPK {stats.get('SPK','?')}"
            ),
            color=0xF5E642,
        )
        if stats.get("combo"):
            preview.add_field(name="Combo", value=stats["combo"], inline=False)
        for ab in stats.get("abilities", []) or []:
            if isinstance(ab, dict):
                preview.add_field(
                    name=f"⚡ Ability: {ab.get('name','?')}",
                    value=ab.get("desc",""),
                    inline=False,
                )
        if zappy.get("image_url"):
            preview.set_thumbnail(url=zappy["image_url"])
        preview.set_footer(text=f"ASA {entered_id} · Is this the one?")

        await manual_inter.followup.send(embed=preview, view=ConfirmAsaView(zappy), ephemeral=True)

    view = ZappyDropdownView(
        ranked_all, on_pick, on_manual=on_manual,
        placeholder="Choose your Zappy for Clash...",
    )
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)



def _build_stats_embed(zappy: dict, chosen_id: int) -> discord.Embed:
    """Build the stats/traits embed for a single Zappy. Shared by all /stats paths."""
    stats  = zappy.get("stats", {})
    traits = zappy.get("traits", {})
    name   = zappy.get("name", f"ASA {chosen_id}")

    embed = discord.Embed(title=name, color=0xF5E642)

    embed.add_field(
        name="Battle Stats",
        value=f"⚡ **VLT** {stats.get('VLT','?')} - Attack\n"
              f"🛡️ **INS** {stats.get('INS','?')} - Defense\n"
              f"🎲 **SPK** {stats.get('SPK','?')} - Crit chance",
        inline=True,
    )
    embed.add_field(
        name="Traits",
        value=f"🎨 {traits.get('background','?')} bg\n"
              f"👕 {traits.get('body','?')}\n"
              f"💍 {traits.get('earring','None')}\n"
              f"👁️ {traits.get('eyes','?')}\n"
              f"🕶️ {traits.get('eyewear','None')}\n"
              f"🎩 {traits.get('head','?')}\n"
              f"👄 {traits.get('mouth','?')}\n"
              f"🎨 {traits.get('skin','?')} skin",
        inline=True,
    )
    if stats.get("combo"):
        embed.add_field(name="Combo", value=stats["combo"], inline=False)
    for ab in stats.get("abilities", []) or []:
        if isinstance(ab, dict):
            embed.add_field(name=f"⚡ Ability: {ab.get('name', 'Ability')}", value=ab.get("desc", ""), inline=False)

    image_url = zappy.get("image_url", "")
    if image_url:
        embed.set_thumbnail(url=image_url)

    embed.set_footer(text=f"ASA {chosen_id}")
    return embed


@tree.command(name="stats", description="Preview your Zappy's battle stats")
@app_commands.describe(asset_id="Look up a specific ASA ID (optional — omit to pick from your wallet)")
async def cmd_stats(interaction: discord.Interaction, asset_id: int | None = None):
    """Show a Zappy's stats. No ASA given -> dropdown of everything in your wallet."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)

    user_id = str(interaction.user.id)
    wallet  = get_wallet(user_id)

    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    # Direct lookup — explicit ASA given (works for Zappies not in your wallet too)
    if asset_id:
        zappy = await fetch_zappy_traits(asset_id)
        if not zappy:
            await interaction.followup.send("❌ Couldn't load traits. Try again.", ephemeral=True)
            return
        await interaction.followup.send(embed=_build_stats_embed(zappy, asset_id), ephemeral=True)
        return

    # No ASA given — pull wallet ownership and let them pick from a dropdown.
    # verify_wallet caches internally (local + Supabase).
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send("❌ No Zappies found in your linked wallet.", ephemeral=True)
        return

    all_assets = ownership["zappies"] + ownership["heroes"] + ownership["collabs"]

    # Fetch stats for every owned Zappy in parallel so the dropdown can show them
    zappy_data_list = await asyncio.gather(
        *(fetch_zappy_traits(z["asset_id"]) for z in all_assets)
    )
    pickable = [
        {**z, "stats": zd.get("stats", {}), "name": zd.get("name", z.get("name", f"ASA {z['asset_id']}"))}
        for z, zd in zip(all_assets, zappy_data_list) if zd
    ]
    pickable.sort(key=lambda z: z["name"])

    if not pickable:
        await interaction.followup.send("❌ Couldn't load any of your Zappies' traits. Try again.", ephemeral=True)
        return

    async def on_pick(pick_inter: discord.Interaction, picked_id: int):
        zappy = await fetch_zappy_traits(picked_id)
        if not zappy:
            await pick_inter.followup.send("❌ Couldn't load traits. Try again.", ephemeral=True)
            return
        await pick_inter.followup.send(embed=_build_stats_embed(zappy, picked_id), ephemeral=True)

    async def on_manual(manual_inter: discord.Interaction, typed_id: int):
        # Manual entry can look up ANY Zappy, not just ones in the wallet
        zappy = await fetch_zappy_traits(typed_id)
        if not zappy:
            await manual_inter.followup.send("❌ Couldn't find that ASA. Try again.", ephemeral=True)
            return
        await manual_inter.followup.send(embed=_build_stats_embed(zappy, typed_id), ephemeral=True)

    view = ZappyDropdownView(
        pickable, on_pick, on_manual=on_manual,
        placeholder="Choose one of your Zappies...",
    )
    await interaction.followup.send(
        f"⚡ You have **{len(pickable)}** Zappies. Pick one below, "
        "or look up a different ASA (even one you don't own).",
        view=view, ephemeral=True,
    )


async def _send_flex(interaction: discord.Interaction, zappy: dict):
    blurb = build_flex_blurb(zappy)
    buf = await render_flex_card(image_url=zappy.get("image_url", ""))
    if buf:
        await interaction.followup.send(content=blurb, file=discord.File(buf, filename="flex.png"))
    else:
        await interaction.followup.send(content=blurb)


@tree.command(name="flex", description="Flex a random Zappy from your wallet, or specify an ASA")
@app_commands.describe(asset_id="Flex a specific ASA ID you own (optional — omit to flex a random one)")
async def cmd_flex(interaction: discord.Interaction, asset_id: int | None = None):
    """Post a shareable flex card + blurb for one of your Zappies. No args needed."""
    if not check_holder_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{HOLDER_CHANNEL}> for `/flex`.", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=False)

    user_id = str(interaction.user.id)
    wallet  = get_wallet(user_id)

    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    # verify_wallet caches internally (local + Supabase).
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send("❌ No Zappies found in your linked wallet.", ephemeral=True)
        return

    owned_ids = [z["asset_id"] for z in (ownership["zappies"] + ownership["heroes"] + ownership["collabs"])]

    # Specific ASA requested — must be one you own
    if asset_id is not None:
        if asset_id not in owned_ids:
            await interaction.followup.send("❌ That ASA isn't in your linked wallet.", ephemeral=True)
            return
        zappy = await fetch_zappy_traits(asset_id)
        if not zappy:
            await interaction.followup.send("❌ Couldn't load that Zappy. Try again.", ephemeral=True)
            return
        await _send_flex(interaction, zappy)
        return

    # No ASA given — pick a random one from the wallet. If it fails to load,
    # try a few other random picks before giving up.
    pool = owned_ids.copy()
    random.shuffle(pool)
    zappy = None
    for zid in pool[:5]:
        zappy = await fetch_zappy_traits(zid)
        if zappy:
            break

    if not zappy:
        await interaction.followup.send("❌ Couldn't load any of your Zappies. Try again.", ephemeral=True)
        return

    await _send_flex(interaction, zappy)


@tree.command(name="rank", description="Check your Clash Points and rank")
async def cmd_rank(interaction: discord.Interaction):
    """Show a player's rank and CP."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    user_id = str(interaction.user.id)
    rank_data = get_player_rank(user_id)
    streak_data = get_streak(user_id)

    lines = [
        f"**{interaction.user.display_name}**",
        f"",
        f"🏆 Rank: **#{rank_data.get('rank', '?')}**",
        f"⚡ Clash Points: **{rank_data.get('cp_total', 0):,} CP**",
        f"",
        f"🔥 Daily streak: **{streak_data.get('current_streak', 0)} days**",
        f"⚔️ Total wins: **{streak_data.get('total_wins', 0)}**",
        f"🎮 Total played: **{streak_data.get('total_played', 0)}**",
    ]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@tree.command(name="top", description="View the Zappy Clash leaderboard")
async def cmd_top(interaction: discord.Interaction):
    """Show top 10 players by CP."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return

    top = get_leaderboard(10)

    if not top:
        await interaction.response.send_message("No players on the board yet - be the first!", ephemeral=False)
        return

    lines = ["**⚡ Zappy Clash Leaderboard**", ""]
    medals = ["🥇", "🥈", "🥉"] + ["  " for _ in range(10)]

    for i, player in enumerate(top):
        user_id = player["discord_user_id"]
        cp = player["cp_total"]
        try:
            member = interaction.guild.get_member(int(user_id))
            name = member.display_name if member else f"Player {user_id[:6]}"
        except Exception:
            name = f"Player {user_id[:6]}"
        lines.append(f"{medals[i]} **{name}** - {cp:,} CP")

    await interaction.response.send_message("\n".join(lines), ephemeral=False)


@tree.command(name="refreshwallet", description="Force a fresh check of your wallet holdings.")
async def refreshwallet(interaction: discord.Interaction):
    """Clear the wallet cache and re-verify Zappy ownership."""
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)

    wallet = get_wallet(user_id)
    if not wallet:
        await interaction.followup.send("❌ You haven't linked a wallet yet. Use `/link` first.", ephemeral=True)
        return

    # Force clear cache (both local and Supabase-backed layers)
    from algorand_lookup import clear_wallet_cache
    clear_wallet_cache(wallet)

    await interaction.followup.send("🔍 Refreshing your wallet...", ephemeral=True)
    fresh = await verify_wallet(user_id, wallet)

    if fresh.get("error"):
        await interaction.followup.send(f"❌ Couldn't reach Algorand: {fresh['error']}", ephemeral=True)
        return

    total = len(fresh.get("zappies", [])) + len(fresh.get("heroes", [])) + len(fresh.get("collabs", []))
    await interaction.followup.send(
        f"✅ Wallet refreshed! Found **{total} Zappy(s)** in your wallet.",
        ephemeral=True
    )


@tree.command(name="spark-register", description="Register any Sparks in your wallet to your account")
async def cmd_spark_register(interaction: discord.Interaction):
    """Scan wallet for Spark ASAs and claim any unclaimed ones in the DB."""
    await interaction.response.defer(ephemeral=True)

    user_id = str(interaction.user.id)
    wallet  = await asyncio.to_thread(get_wallet, user_id)

    if not wallet:
        await interaction.followup.send(
            "❌ Link your wallet first with `/link`.", ephemeral=True
        )
        return

    # Fetch all Spark ASA IDs from spark_holdings
    from database import get_supabase
    db = get_supabase()
    all_sparks = await asyncio.to_thread(
        lambda: db.table("spark_holdings").select("asset_id, spark_type, tier, wallet").execute()
    )
    if not all_sparks.data:
        await interaction.followup.send("❌ No Sparks found in the system.", ephemeral=True)
        return

    spark_asa_ids = [int(s["asset_id"]) for s in all_sparks.data]

    # Check wallet on-chain for any of those ASA IDs
    import aiohttp
    from algorand_lookup import INDEXER_URL, INDEXER_URL2
    indexer_token = os.environ.get("INDEXER_TOKEN", "")
    headers       = {"X-Indexer-API-Token": indexer_token} if indexer_token else {}
    held_spark_ids = []
    try:
        async with aiohttp.ClientSession() as session:
            held_ids   = set()
            next_token = None
            url        = f"{INDEXER_URL}/v2/accounts/{wallet}/assets"

            # Paginate through all assets
            while True:
                params = {"limit": 1000}
                if next_token:
                    params["next"] = next_token

                async with session.get(url, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status != 200:
                        # Try fallback
                        url2 = f"{INDEXER_URL2}/v2/accounts/{wallet}/assets"
                        async with session.get(url2, headers=headers, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp2:
                            if resp2.status != 200:
                                await interaction.followup.send(f"❌ Indexer error {resp.status}. Try again.", ephemeral=True)
                                return
                            data = await resp2.json()
                    else:
                        data = await resp.json()

                    for a in data.get("assets", []):
                        if a.get("amount", 0) > 0:
                            held_ids.add(a["asset-id"])

                    next_token = data.get("next-token")
                    if not next_token:
                        break

            held_spark_ids = [sid for sid in spark_asa_ids if sid in held_ids]
            print(f"[spark-register] {len(held_ids)} total assets, {len(held_spark_ids)} Sparks matched")
            print(f"[spark-register] sample spark_asa_ids: {spark_asa_ids[:3]}")
            print(f"[spark-register] any 3617 range in wallet: {[i for i in held_ids if 3617000000 < i < 3618000000][:5]}")

    except Exception as e:
        await interaction.followup.send(
            f"❌ Couldn't reach Algorand to verify holdings: {e}", ephemeral=True
        )
        return

    if not held_spark_ids:
        await interaction.followup.send(
            "No Sparks found in your wallet. Purchase one on a marketplace first.",
            ephemeral=True
        )
        return

    # Claim unclaimed rows and update already-owned ones if wallet changed
    claimed   = []
    already   = []
    for spark in all_sparks.data:
        if spark["asset_id"] not in held_spark_ids:
            continue
        if spark.get("wallet") == wallet:
            already.append(spark)
        else:
            old_wallet = spark.get("wallet")
            update_data = {
                "wallet":          wallet,
                "discord_user_id": user_id,
            }
            # Only start the wallet-transfer cooldown (used by Spark Jobs'
            # anti-farming check) on a genuine transfer — i.e. this Spark was
            # previously claimed under a DIFFERENT wallet. A first-time claim
            # (old_wallet is None/empty, never registered before) shouldn't
            # lock a brand-new holder out of Jobs for 24h — they didn't flip
            # anything, they just registered.
            if old_wallet:
                update_data["purchased_at"] = datetime.now(timezone.utc).isoformat()

            await asyncio.to_thread(
                lambda s=spark, ud=update_data: db.table("spark_holdings")
                .update(ud)
                .eq("asset_id", s["asset_id"])
                .execute()
            )
            claimed.append(spark)

    # Build response
    tier_names = {1: "Spark", 2: "Flare", 3: "Blaze"}
    lines = []

    if claimed:
        lines.append(f"✅ **{len(claimed)} Spark(s) registered to your account:**")
        for s in claimed:
            lines.append(f"  🌟 **{s['spark_type'].capitalize()}** · T{s['tier']} {tier_names.get(s['tier'], '')}")

    if already:
        lines.append(f"\nAlready registered ({len(already)}):")
        for s in already:
            lines.append(f"  · {s['spark_type'].capitalize()} T{s['tier']}")

    if not lines:
        lines.append("No new Sparks to register.")

    lines.append("\nYour Sparks will appear in the Clash entry flow next time registration opens.")

    # Update Spark Holder / Spark Family role based on total Sparks now owned
    total_owned = len(claimed) + len(already)
    await assign_spark_role(interaction, total_owned)

    await interaction.followup.send("\n".join(lines), ephemeral=True)


@tree.command(name="my-sparks", description="View all your Sparks and their XP progress")
async def cmd_my_sparks(interaction: discord.Interaction):
    """Show all Sparks registered to your account with XP and tier info."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)

    user_id = str(interaction.user.id)
    wallet  = await asyncio.to_thread(get_wallet, user_id)

    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    from database import get_sparks_for_wallet
    sparks = await asyncio.to_thread(get_sparks_for_wallet, wallet)

    # Keep Spark Holder / Spark Family role in sync every time this is checked —
    # this also catches downgrades (Spark sold/transferred away) since /my-sparks
    # reflects current holdings, not just what was claimed at registration time.
    await assign_spark_role(interaction, len(sparks) if sparks else 0)

    if not sparks:
        await interaction.followup.send(
            "No Sparks registered to your account. Purchase one and run `/spark-register` to claim it.",
            ephemeral=True
        )
        return

    TIER_NAMES = {1: "Spark", 2: "Flare", 3: "Blaze"}
    THRESHOLDS = {1: 1000, 2: 5000}

    overflow = len(sparks) > 25
    shown    = sparks[:25]  # Discord embeds cap at 25 fields

    embed = discord.Embed(title="🌟 Your Sparks", color=0xA855F7)
    if overflow:
        embed.description = f"Showing your first 25 of {len(sparks)} Sparks."

    for s in shown:
        tier    = s["tier"]
        xp      = s["xp"]
        stype   = s["spark_type"]
        tier_nm = TIER_NAMES.get(tier, "")
        if tier < 3:
            threshold = THRESHOLDS.get(tier, 1000)
            pct  = min(100, int((xp / threshold) * 100))
            bar  = "█" * (pct // 10) + "░" * (10 - pct // 10)
            prog = f"`{bar}` {xp}/{threshold} XP ({pct}%)"
        else:
            prog = "✅ Max tier"
        embed.add_field(
            name=f"{stype.capitalize()} · T{tier} {tier_nm}",
            value=f"ASA `{s['asset_id']}`\n{prog}",
            inline=True,
        )

    embed.set_footer(text="Equip a Spark when entering Clash to earn XP · 50 XP per entry · +50 for winning")
    await interaction.followup.send(embed=embed, ephemeral=True)


@tree.command(name="spark-info", description="Check the details and XP progress of a specific Spark")
@app_commands.describe(asset_id="The Spark ASA ID to look up")
async def cmd_spark_info(interaction: discord.Interaction, asset_id: int):
    """Public Spark status — shows tier, XP, and progress."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)

    from database import get_spark
    spark = await asyncio.to_thread(get_spark, asset_id)

    if not spark:
        await interaction.followup.send(f"❌ Spark ASA `{asset_id}` not found.", ephemeral=True)
        return

    SPARK_COLORS = {
        "zolt": 0xc8ff00, "scorch": 0xff5a1f, "jinx": 0xa78bfa,
        "moss": 0x3dff9a, "glitch": 0xff2d78, "null": 0x94a3b8,
    }
    TIER_NAMES  = {1: "Spark", 2: "Flare", 3: "Blaze"}
    THRESHOLDS  = {1: 1000, 2: 5000}
    T1_CIDS_PUB = {
        "zolt":"bafkreign5ydt5zj4mltsays47lsp7d6stdzje756zvzehzx7tryqxmqv6q",
        "scorch":"bafkreihpdkwbg6gvn4zutkohrmig67zalqtprg4wln624zkukw5nlo4f3q",
        "jinx":"bafkreierm7ti75i2hdpngztupgqpr5w7lbjull262outivdaanz4lshd7u",
        "moss":"bafkreib2iprbja2zhfdxflulcgqyav2m5i4z5behc3n6kt4qglus36dqqm",
        "glitch":"bafkreidtjpiu4k44u5soltmqsfo6oyykef2p7mytw4jte6tn47dedrwhye",
        "null":"bafkreif7otb4ifgcgkqqsvxu3jgxe62yrvdwrgnbe37b5vwr4l5ypnmnpe",
    }
    T2_CIDS_PUB = {
        "zolt":"bafybeia37zmaybuc6tiwy2ji22ub7fmuub6khdkjdl65s34inp5lzzwxae",
        "scorch":"bafybeieksknm2nt4akeiht6ezu3jnv3bkv3gvh5p42mrvinivldrkh663m",
        "jinx":"bafybeicixawcaxwmzlegcylavymtv3flxanpoo35gljwbbqbt3jfx4ywtm",
        "moss":"bafybeifqz2ffykrpsjxmt4ktp7zzob3nkxdeaxh5ht7l62ysoyvwux6wfm",
        "glitch":"bafybeiayhxvs72ceoygrpuirwuworkbrvuhdeuvqi3cvhn5grbc44k6lje",
        "null":"bafkreiayd2s5tw3eo676ofwuw47p5lcslsisbjdh4bsgm5krokw6a4uwoy",
    }
    T3_CIDS_PUB = {
        "zolt":"bafybeigephla6nmi65gn46stp7dbz72p5or5rfeww4tvdpp2sv2cf5b3ou",
        "scorch":"bafybeiemybyw7g3h655mf6ikqdnvse6cx3uze7stkqzsmyqhh42v6lqjoa",
        "jinx":"bafybeibziy5smed5hbfphrwoha4w2nbytrzulxvqgfrp3jyvblpmi2ng3i",
        "moss":"bafybeicdmpnisqaldipjyfhxqukpk6xeo6rvoknomfvkxpeec63edpadnq",
        "glitch":"bafybeid4s6immn5o7sl62eyqydfsq4cyou3kxv6i42szz4ryjqtxhwwhzi",
        "null":"bafybeihtecxwqvlknjwwtcq42emldzm6s3ohkof6vcziikzsyr5m62jjte",
    }

    stype   = spark["spark_type"]
    tier    = spark["tier"]
    xp      = spark["xp"]
    color   = SPARK_COLORS.get(stype, 0xA855F7)
    tier_nm = TIER_NAMES.get(tier, "")
    cid_map = {1: T1_CIDS_PUB, 2: T2_CIDS_PUB, 3: T3_CIDS_PUB}
    cid     = cid_map.get(tier, T1_CIDS_PUB).get(stype, "")
    img_url = f"https://scarlet-written-scallop-153.mypinata.cloud/ipfs/{cid}" if cid else ""

    embed = discord.Embed(title=f"{spark['name']} · T{tier} {tier_nm}", color=color)
    embed.add_field(name="Type",  value=stype.capitalize(), inline=True)
    embed.add_field(name="Tier",  value=f"T{tier} {tier_nm}", inline=True)
    embed.add_field(name="XP",    value=str(xp), inline=True)
    owner = spark.get("discord_user_id")
    embed.add_field(name="Owner", value=f"<@{owner}>" if owner else "Unclaimed", inline=True)

    if tier < 3:
        threshold = THRESHOLDS.get(tier, 1000)
        pct  = min(100, int((xp / threshold) * 100))
        bar  = "█" * (pct // 10) + "░" * (10 - pct // 10)
        embed.add_field(name=f"Progress to T{tier + 1}", value=f"`{bar}` {xp}/{threshold} XP ({pct}%)", inline=False)
    else:
        embed.add_field(name="Progress", value="✅ Max tier reached", inline=False)

    if img_url:
        embed.set_thumbnail(url=img_url)
    embed.set_footer(text=f"ASA {asset_id}")
    await interaction.followup.send(embed=embed, ephemeral=True)


@tree.command(name="myzappies", description="List all your Zappies with names and ASA IDs")
async def cmd_myzappies(interaction: discord.Interaction):
    """Show all Zappies in the linked wallet with names."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)

    user_id = str(interaction.user.id)
    wallet  = get_wallet(user_id)

    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    # verify_wallet caches internally (local + Supabase).
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send("❌ No Zappies found in your linked wallet.", ephemeral=True)
        return

    zappies = ownership["zappies"]
    heroes  = ownership["heroes"]
    collabs = ownership["collabs"]

    embed = discord.Embed(
        title=f"⚡ Your Zappies ({len(zappies) + len(heroes) + len(collabs)} total)",
        color=0xF5E642,
    )

    # Main collection - paginate into chunks of 20 per field (Discord limit)
    if zappies:
        chunk_size = 20
        for i in range(0, len(zappies), chunk_size):
            chunk = zappies[i:i+chunk_size]
            lines = [
                f"**{z.get('name', z.get('unit_name', f'ASA {z["asset_id"]}'))}** `{z['asset_id']}`"
                for z in chunk
            ]
            field_name = "Zappies" if i == 0 else f"Zappies (cont.)"
            embed.add_field(name=field_name, value="\n".join(lines), inline=False)

    if heroes:
        hero_lines = [f"🦸 **Zappy Hero - {h['hero_type']}** `{h['asset_id']}`" for h in heroes]
        embed.add_field(name="Heroes", value="\n".join(hero_lines), inline=False)

    if collabs:
        collab_lines = [f"🐱 **Shitty Zappy Kitty** `{c['asset_id']}`" for c in collabs]
        embed.add_field(name="Collabs", value="\n".join(collab_lines), inline=False)

    embed.set_footer(text="Use /stats to pick a Zappy from a dropdown and see its battle stats")
    await interaction.followup.send(embed=embed, ephemeral=True)


@tree.command(name="debug", description="ADMIN ONLY - debug a Zappy's image URL")
@app_commands.describe(asset_id="The Zappy ASA ID to debug")
async def cmd_debug(interaction: discord.Interaction, asset_id: int):
    """Show raw image URL for debugging. Owner only."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    zappy = await fetch_zappy_traits(asset_id)

    if not zappy:
        await interaction.followup.send("❌ Could not fetch Zappy.", ephemeral=True)
        return

    image_url = zappy.get("image_url", "NONE")
    traits    = zappy.get("traits", {})

    lines = [
        f"**Name:** {zappy.get('name')}",
        f"**Image URL:** `{image_url}`",
        f"**Raw image from metadata:** `{traits.get('image_url', 'not in traits')}`",
        f"**Traits loaded:** {bool(traits)}",
    ]

    # Also try posting the image directly
    embed = discord.Embed(title="Image test", color=0xF5E642)
    if image_url and image_url != "NONE":
        embed.set_image(url=image_url)
        lines.append("*(image embed attempted below)*")

    await interaction.followup.send("\n".join(lines), embed=embed, ephemeral=True)


@tree.command(name="testcard", description="ADMIN ONLY - preview the clash entry card renderer")
@app_commands.describe(asset_id="The Zappy ASA ID to preview (default: 2644039660)")
async def cmd_testcard(interaction: discord.Interaction, asset_id: int = 2644039660):
    """Render and post a test entry card. Owner only."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    zappy = await fetch_zappy_traits(asset_id)
    if not zappy:
        await interaction.followup.send(f"❌ Could not fetch Zappy ASA {asset_id}.", ephemeral=True)
        return

    stats     = zappy.get("stats", {})
    name      = zappy.get("name", f"Zappy #{asset_id}")
    image_url = zappy.get("image_url", "")
    record    = await asyncio.to_thread(get_zappy_record, asset_id)

    card_buf = await render_entry_card(
        display_name=interaction.user.display_name,
        zappy_name=name,
        stats=stats,
        image_url=image_url,
        record=record,
    )

    await interaction.followup.send(
        content=f"🎨 Entry card preview for **{name}** (ASA `{asset_id}`)",
        file=discord.File(card_buf, filename="entry_preview.png"),
        ephemeral=True,
    )



async def cmd_seedzappyrecords_internal():
    """Recalculate and upsert all zappy_records from battles history. Called after every bracket."""
    from database import get_supabase
    from collections import defaultdict

    db = get_supabase()

    all_battles = []
    offset = 0
    while True:
        rows = await asyncio.to_thread(
            lambda o=offset: db.table("battles").select("*").range(o, o + 999).execute()
        )
        if not rows.data:
            break
        all_battles.extend(rows.data)
        if len(rows.data) < 1000:
            break
        offset += 1000

    wins   = defaultdict(int)
    losses = defaultdict(int)
    for row in all_battles:
        wins[row["winner_asset_id"]]  += 1
        losses[row["loser_asset_id"]] += 1

    champ_wins = defaultdict(int)
    brackets   = defaultdict(list)
    for row in all_battles:
        brackets[row["bracket_id"]].append(row)
    for bid, rows in brackets.items():
        final_round = max(r["bracket_round"] for r in rows)
        for r in rows:
            if r["bracket_round"] == final_round:
                champ_wins[r["winner_asset_id"]] += 1

    now     = datetime.now(timezone.utc).isoformat()
    all_ids = set(wins.keys()) | set(losses.keys())
    records = [
        {
            "asset_id":   aid,
            "wins":       wins[aid],
            "losses":     losses[aid],
            "champ_wins": champ_wins[aid],
            "updated_at": now,
        }
        for aid in all_ids
    ]
    for i in range(0, len(records), 100):
        batch = records[i:i + 100]
        await asyncio.to_thread(
            lambda b=batch: db.table("zappy_records").upsert(b, on_conflict="asset_id").execute()
        )
    print(f"[records] rebuilt {len(records)} records across {len(brackets)} brackets")


@tree.command(name="seedzappyrecords", description="ADMIN ONLY - seed zappy_records table from battles history")
async def cmd_seedzappyrecords(interaction: discord.Interaction):
    """One-time seed of zappy_records from battles history. Owner only."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    try:
        await cmd_seedzappyrecords_internal()
        await interaction.followup.send("✅ Zappy records rebuilt from battles history.", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Rebuild failed: {e}", ephemeral=True)


@tree.command(name="testwinner", description="ADMIN ONLY - preview the bracket champion winner card")
@app_commands.describe(asset_id="The Zappy ASA ID to preview (default: 2644039660)")
async def cmd_testwinner(interaction: discord.Interaction, asset_id: int = 2644039660):
    """Render and post a test winner card. Owner only."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    zappy = await fetch_zappy_traits(asset_id)
    if not zappy:
        await interaction.followup.send(f"❌ Could not fetch Zappy ASA {asset_id}.", ephemeral=True)
        return

    record = await asyncio.to_thread(get_zappy_record, asset_id)

    card_buf = await render_winner_card(
        zappy_name=zappy.get("name", f"Zappy #{asset_id}"),
        display_name=interaction.user.display_name,
        record=record,
        image_url=zappy.get("image_url", ""),
    )

    await interaction.followup.send(
        content=f"🏆 Winner card preview for **{zappy.get('name')}** (ASA `{asset_id}`)",
        file=discord.File(card_buf, filename="winner_preview.png"),
        ephemeral=True,
    )


@tree.command(name="testbracket", description="ADMIN ONLY - trigger a test bracket right now")
async def cmd_testbracket(interaction: discord.Interaction):
    """Manually trigger a bracket for testing. Only works for the server owner."""
    global active_bracket_id, registration_open

    # Only server owner can run this
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    await interaction.response.send_message("⚡ Starting test bracket - registration open for 2 minutes!", ephemeral=True)

    bracket_id = f"test_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    active_bracket_id = bracket_id
    registration_open = True

    channel = bot.get_channel(CLASH_CHANNEL)

    await channel.send(
        "⚡ **ZAPPY CLASH - TEST BRACKET**\n"
        "\n"
        "Registration is open for **2 minutes**.\n"
        "Use `/clash` to enter your Zappy!\n"
        "\n"
        "🎁 The bracket champion has a **5% chance** to win a random NFT from the prize wallet.\n"
        "Winners use `/claimnft` to collect."
    )

    # Wait 2 minutes
    await asyncio.sleep(120)

    # Close and resolve
    await close_and_resolve(channel)


@tree.command(name="startbracket", description="ADMIN ONLY - manually start a real bracket session with full 30-min registration")
@app_commands.describe(session="Which session type to run: morning or evening")
@app_commands.choices(session=[
    app_commands.Choice(name="morning", value="morning"),
    app_commands.Choice(name="evening", value="evening"),
])
async def cmd_startbracket(interaction: discord.Interaction, session: str = "evening"):
    """
    Emergency manual bracket trigger for when the scheduled session fails.
    Uses the real session flow — full 30-minute registration window, then resolves.
    Only the server owner can run this.
    """
    global active_bracket_id, registration_open

    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("❌ Admin only.", ephemeral=True)
        return

    if registration_open:
        await interaction.response.send_message(
            f"⚠️ A bracket is already open (`{active_bracket_id}`). "
            f"Wait for it to close before starting another.",
            ephemeral=True
        )
        return

    await interaction.response.send_message(
        f"⚡ Starting **{session}** bracket manually — 30-minute registration window opening now.",
        ephemeral=True
    )

    channel = bot.get_channel(CLASH_CHANNEL)

    # Use a timestamped bracket ID so it doesn't collide with a scheduled one
    bracket_id = f"{session}_{datetime.now(timezone.utc).date().isoformat()}_manual"
    active_bracket_id = bracket_id
    registration_open = True

    session_name = "☀️ Morning" if session == "morning" else "🌙 Night"
    cp_note = "\n\nTonight's Night session has a **1.25x CP multiplier** on all wins. 🔥" if session == "evening" else ""

    await channel.send(
        f"@everyone\n"
        f"⚡ **ZAPPY CLASH - {session_name} Bracket is OPEN!**\n"
        f"\n"
        f"Registration is open for **30 minutes**.\n"
        f"Use `/clash` to enter your Zappy!\n"
        f"{cp_note}\n"
        f"\n"
        f"🎁 The bracket champion has a **5% chance** to win a random NFT from the prize wallet.\n"
        f"Winners use `/claimnft` to collect."
    )

    # Full 30-minute window
    await asyncio.sleep(30 * 60)

    await close_and_resolve(channel)


@tree.command(name="streak", description="Check your daily play streak")
async def cmd_streak(interaction: discord.Interaction):
    """Show streak details and milestones."""
    if not check_clash_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{CLASH_CHANNEL}> for Clash commands.", ephemeral=True
        )
        return
    user_id = str(interaction.user.id)
    streak_data = get_streak(user_id)
    current = streak_data.get("current_streak", 0)

    lines = [
        f"**🔥 Daily Streak: {current} days**",
        f"",
        f"Longest ever: {streak_data.get('longest_streak', 0)} days",
        f"",
        "**Milestone rewards:**",
        f"  3 days  → +50 CP + \"On a Roll 🔥\" role {'✅' if current >= 3 else ''}",
        f"  7 days  → +200 CP + \"Charged Up ⚡\" role {'✅' if current >= 7 else ''}",
        f"  14 days → \"Veteran Zappy 🏆\" role + early drop access {'✅' if current >= 14 else ''}",
        f"  30 days → Hall of Fame ⭐ nameplate {'✅' if current >= 30 else ''}",
        f"",
        f"Play both sessions daily to keep your streak alive!",
    ]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


# ---------------------------------------------
# SCHEDULED SESSIONS
# ---------------------------------------------



# ---------------------------------------------
# Expedition DB helpers
# ---------------------------------------------

def expedition_already_ran_today(discord_user_id: str) -> bool:
    """Check if a user has already completed an expedition today."""
    from database import get_supabase
    from datetime import date
    db   = get_supabase()
    today = date.today().isoformat()
    result = (
        db.table("expedition_runs")
        .select("id")
        .eq("discord_user_id", discord_user_id)
        .eq("run_date", today)
        .execute()
    )
    return len(result.data) > 0


def save_expedition_run(discord_user_id: str, zone_num: int, cp: int, tokens: int, nft: bool, buddy: bool = False):
    """Save completed expedition run and update leaderboard."""
    from database import get_supabase, award_cp
    from datetime import date, timezone
    from datetime import datetime
    db    = get_supabase()
    today = date.today().isoformat()

    db.table("expedition_runs").insert({
        "discord_user_id": discord_user_id,
        "zone_num":        zone_num,
        "cp_earned":       cp,
        "tokens_earned":   tokens,
        "nft_dropped":     nft,
        "buddy_dropped":   buddy,
        "run_date":        today,
        "completed_at":    datetime.now(timezone.utc).isoformat(),
    }).execute()

    # Update expedition leaderboard
    existing = db.table("expedition_leaderboard").select("*").eq(
        "discord_user_id", discord_user_id
    ).execute()

    if existing.data:
        row = existing.data[0]
        db.table("expedition_leaderboard").update({
            "exp_cp_total":  row["exp_cp_total"] + cp,
            "runs_completed": row["runs_completed"] + 1,
            "updated_at":    datetime.now(timezone.utc).isoformat(),
        }).eq("discord_user_id", discord_user_id).execute()
    else:
        db.table("expedition_leaderboard").insert({
            "discord_user_id": discord_user_id,
            "exp_cp_total":    cp,
            "runs_completed":  1,
        }).execute()

    # Also award CP to the main leaderboard (zones unlock from combined CP)
    award_cp(discord_user_id, cp, f"expedition_zone{zone_num}")


def get_expedition_leaderboard(limit: int = 10) -> list:
    from database import get_supabase
    db = get_supabase()
    result = (
        db.table("expedition_leaderboard")
        .select("*")
        .order("exp_cp_total", desc=True)
        .limit(limit)
        .execute()
    )
    return result.data or []


# ---------------------------------------------
# /expedition command
# ---------------------------------------------



# ─────────────────────────────────────────────
# Champion cooldown — 48 hours after winning
# ─────────────────────────────────────────────

def set_champion_cooldown(asset_id: int):
    """Record a Zappy as champion with a 48-hour cooldown."""
    try:
        from database import get_supabase
        from datetime import datetime, timezone
        db = get_supabase()
        db.table("champion_cooldowns").upsert({
            "asset_id":   asset_id,
            "won_at":     datetime.now(timezone.utc).isoformat(),
        }).execute()
    except Exception as e:
        print(f"Error setting champion cooldown: {e}")


def check_champion_cooldown(asset_id: int) -> dict:
    """
    Check if a Zappy is on cooldown.
    Returns {"on_cooldown": bool, "eligible_at": str or None}
    """
    try:
        from database import get_supabase
        from datetime import datetime, timezone, timedelta
        db = get_supabase()
        result = (
            db.table("champion_cooldowns")
            .select("won_at")
            .eq("asset_id", asset_id)
            .order("won_at", desc=True)
            .limit(1)
            .execute()
        )
        if not result.data:
            return {"on_cooldown": False, "eligible_at": None}

        won_at      = datetime.fromisoformat(result.data[0]["won_at"])
        eligible_at = won_at + timedelta(hours=48)
        now         = datetime.now(timezone.utc)

        if now < eligible_at:
            return {
                "on_cooldown":  True,
                "eligible_at":  eligible_at.strftime("%B %d at %I:%M %p UTC"),
                "eligible_ts":  int(eligible_at.timestamp()),
            }
        return {"on_cooldown": False, "eligible_at": None}
    except Exception as e:
        print(f"Error checking champion cooldown: {e}")
        return {"on_cooldown": False, "eligible_at": None}



@tree.command(name="expedition", description="Send your Zappy on a solo expedition")
async def cmd_expedition(interaction: discord.Interaction):
    """Start an expedition run."""
    if not check_expedition_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{EXPEDITION_CHANNEL}> for Expedition commands." if EXPEDITION_CHANNEL else "❌ Expedition commands are restricted.",
            ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)

    # Check already ran today
    try:
        already_ran = await asyncio.to_thread(expedition_already_ran_today, user_id)
    except Exception as e:
        print(f"⚠️ Supabase error in /expedition already_ran check: {e}")
        await interaction.followup.send(
            "⚠️ Couldn't reach the database right now. Try again in a moment!",
            ephemeral=True
        )
        return
    if already_ran:
        await interaction.followup.send(
            "⏳ You've already run an expedition today. Come back tomorrow!",
            ephemeral=True
        )
        return

    # Check wallet linked
    try:
        wallet = await asyncio.to_thread(get_wallet, user_id)
    except Exception as e:
        print(f"⚠️ Supabase error in /expedition get_wallet: {e}")
        await interaction.followup.send(
            "⚠️ Couldn't reach the database right now. Try again in a moment!",
            ephemeral=True
        )
        return
    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    # verify_wallet caches internally (local + Supabase) — fast on a cache
    # hit, one live indexer call on a miss.
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send(
            "❌ No Zappies found. If you just linked your wallet, wait a moment and try again.",
            ephemeral=True
        )
        return

    # Get combined CP for zone unlock
    from database import get_player_rank
    try:
        rank_data = await asyncio.to_thread(get_player_rank, user_id)
    except Exception as e:
        print(f"⚠️ Supabase error in /expedition get_player_rank: {e}")
        await interaction.followup.send(
            "⚠️ Couldn't reach the database right now. Try again in a moment!",
            ephemeral=True
        )
        return
    cp_total    = rank_data.get("cp_total", 0)
    eligible    = get_eligible_zones(cp_total)
    zappy_count = len(ownership["zappies"]) + len(ownership["heroes"]) + len(ownership["collabs"])
    bonus       = get_collection_bonus(zappy_count)

    # Build Zappy list
    all_zappies = ownership["zappies"] + [
        {"asset_id": h["asset_id"], "name": h["name"], "unit_name": "Hero"}
        for h in ownership["heroes"]
    ]

    # Go straight to zone selection - Zappy pick happens after zone choice
    await _start_expedition_zone_select(interaction, user_id, all_zappies, eligible, cp_total, zappy_count, bonus, wallet)


async def _start_expedition_zone_select(
    interaction: discord.Interaction,
    user_id: str,
    all_zappies: list,
    eligible: list,
    cp_total: int,
    zappy_count: int,
    bonus: dict,
    wallet: str,
):
    """Show zone selection - Zappy pick happens after zone choice."""

    async def on_zone_selected(inter: discord.Interaction, zone_num: int):
        fee = EXPEDITION_FEES.get(zone_num, 0)
        if fee > 0:
            from token_rewards import REWARD_TOKEN_ID
            from algorand_lookup import get_asset_balance_info
            # Cache-first: balance cache (12h, bumped on every payout) -> ZAPP figure
            # from the wallet lookup -> live read. Never reports a failed lookup as 0.
            info = await get_asset_balance_info(wallet, REWARD_TOKEN_ID)
            if info["balance"] is None or info["balance"] < fee:
                # Missing or looks short: take one fresh read (at most once per
                # 10 min per wallet; skipped automatically while quota-blocked).
                info = await get_asset_balance_info(wallet, REWARD_TOKEN_ID, max_age=600)

            balance = info["balance"]
            if info["fresh"] and balance is not None and balance < fee:
                # Verified shortfall -> enforce the entry requirement.
                await inter.followup.send(
                    f"❌ You need **{fee:,} ZAPP tokens** to enter {ZONES[zone_num]['name']}. "
                    f"You have {balance:,}. Play Clash or Zone 1 to earn more!",
                    ephemeral=True
                )
                return
            if not info["fresh"] and (balance is None or balance < fee):
                # Can't verify (Algorand rate-limited and nothing trustworthy cached).
                # The entry fee is taken out of the run's rewards (net = max(0, won - fee)),
                # so letting the player in costs the bot nothing extra and can't be used
                # to dodge the fee. Fail open instead of locking everyone out of Zones 2-5.
                if EXPEDITION_FAIL_OPEN:
                    print(f"[expedition] balance unverifiable for {wallet[:8]}... "
                          f"({info['reason']}), allowing Zone {zone_num} entry; fee {fee} comes out of rewards")
                else:
                    await inter.followup.send(
                        "⚠️ Couldn't verify your ZAPP balance right now — Algorand lookups are "
                        "temporarily paused. Try again later, or run **The Static Fields** (free).",
                        ephemeral=True
                    )
                    return

        # Show smart Zappy picker for this zone
        await _show_smart_zappy_select(inter, user_id, zone_num, all_zappies, zappy_count, wallet, fee)

    zone_lines = []
    for z in eligible:
        zone = ZONES[z]
        fee  = EXPEDITION_FEES.get(z, 0)
        fee_str = f" · **{fee:,} ZAPP entry**" if fee > 0 else " · **Free**"
        zone_lines.append(f"{zone['emoji']} **{zone['name']}**{fee_str}")

    locked_lines = []
    for z in range(1, 6):
        if z not in eligible:
            zone = ZONES[z]
            locked_lines.append(f"🔒 {zone['name']} - need {zone['cp_required']:,} CP (you have {cp_total:,})")

    embed = discord.Embed(
        title       = "🗺️ Choose a Zone",
        description = f"You have **{zappy_count} Zappy/Zappies**. Pick a zone - the bot will show your best Zappies for it.",
        color       = 0xF5E642,
    )
    if zone_lines:
        embed.add_field(name="Available", value="\n".join(zone_lines), inline=False)
    if locked_lines:
        embed.add_field(name="Locked", value="\n".join(locked_lines), inline=False)
    embed.set_footer(text=f"CP: {cp_total:,} · {bonus['label']}")

    view = ZoneSelectView(eligible, cp_total, on_zone_selected)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)





# ---------------------------------------------
# Zone stat priorities and Zappy ranking
# ---------------------------------------------

ZONE_STAT_PRIORITY = {
    1: ("SPK", "VLT", "INS"),   # Mixed - SPK edges out for hidden paths
    2: ("SPK", "VLT", "INS"),   # Voltage Bay - luck and crits rule coastal events
    3: ("VLT", "INS", "SPK"),   # Molten Circuit - raw power breaks through
    4: ("SPK", "INS", "VLT"),   # Null Space - luck navigates the strange
    5: ("INS", "VLT", "SPK"),   # Apex Summit - survival first
}

ZONE_STAT_REASON = {
    1: {
        "SPK": "High SPK finds hidden paths and lucky breaks in the Fields.",
        "VLT": "Strong VLT powers through obstacles.",
        "INS": "Good INS absorbs minor hazards.",
    },
    2: {
        "SPK": "High SPK rides the surge tides and wins the coastal bets.",
        "VLT": "Strong VLT forces open wrecks and breaks barriers.",
        "INS": "Good INS weathers the storm cells.",
    },
    3: {
        "VLT": "High VLT is essential - Molten Circuit rewards raw power above all.",
        "INS": "Strong INS survives the heat and the rogue automaton.",
        "SPK": "Good SPK helps with timing the thermal vents.",
    },
    4: {
        "SPK": "High SPK navigates probability storms and strange frequencies.",
        "INS": "Strong INS survives the Null Space's unpredictable dangers.",
        "VLT": "Good VLT handles the gravity zones.",
    },
    5: {
        "INS": "High INS is critical - the Apex Storm Crown hits hard.",
        "VLT": "Strong VLT powers through the Infinite Generator.",
        "SPK": "Good SPK finds hidden paths at the summit.",
    },
}


async def rank_zappies_for_zone(zappies: list, zone_num: int, limit: int | None = 5) -> list:
    """
    Rank a list of Zappies by their suitability for a specific zone.
    Returns the top `limit` with scores and explanations (pass limit=None for the full ranked list).
    Uses fetch_zappy_traits() — the same single source of truth used by
    /stats and /clash — so Heroes, Collabs, regular Zappies, and any
    Zappy merged in from extra_zappies all resolve identically.
    """
    priority = ZONE_STAT_PRIORITY.get(zone_num, ("SPK", "VLT", "INS"))
    primary, secondary, tertiary = priority

    ranked = []
    for z in zappies:
        asset_id = z["asset_id"]

        zappy_data = await fetch_zappy_traits(asset_id)
        if not zappy_data or not zappy_data.get("stats"):
            continue

        stats = zappy_data["stats"]
        score = (
            stats[primary]   * 3 +
            stats[secondary] * 2 +
            stats[tertiary]  * 1
        )
        ranked.append({
            **z,
            "stats":     stats,
            "score":     score,
            "traits":    zappy_data.get("traits", {}),
            "image_url": zappy_data.get("image_url", ""),
            "name":      zappy_data.get("name", z.get("name", f"Zappy #{asset_id}")),
        })

    ranked.sort(key=lambda x: x["score"], reverse=True)
    return ranked if limit is None else ranked[:limit]


def build_zappy_reason(zappy: dict, zone_num: int) -> str:
    """Build a short explanation of why this Zappy is good for this zone."""
    priority = ZONE_STAT_PRIORITY.get(zone_num, ("SPK", "VLT", "INS"))
    primary, secondary, tertiary = priority
    stats    = zappy["stats"]
    reasons  = ZONE_STAT_REASON.get(zone_num, {})

    # Find their strongest stat from the priority list
    best_stat = max(priority, key=lambda s: stats[s])
    reason    = reasons.get(best_stat, "")

    return (
        f"⚡ {stats['VLT']} · 🛡️ {stats['INS']} · 🎲 {stats['SPK']}"
        + (f"\n_{reason}_" if reason else "")
    )


class SmartZappyView(discord.ui.View):
    """Button view showing top 5 Zappies for a zone with explanations, plus a
    'see more' dropdown for anyone who owns more than 5 eligible Zappies."""

    def __init__(self, ranked_zappies: list, full_ranked: list, zone_num: int, on_zappy_callback):
        super().__init__(timeout=120)
        self.callback    = on_zappy_callback
        self.chosen      = False
        self.full_ranked = full_ranked

        for z in ranked_zappies:
            name = z.get("name", z.get("unit_name", f"ASA {z['asset_id']}"))
            btn  = discord.ui.Button(
                label     = name[:80],
                style     = discord.ButtonStyle.primary,
                custom_id = f"smart_zappy_{z['asset_id']}",
            )
            btn.callback = self._make_callback(z["asset_id"])
            self.add_item(btn)

        # Only worth showing if there's actually more to see
        if len(full_ranked) > len(ranked_zappies):
            more_btn = discord.ui.Button(
                label="🔍 See more Zappies", style=discord.ButtonStyle.secondary, row=1
            )
            more_btn.callback = self._see_more
            self.add_item(more_btn)

    def _make_callback(self, asset_id: int):
        async def button_callback(interaction: discord.Interaction):
            if self.chosen:
                return
            self.chosen = True
            for item in self.children:
                item.disabled = True
            await interaction.response.defer(ephemeral=True)
            await self.callback(interaction, asset_id)
        return button_callback

    async def _see_more(self, interaction: discord.Interaction):
        if self.chosen:
            await interaction.response.send_message("Already picked!", ephemeral=True)
            return

        async def on_pick(pick_inter: discord.Interaction, asset_id: int):
            if self.chosen:
                await pick_inter.followup.send("Already picked!", ephemeral=True)
                return
            self.chosen = True
            await self.callback(pick_inter, asset_id)

        dropdown = ZappyDropdownView(
            self.full_ranked, on_pick, allow_manual=False,
            placeholder="Choose any of your Zappies...",
        )
        await interaction.response.send_message(
            "Here's every eligible Zappy, ranked for this zone:",
            view=dropdown, ephemeral=True,
        )


async def _show_smart_zappy_select(
    inter: discord.Interaction,
    user_id: str,
    zone_num: int,
    all_zappies: list,
    zappy_count: int,
    wallet: str,
    fee: int,
):
    """Show the top 5 Zappies for a zone with stat explanations, plus a 'see more' dropdown."""
    zone = ZONES[zone_num]
    priority = ZONE_STAT_PRIORITY.get(zone_num, ("SPK", "VLT", "INS"))
    primary  = priority[0]

    stat_labels = {"VLT": "Voltage (attack)", "INS": "Insulation (defense)", "SPK": "Spark (luck)"}

    # Rank all eligible Zappies once; top 5 drives the embed/buttons, the full
    # list backs the "see more" dropdown for anyone who wants to try another.
    full_ranked = await rank_zappies_for_zone(all_zappies, zone_num, limit=None)
    if not full_ranked:
        await inter.followup.send("❌ Couldn't load Zappy stats.", ephemeral=True)
        return
    ranked = full_ranked[:5]

    embed = discord.Embed(
        title       = f"{zone['emoji']} {zone['name']} - Pick your Zappy",
        description = (
            f"**Key stat for this zone: {stat_labels.get(primary, primary)}**\n"
            f"Here are your top 5 Zappies ranked for this zone. "
            f"Stats and reasons shown below."
            + (" Use *See more Zappies* below to pick from the rest." if len(full_ranked) > 5 else "")
            + (f"\n\n💰 Entry fee: **{fee:,} ZAPP** (deducted from rewards)" if fee > 0 else "")
        ),
        color = zone["color"],
    )

    for i, z in enumerate(ranked):
        medal = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"][i]
        reason = build_zappy_reason(z, zone_num)
        embed.add_field(
            name   = f"{medal} {z.get('name', z.get('unit_name', 'Zappy'))}",
            value  = reason,
            inline = False,
        )

    embed.set_footer(text=f"You have {zappy_count} Zappies · Showing best 5 for {zone['name']}")

    # Show image of top Zappy
    if ranked[0].get("image_url"):
        embed.set_thumbnail(url=ranked[0]["image_url"])

    async def on_zappy_chosen(chosen_inter: discord.Interaction, asset_id: int):
        chosen = next((z for z in full_ranked if z["asset_id"] == asset_id), None)
        if not chosen:
            await chosen_inter.followup.send("❌ Zappy not found.", ephemeral=True)
            return
        # Build full zappy data dict compatible with run system
        zappy_data = {
            "asset_id":  chosen["asset_id"],
            "name":      chosen.get("name", chosen.get("unit_name", "")),
            "unit_name": chosen.get("unit_name", ""),
            "is_hero":   False,
            "is_collab": False,
            "traits":    chosen["traits"],
            "stats":     chosen["stats"],
            "image_url": chosen.get("image_url", ""),
        }
        await _run_expedition_beat(chosen_inter, user_id, zone_num, zappy_data, zappy_count, entry_fee=fee)

    view = SmartZappyView(ranked, full_ranked, zone_num, on_zappy_chosen)
    await inter.followup.send(embed=embed, view=view, ephemeral=True)


async def _run_expedition_beat(
    interaction: discord.Interaction,
    user_id: str,
    zone_num: int,
    zappy: dict,
    zappy_count: int,
    entry_fee: int = 0,
):
    """Start or continue an expedition beat.
    Zone 5 (Apex Summit) routes through typed beat handlers.
    All other zones use the standard narrative flow.
    """
    run = start_run(user_id, zone_num, zappy, zappy_count)
    run['entry_fee'] = entry_fee

    # ── Shared finish logic ────────────────────────────────────────────
    async def finish_run(inter: discord.Interaction, updated_run: dict):
        nft_drop   = check_nft_drop(updated_run)
        buddy_drop = check_buddy_drop(zone_num)

        nft_prize_result   = None
        buddy_prize_result = None

        wallet = get_wallet(user_id)

        if buddy_drop:
            try:
                buddy_prize_result = await award_buddy(user_id, wallet, zone_num)
                if not buddy_prize_result or not buddy_prize_result.get("success"):
                    print(f"⚠️ award_buddy failed for {user_id} zone {zone_num}: {buddy_prize_result}")
            except Exception as e:
                print(f"❌ award_buddy exception for {user_id} zone {zone_num}: {e}")
                buddy_prize_result = None
        if nft_drop:
            nft_prize_result = await award_nft_prize(user_id, wallet)

        has_any_drop = nft_drop or buddy_drop
        final_embed  = build_run_complete_embed(updated_run, has_any_drop)

        save_expedition_run(
            discord_user_id = user_id,
            zone_num        = zone_num,
            cp              = updated_run["total_cp"],
            tokens          = updated_run["total_tokens"],
            nft             = nft_drop,
            buddy           = buddy_drop,
        )

        from database import get_player_rank
        exp_cp_total = get_player_rank(user_id).get("cp_total", 0)
        await assign_cp_role(user_id, exp_cp_total)

        entry_fee  = updated_run.get("entry_fee", 0)
        net_tokens = max(0, updated_run["total_tokens"] - entry_fee)
        tokens_paused = False
        if wallet and net_tokens > 0:
            from token_rewards import send_token_reward
            from algo_quota_guard import is_quota_blocked
            if await asyncio.to_thread(is_quota_blocked):
                # Don't fire an algod call into a known quota block (it would just
                # burn more quota and fail silently while we announce "+N tokens").
                tokens_paused = True
                print(f"[expedition] token payout of {net_tokens} to {wallet[:8]}... skipped — quota block active")
            else:
                note = f"Zappy Expedition reward - Zone {zone_num}"
                exp_txid = await asyncio.to_thread(send_token_reward, wallet, net_tokens, note)
                if exp_txid:
                    from algorand_lookup import bump_cached_asset_balance
                    from token_rewards import REWARD_TOKEN_ID as _RTID
                    bump_cached_asset_balance(wallet, _RTID, net_tokens)

        exp_channel = bot.get_channel(EXPEDITION_CHANNEL) if EXPEDITION_CHANNEL else bot.get_channel(CLASH_CHANNEL)
        if exp_channel:
            token_line = (f"⏸️ {net_tokens} tokens pending (Algorand rate-limited)"
                          if tokens_paused else f"🪙 +{net_tokens} tokens")
            momentum_line = ""
            if updated_run.get("momentum") is not None:
                from expedition_events import momentum_label
                momentum_line = f" · {momentum_label(updated_run['momentum'])}"
            public_embed = discord.Embed(
                title       = f"{ZONES[zone_num]['emoji']} Expedition Complete!",
                description = (
                    f"<@{user_id}> completed a **{ZONES[zone_num]['name']}** run "
                    f"with **{zappy.get('name', 'their Zappy')}**!\n"
                    f"⚡ +{updated_run['total_cp']} Exp CP · "
                    + token_line
                    + momentum_line
                    + (" · 🐾 **ZAPPY BUDDY FOUND!**" if buddy_drop else "")
                    + (" · 🎉 **NFT DROP!**" if nft_drop else "")
                ),
                color = ZONES[zone_num]["color"],
            )
            if zappy.get("image_url"):
                public_embed.set_image(url=zappy["image_url"])
            await exp_channel.send(embed=public_embed)

        final_embed.description = (
            f"⚡ **{updated_run['total_cp']} Expedition CP** earned\n"
            f"🪙 **{net_tokens} tokens** sent to your wallet\n"
            f"📦 Collection bonus: {updated_run['collection_bonus']['label']}"
        )

        await inter.followup.send(embed=final_embed, ephemeral=True)
        if buddy_prize_result and buddy_prize_result.get("success"):
            await inter.followup.send(buddy_prize_result["message"], ephemeral=True)
            await assign_buddy_finder_role(user_id)
        if nft_prize_result and nft_prize_result.get("success"):
            await inter.followup.send(nft_prize_result["message"], ephemeral=True)
        end_run(user_id)

    # ── Zone 5: typed beat routing ─────────────────────────────────────
    if zone_num == 5:
        async def send_next_beat(inter: discord.Interaction, run: dict):
            if run["complete"]:
                await finish_run(inter, run)
                return
            event      = run["events"][run["beat"]]
            beat_type  = event.get("beat_type", "narrative")
            image_path = f"./images/{event.get('image', '')}.png"
            files      = [discord.File(image_path)] if os.path.exists(image_path) else []

            if beat_type == "narrative":
                await inter.followup.send(embed=build_scene_embed(run),
                    view=ExpeditionView(run, on_narrative_choice), files=files, ephemeral=True)
            elif beat_type == "momentum":
                await inter.followup.send(embed=build_momentum_scene_embed(run),
                    view=MomentumView(run, on_momentum_choice), files=files, ephemeral=True)
            elif beat_type == "encounter":
                start_encounter(user_id)
                await inter.followup.send(embed=build_encounter_intro_embed(run), files=files, ephemeral=True)
                await send_encounter_round(inter, run)
            elif beat_type == "resource":
                await inter.followup.send(embed=build_resource_bet_embed(run),
                    view=ResourceView(run, on_resource_decision), files=files, ephemeral=True)
            elif beat_type == "press_luck":
                await inter.followup.send(embed=build_press_luck_embed(run),
                    view=PressLuckView(run, on_press_luck_decision), files=files, ephemeral=True)

        async def send_encounter_round(inter: discord.Interaction, run: dict):
            event  = run["events"][run["beat"]]
            estate = run["encounter_state"]
            rnd    = estate["round"]
            round_embed = discord.Embed(
                title       = f"⚔️ Round {rnd + 1} of 3  —  {event['guardian_name']}",
                description = event["round_prompts"][rnd],
                color       = 0xD85A30,
            )
            round_embed.add_field(name="Score",
                value=f"Wins: {estate['wins']}  ·  Losses: {rnd - estate['wins']}", inline=False)
            round_embed.set_footer(text="Pick which stat to use this round.")
            await inter.followup.send(embed=round_embed,
                view=EncounterView(run, on_encounter_round), ephemeral=True)

        async def on_narrative_choice(inter: discord.Interaction, choice_index: int):
            updated = advance_beat(user_id, choice_index)
            if not updated:
                await inter.followup.send("Something went wrong.", ephemeral=True); return
            await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
            await send_next_beat(inter, updated)

        async def on_momentum_choice(inter: discord.Interaction, choice_index: int):
            updated = advance_momentum_beat(user_id, choice_index)
            if not updated:
                await inter.followup.send("Something went wrong.", ephemeral=True); return
            await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
            await send_next_beat(inter, updated)

        async def on_encounter_round(inter: discord.Interaction, stat_choice: str):
            updated = advance_encounter_round(user_id, stat_choice)
            if not updated:
                await inter.followup.send("Something went wrong.", ephemeral=True); return
            last_log  = updated["encounter_state"]["log"][-1]
            round_num = last_log["round"]
            await inter.followup.send(embed=build_encounter_round_embed(
                updated, round_num, last_log["won"], last_log["flavor"]), ephemeral=True)
            if updated["encounter_state"]["complete"]:
                await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
                await send_next_beat(inter, updated)
            else:
                await send_encounter_round(inter, updated)

        async def on_resource_decision(inter: discord.Interaction, accept: bool):
            updated = advance_resource_beat(user_id, accept)
            if not updated:
                await inter.followup.send("Something went wrong.", ephemeral=True); return
            await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
            await send_next_beat(inter, updated)

        async def on_press_luck_decision(inter: discord.Interaction, gamble: bool):
            updated = advance_press_luck(user_id, gamble)
            if not updated:
                await inter.followup.send("Something went wrong.", ephemeral=True); return
            await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
            await finish_run(inter, updated)

        await send_next_beat(interaction, run)
        return

    # ── Zones 1-4: standard narrative flow (unchanged) ─────────────────
    async def on_choice(inter: discord.Interaction, choice_index: int):
        updated_run = advance_beat(user_id, choice_index)
        if not updated_run:
            await inter.followup.send("Something went wrong with your run.", ephemeral=True)
            return

        outcome_embed = build_outcome_embed(updated_run)
        await inter.followup.send(embed=outcome_embed, ephemeral=True)

        if updated_run["complete"]:
            await finish_run(inter, updated_run)
        else:
            scene_embed = build_scene_embed(updated_run)
            image_path  = f"./images/{updated_run['events'][updated_run['beat']].get('image', '')}.png"
            view        = ExpeditionView(updated_run, on_choice)
            files = [discord.File(image_path)] if os.path.exists(image_path) else []
            if files:
                await inter.followup.send(embed=scene_embed, view=view, files=files, ephemeral=True)
            else:
                await inter.followup.send(embed=scene_embed, view=view, ephemeral=True)

    # Post first beat
    scene_embed = build_scene_embed(run)
    image_path  = f"./images/{run['events'][0].get('image', '')}.png"
    view        = ExpeditionView(run, on_choice)
    files = [discord.File(image_path)] if os.path.exists(image_path) else []
    if files:
        await interaction.followup.send(embed=scene_embed, view=view, files=files, ephemeral=True)
    else:
        await interaction.followup.send(embed=scene_embed, view=view, ephemeral=True)


async def _get_claim_image_file(asset_id: int) -> discord.File | None:
    """
    Fetch the image for a claimed Zappy/NFT and return it as a discord.File
    ready to attach to the holder-channel announcement.
    Checks the cached ZAPPY_COLLECTION first (covers buddy-pool drops),
    then falls back to fetch_zappy_traits() for prize NFTs that aren't
    part of the tracked collection (Clash / Spark Jobs / Zone 5 prizes).
    Returns None if no image can be found or the download fails.
    """
    if not asset_id:
        return None

    import aiohttp, io

    image_url = None

    try:
        from zappy_collection import ZAPPY_COLLECTION
        entry = ZAPPY_COLLECTION.get(int(asset_id))
        if entry:
            image_url = entry.get("image_url")
    except Exception:
        pass

    if not image_url:
        try:
            zappy_data = await fetch_zappy_traits(int(asset_id))
            if zappy_data:
                image_url = zappy_data.get("image_url")
        except Exception as e:
            print(f"⚠️ Could not fetch traits for claim image (asset {asset_id}): {e}")

    if not image_url:
        return None

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(image_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
    except Exception as e:
        print(f"⚠️ Could not download claim image for asset {asset_id}: {e}")
        return None

    ext = os.path.splitext(image_url.split("?")[0])[1] or ".png"
    return discord.File(io.BytesIO(data), filename=f"zappy_{asset_id}{ext}")


@tree.command(name="claimnft", description="Claim a pending Zappy Buddy or NFT prize")
async def cmd_claimnft(interaction: discord.Interaction):
    if not check_expedition_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{EXPEDITION_CHANNEL}> for Expedition commands." if EXPEDITION_CHANNEL else "❌ Expedition commands are restricted.",
            ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)

    wallet = get_wallet(user_id)
    if not wallet:
        await interaction.followup.send("❌ Link your wallet first with `/link`.", ephemeral=True)
        return

    # Check buddy pool first, then NFT prizes
    result = await claim_buddy(user_id, wallet)
    if result is None:
        result = await claim_nft_prize(user_id, wallet)

    await interaction.followup.send(result["message"], ephemeral=True)

    # Announce publicly if successful
    if result.get("success"):
        channel = bot.get_channel(HOLDER_CHANNEL)
        if channel:
            claim_image = await _get_claim_image_file(result.get("asset_id"))
            image_kwargs = {"file": claim_image} if claim_image else {}
            if result.get("is_buddy"):
                await channel.send(
                    f"🐾 <@{user_id}> just claimed their Zappy Buddy: "
                    f"**{result['name']}**! They found a friend on their expedition. ⚡",
                    **image_kwargs,
                )
            elif result.get("source") == "clash":
                await channel.send(
                    f"🎁 <@{user_id}> just claimed their Clash champion NFT prize: "
                    f"**{result['name']}**! ⚡🏆",
                    **image_kwargs,
                )
            elif result.get("source") == "spark_jobs":
                await channel.send(
                    f"🎁 <@{user_id}> just claimed their Spark Jobs NFT prize: "
                    f"**{result['name']}**! ⚡💼",
                    **image_kwargs,
                )
            elif result.get("source") == "zappese":
                await channel.send(
                    f"🎁 <@{user_id}> just claimed their Zappese NFT prize: "
                    f"**{result['name']}**! ⚡📜",
                    **image_kwargs,
                )
            else:
                await channel.send(
                    f"🎉 <@{user_id}> just claimed their Zone 5 NFT prize: "
                    f"**{result['name']}**! 🏔️⚡",
                    **image_kwargs,
                )






@tree.command(name="addzappies", description="ADMIN - add newly minted Zappies to the collection")
@app_commands.describe(
    ids="Comma-separated ASA IDs e.g. 12345678,87654321",
    metadata_url="Optional: paste the IPFS metadata URL directly (for single ASA only)"
)
async def cmd_addzappies(interaction: discord.Interaction, ids: str, metadata_url: str | None = None):
    """Fetch and register new Zappy ASA IDs into the live collection."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    raw = [s.strip() for s in ids.replace(" ", "").split(",") if s.strip()]
    try:
        asset_ids = [int(x) for x in raw]
    except ValueError:
        await interaction.followup.send("Invalid format - use comma-separated ASA IDs.", ephemeral=True)
        return

    if len(asset_ids) > 50:
        await interaction.followup.send("Max 50 ASA IDs at once.", ephemeral=True)
        return

    if metadata_url and len(asset_ids) > 1:
        await interaction.followup.send("metadata_url can only be used with a single ASA ID.", ephemeral=True)
        return

    await interaction.followup.send(
        f"Processing {len(asset_ids)} Zappy/Zappies in the background. "
        f"Results will be posted here when done.", ephemeral=True
    )

    asyncio.create_task(_addzappies_background(interaction.channel, asset_ids, metadata_url))


async def _addzappies_background(channel, asset_ids: list, direct_metadata_url: str | None = None):
    """Background task for /addzappies — runs IPFS fetches without blocking Discord."""
    import aiohttp, base64, re
    from algorand_lookup import INDEXER_URL
    from zappy_collection import ZAPPY_COLLECTION, ZAPPY_ASSET_IDS

    IPFS_GATEWAYS = [
        "https://ipfs-pera.algonode.dev/ipfs/",
        "https://ipfs.algonode.dev/ipfs/",
        "https://gateway.pinata.cloud/ipfs/",
        "https://ipfs.io/ipfs/",
        "https://dweb.link/ipfs/",
        "https://w3s.link/ipfs/",
    ]

    def _encode_varint(n):
        buf = []
        while True:
            towrite = n & 0x7f
            n >>= 7
            if n:
                buf.append(towrite | 0x80)
            else:
                buf.append(towrite)
                break
        return bytes(buf)

    def _decode_arc19(asset_url, reserve_address):
        try:
            from algosdk import encoding as algo_encoding
            match = re.search(r'\{ipfscid:(\d+):([^:]+):([^:]+):([^}]+)\}', asset_url)
            if not match:
                return None
            version   = int(match.group(1))
            codec_str = match.group(2)
            hash_type = match.group(4)
            digest    = algo_encoding.decode_address(reserve_address)
            if version == 0:
                import base58
                return base58.b58encode(bytes([0x12, 0x20]) + digest).decode()
            codec_map = {"raw": 0x55, "dag-pb": 0x70}
            hash_map  = {"sha2-256": 0x12}
            multihash = _encode_varint(hash_map.get(hash_type, 0x12)) + _encode_varint(len(digest)) + digest
            cid_bytes = _encode_varint(1) + _encode_varint(codec_map.get(codec_str, 0x55)) + multihash
            b32 = base64.b32encode(cid_bytes).decode().lower()
            return 'b' + b32.rstrip('=')
        except Exception as e:
            print(f"ARC19 decode error: {e}")
            return None

    added   = []
    skipped = []
    failed  = []

    # Pre-check Supabase for any asset_ids that already have traits.
    # This prevents Railway (which can't reach IPFS) from overwriting good
    # trait data that was inserted manually via the importer tool.
    supabase_has_traits = set()
    try:
        from database import get_supabase
        _db = get_supabase()
        _rows = _db.table("extra_zappies").select("asset_id,background").in_("asset_id", asset_ids).execute()
        for _row in (_rows.data or []):
            if _row.get("background"):
                supabase_has_traits.add(int(_row["asset_id"]))
    except Exception as _e:
        print(f"⚠️ Supabase pre-check failed (non-fatal): {_e}")

    async with aiohttp.ClientSession() as session:
        for asset_id in asset_ids:
            # Skip if Supabase already has traits for this Zappy
            if asset_id in supabase_has_traits:
                # Still load into live memory if not already there
                if asset_id not in ZAPPY_ASSET_IDS:
                    try:
                        from database import get_supabase
                        _db = get_supabase()
                        _r = _db.table("extra_zappies").select("*").eq("asset_id", asset_id).execute()
                        if _r.data:
                            row = _r.data[0]
                            ZAPPY_COLLECTION[asset_id] = {
                                "name": row["name"], "unit_name": row["unit_name"],
                                "image_url": row["image_url"], "background": row["background"],
                                "body": row["body"], "earring": row["earring"],
                                "eyes": row["eyes"], "eyewear": row["eyewear"],
                                "head": row["head"], "mouth": row["mouth"], "skin": row["skin"],
                            }
                            ZAPPY_ASSET_IDS.add(asset_id)
                            added.append((asset_id, row["name"], ZAPPY_COLLECTION[asset_id]))
                            try:
                                import algorand_lookup
                                algorand_lookup._zappy_cache.pop(asset_id, None)
                            except Exception:
                                pass
                    except Exception as _e:
                        print(f"⚠️ Could not load {asset_id} from Supabase: {_e}")
                else:
                    skipped.append(asset_id)
                continue

            # Skip if already in live memory with traits
            if asset_id in ZAPPY_ASSET_IDS:
                existing = ZAPPY_COLLECTION.get(asset_id, {})
                if any([existing.get("background"), existing.get("body"), existing.get("skin")]):
                    skipped.append(asset_id)
                    continue

            try:
                url = f"{INDEXER_URL}/v2/assets/{asset_id}"
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        failed.append((asset_id, f"indexer {resp.status}"))
                        continue
                    data   = await resp.json()
                    params = data.get("asset", {}).get("params", {})

                name      = params.get("name", f"Zappy #{asset_id}")
                unit_name = params.get("unit-name", "")
                asset_url = params.get("url", "")
                reserve   = params.get("reserve", "")

                traits    = {}
                image_url = ""
                metadata_url = None

                # Use directly provided URL if given (bypasses gateway issues)
                if direct_metadata_url and len(asset_ids) == 1:
                    metadata_url = direct_metadata_url.split("#")[0].split("?")[0]
                elif asset_url.startswith("template-ipfs://") and reserve:
                    cid = _decode_arc19(asset_url, reserve)
                    if cid:
                        metadata_url = f"https://ipfs.io/ipfs/{cid}"
                elif asset_url.startswith("ipfs://"):
                    cid = asset_url.replace("ipfs://", "").split("#")[0]
                    metadata_url = f"https://ipfs.io/ipfs/{cid}"
                elif asset_url.startswith("https://") or asset_url.startswith("http://"):
                    # Strip fragment AND query params — just want the base metadata URL
                    base_url = asset_url.split("#")[0].split("?")[0]
                    metadata_url = base_url

                if metadata_url:
                    cid_part = metadata_url.split("/ipfs/")[-1] if "/ipfs/" in metadata_url else ""
                    # For direct HTTPS URLs, try original first then gateways
                    # For template-ipfs, try all gateways
                    if asset_url.startswith("https://") or asset_url.startswith("http://"):
                        fetch_urls = [metadata_url] + ([gw + cid_part for gw in IPFS_GATEWAYS if cid_part] if cid_part else [])
                    else:
                        fetch_urls = [gw + cid_part for gw in IPFS_GATEWAYS if cid_part] if cid_part else [metadata_url]

                    for fetch_url in fetch_urls:
                        try:
                            async with session.get(
                                fetch_url,
                                timeout=aiohttp.ClientTimeout(total=30),
                                headers={"User-Agent": "Mozilla/5.0"}
                            ) as resp:
                                if resp.status == 200:
                                    metadata = await resp.json(content_type=None)

                                    def _to_props(raw):
                                        if not raw:
                                            return {}
                                        if isinstance(raw, list):
                                            return {
                                                (p.get("trait_type") or p.get("name")): p.get("value")
                                                for p in raw if p.get("trait_type") or p.get("name")
                                            }
                                        return raw

                                    _merged = {**_to_props(metadata.get("properties")), **_to_props(metadata.get("attributes"))}
                                    _lookup = {k.lower(): v for k, v in _merged.items()}

                                    def _prop(key, default=""):
                                        return _lookup.get(key.lower(), default)

                                    traits = {
                                        "background": _prop("Background"),
                                        "body":       _prop("Body"),
                                        "earring":    _prop("Earring", "None"),
                                        "eyes":       _prop("Eyes"),
                                        "eyewear":    _prop("Eyewear", "None"),
                                        "head":       _prop("Head"),
                                        "mouth":      _prop("Mouth"),
                                        "skin":       _prop("Skin"),
                                    }
                                    raw_img = metadata.get("image", "")
                                    if raw_img.startswith("ipfs://"):
                                        img_cid = raw_img.replace("ipfs://", "").split("/")[0]
                                        # Subdomain format (not path-style) — Discord's embed
                                        # unfurler needs this to get a correct content-type header.
                                        image_url = f"https://{img_cid}.ipfs.dweb.link"
                                    elif raw_img.startswith("https://"):
                                        image_url = raw_img
                                    if not image_url and asset_url.startswith("https://") or asset_url.startswith("http://"):
                                        image_url = asset_url.split("#")[0]
                                    break
                        except Exception:
                            continue

                entry = {
                    "name": name, "unit_name": unit_name, "image_url": image_url,
                    "background": traits.get("background", ""),
                    "body":       traits.get("body", ""),
                    "earring":    traits.get("earring", "None"),
                    "eyes":       traits.get("eyes", ""),
                    "eyewear":    traits.get("eyewear", "None"),
                    "head":       traits.get("head", ""),
                    "mouth":      traits.get("mouth", ""),
                    "skin":       traits.get("skin", ""),
                }
                ZAPPY_COLLECTION[asset_id] = entry
                ZAPPY_ASSET_IDS.add(asset_id)
                added.append((asset_id, name, entry))

                # fetch_zappy_traits() caches results forever in algorand_lookup._zappy_cache.
                # If /stats was ever run on this asset before this fix, that stale
                # (image-less / trait-less) result would otherwise stick around until
                # a bot restart. Evict it now so the next /stats call reflects this update.
                try:
                    import algorand_lookup
                    algorand_lookup._zappy_cache.pop(asset_id, None)
                except Exception:
                    pass

            except Exception as e:
                failed.append((asset_id, str(e)[:80]))

    # Persist to Supabase
    if added:
        try:
            from database import get_supabase
            db = get_supabase()
            for asset_id, name, entry in added:
                db.table("extra_zappies").upsert({
                    "asset_id":   asset_id,
                    "name":       entry["name"],
                    "unit_name":  entry["unit_name"],
                    "image_url":  entry["image_url"],
                    "background": entry["background"],
                    "body":       entry["body"],
                    "earring":    entry["earring"],
                    "eyes":       entry["eyes"],
                    "eyewear":    entry["eyewear"],
                    "head":       entry["head"],
                    "mouth":      entry["mouth"],
                    "skin":       entry["skin"],
                }).execute()
        except Exception as e:
            await channel.send(f"⚠️ Supabase persist failed: {e}")

    # Post results
    lines = ["**Zappy Import Complete**"]
    if added:
        lines.append(f"Added {len(added)}:")
        for asset_id, name, _ in added:
            has_traits = bool(ZAPPY_COLLECTION.get(asset_id, {}).get("background"))
            lines.append(f"  {name} ({asset_id}) {'✅' if has_traits else '⚠️ no traits'}")
    if skipped:
        lines.append(f"Already in collection: {len(skipped)}")
    if failed:
        lines.append(f"Failed: {len(failed)}")
        for asset_id, reason in failed:
            lines.append(f"  {asset_id} - {reason}")

    await channel.send("\n".join(lines))



@tree.command(name="settraits", description="ADMIN - manually set traits for a Zappy")
@app_commands.describe(
    asset_id   = "The ASA ID",
    background = "Background trait",
    body       = "Body trait",
    earring    = "Earring trait (or None)",
    eyes       = "Eyes trait",
    eyewear    = "Eyewear trait (or None)",
    head       = "Head trait",
    mouth      = "Mouth trait",
    skin       = "Skin trait",
    image_url  = "Full IPFS image URL (optional)"
)
async def cmd_settraits(
    interaction: discord.Interaction,
    asset_id:    int,
    background:  str,
    body:        str,
    eyes:        str,
    head:        str,
    mouth:       str,
    skin:        str,
    earring:     str = "None",
    eyewear:     str = "None",
    image_url:   str = "",
):
    """Manually set traits for a Zappy — bypasses IPFS."""
    if interaction.user.id != interaction.guild.owner_id:
        await interaction.response.send_message("Admin only.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    from zappy_collection import ZAPPY_COLLECTION, ZAPPY_ASSET_IDS
    from database import get_supabase

    # Get name from indexer if not already known
    name = ZAPPY_COLLECTION.get(asset_id, {}).get("name", f"Zappy #{asset_id}")
    unit_name = ZAPPY_COLLECTION.get(asset_id, {}).get("unit_name", "")

    entry = {
        "name":       name,
        "unit_name":  unit_name,
        "image_url":  image_url,
        "background": background,
        "body":       body,
        "earring":    earring,
        "eyes":       eyes,
        "eyewear":    eyewear,
        "head":       head,
        "mouth":      mouth,
        "skin":       skin,
    }

    # Update live collection
    ZAPPY_COLLECTION[asset_id] = entry
    ZAPPY_ASSET_IDS.add(asset_id)

    # Persist to Supabase
    try:
        db = get_supabase()
        db.table("extra_zappies").upsert({
            "asset_id": asset_id,
            **entry,
        }).execute()
        await interaction.followup.send(
            f"✅ Traits set for **{name}** (`{asset_id}`)\n"
            f"Background: {background} | Body: {body} | Skin: {skin}\n"
            f"Eyes: {eyes} | Head: {head} | Mouth: {mouth}\n"
            f"Earring: {earring} | Eyewear: {eyewear}",
            ephemeral=True
        )
    except Exception as e:
        await interaction.followup.send(f"Live cache updated but Supabase failed: {e}", ephemeral=True)



@tree.command(name="exprank", description="View the Expedition leaderboard")
async def cmd_exprank(interaction: discord.Interaction):
    """Show top expedition players."""
    top = get_expedition_leaderboard(10)

    if not check_expedition_channel(interaction):
        await interaction.response.send_message(
            f"❌ Use <#{EXPEDITION_CHANNEL}> for Expedition commands." if EXPEDITION_CHANNEL else "❌ Expedition commands are restricted.",
            ephemeral=True
        )
        return

    if not top:
        await interaction.response.send_message(
            "No expeditions completed yet - be the first!", ephemeral=False
        )
        return

    medals = ["🥇", "🥈", "🥉"] + ["  " for _ in range(10)]
    lines  = ["**⚡ Expedition Leaderboard**", ""]

    for i, player in enumerate(top):
        uid = player["discord_user_id"]
        cp  = player["exp_cp_total"]
        runs = player["runs_completed"]
        try:
            member = interaction.guild.get_member(int(uid))
            name   = member.display_name if member else f"Explorer {uid[:6]}"
        except Exception:
            name = f"Explorer {uid[:6]}"
        lines.append(f"{medals[i]} **{name}** - {cp:,} Exp CP · {runs} runs")

    await interaction.response.send_message("\n".join(lines), ephemeral=False)





# ─────────────────────────────────────────────
# Role management helpers
# ─────────────────────────────────────────────

async def assign_streak_role(discord_user_id: str, streak_days: int):
    """Assign the highest earned streak role, remove lower ones."""
    try:
        guild  = bot.get_guild(GUILD_ID)
        member = guild.get_member(int(discord_user_id))
        if not member:
            return

        # Find the highest role they qualify for
        earned_role_id = None
        for days, role_id in STREAK_ROLES:
            if streak_days >= days:
                earned_role_id = role_id

        # Remove all streak roles first
        all_streak_role_ids = [r for _, r in STREAK_ROLES]
        roles_to_remove = [guild.get_role(r) for r in all_streak_role_ids
                           if guild.get_role(r) in member.roles]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason="Streak role update")

        # Assign the earned role
        if earned_role_id:
            role = guild.get_role(earned_role_id)
            if role:
                await member.add_roles(role, reason=f"{streak_days}-day streak milestone")
    except Exception as e:
        print(f"Error assigning streak role: {e}")


async def assign_cp_role(discord_user_id: str, cp_total: int):
    """Assign the highest earned CP milestone role."""
    try:
        guild  = bot.get_guild(GUILD_ID)
        member = guild.get_member(int(discord_user_id))
        if not member:
            return

        earned_role_id = None
        for threshold, role_id in CP_ROLES:
            if cp_total >= threshold:
                earned_role_id = role_id

        # Remove all CP roles first
        all_cp_role_ids = [r for _, r in CP_ROLES]
        roles_to_remove = [guild.get_role(r) for r in all_cp_role_ids
                           if guild.get_role(r) in member.roles]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason="CP role update")

        if earned_role_id:
            role = guild.get_role(earned_role_id)
            if role:
                await member.add_roles(role, reason=f"{cp_total} CP milestone")
    except Exception as e:
        print(f"Error assigning CP role: {e}")


async def assign_spark_role(interaction: discord.Interaction, spark_count: int):
    """Assign Spark Holder (1-5) or Spark Family (6+) based on how many Sparks the user owns.
    Takes the live interaction so guild/member come straight from Discord's
    gateway payload — no cache lookup or fetch_guild/fetch_member needed."""
    try:
        guild = interaction.guild
        if not guild:
            print("Error assigning Spark role: interaction has no guild (DM context?)")
            return

        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        if not member:
            print(f"Error assigning Spark role: could not resolve member {interaction.user.id}")
            return

        earned_role_id = None
        for threshold, role_id in SPARK_ROLES:
            if spark_count >= threshold:
                earned_role_id = role_id

        # Remove all Spark roles first
        all_spark_role_ids = [r for _, r in SPARK_ROLES]
        roles_to_remove = [guild.get_role(r) for r in all_spark_role_ids
                           if guild.get_role(r) in member.roles]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason="Spark holding update")

        if earned_role_id:
            role = guild.get_role(earned_role_id)
            if role:
                await member.add_roles(role, reason=f"{spark_count} Spark(s) held")
    except Exception as e:
        print(f"Error assigning Spark role: {e}")


async def assign_champion_role(discord_user_id: str):
    """Assign Clash Champion role, stripping it from any current holder first."""
    try:
        guild  = bot.get_guild(GUILD_ID)
        member = guild.get_member(int(discord_user_id))
        if not member:
            return
        role = guild.get_role(ROLE_CLASH_CHAMPION)
        if role:
            # Strip from anyone who currently holds it
            for existing in list(role.members):
                if existing.id != member.id:
                    await existing.remove_roles(role, reason="New Clash Champion crowned")
            await member.add_roles(role, reason="Bracket champion")
    except Exception as e:
        print(f"Error assigning champion role: {e}")


async def remove_champion_role(discord_user_id: str):
    """Remove Clash Champion role when cooldown expires."""
    try:
        guild  = bot.get_guild(GUILD_ID)
        member = guild.get_member(int(discord_user_id))
        if not member:
            return
        role = guild.get_role(ROLE_CLASH_CHAMPION)
        if role and role in member.roles:
            await member.remove_roles(role, reason="Champion cooldown expired")
    except Exception as e:
        print(f"Error removing champion role: {e}")


async def assign_buddy_finder_role(discord_user_id: str):
    """Assign Zappy Buddy Finder role."""
    try:
        guild  = bot.get_guild(GUILD_ID)
        member = guild.get_member(int(discord_user_id))
        if not member:
            return
        role = guild.get_role(ROLE_BUDDY_FINDER)
        if role and role not in member.roles:
            await member.add_roles(role, reason="Found a Zappy Buddy on expedition")
    except Exception as e:
        print(f"Error assigning buddy finder role: {e}")



@tasks.loop(minutes=2)
async def quota_warning_watcher():
    """
    Checks Supabase every 2 minutes for a pending AlgoNode quota warning
    (set by algo_quota_guard.record_call() once today's tracked AlgoNode
    call count crosses the warning threshold) and DMs the server owner.

    Note: this counter only sees calls this bot's own code makes (payouts,
    wallet lookups) — it can't see Discord's own image-embed fetches
    against the same AlgoNode quota, so real usage may be higher than
    what gets reported here. Treat the DM as an early warning, not a
    precise total.
    """
    try:
        from algo_quota_guard import pop_warning_if_due, flush_call_count
        # Writes any Algorand calls counted in memory (record_call batches
        # them), then reads the row only if that crossed the warning line.
        await asyncio.to_thread(flush_call_count)
        count = await asyncio.to_thread(pop_warning_if_due)
        if count is None:
            return

        channel = bot.get_channel(CLASH_CHANNEL)
        guild = channel.guild if channel else bot.get_guild(GUILD_ID)
        if not guild or not guild.owner_id:
            print(f"[quota_warning_watcher] Threshold crossed ({count} calls) but couldn't resolve guild owner to DM.")
            return

        owner = await bot.fetch_user(guild.owner_id)
        await owner.send(
            f"⚠️ **AlgoNode quota warning** — tracked Algorand calls today: **{count:,}** "
            f"(warning threshold: 150,000 of AlgoNode's ~200,000/day free-tier cap).\n\n"
            f"This count only includes payouts/wallet-lookup calls this bot makes directly — "
            f"it doesn't include Discord's own image-embed fetches against the same quota, "
            f"so real usage may already be higher. Worth checking Railway logs / easing off "
            f"non-essential Algorand calls for the rest of today."
        )
        print(f"[quota_warning_watcher] Sent quota warning DM to owner ({count} calls today).")
    except Exception as e:
        print(f"[quota_warning_watcher] error: {e}")


@quota_warning_watcher.before_loop
async def before_quota_warning_watcher():
    await bot.wait_until_ready()


@tasks.loop(minutes=1)
async def session_scheduler():
    """Checks every minute and triggers session events at the right time."""
    global active_bracket_id, registration_open

    # Sessions run on Central wall-clock time (DST-aware), not fixed UTC hours.
    now          = datetime.now(SESSION_TZ)
    current_hour = now.hour
    current_min  = now.minute
    today        = now.date().isoformat()

    channel = bot.get_channel(CLASH_CHANNEL)
    if not channel:
        return

    # Use a set to track which events have fired today so they don't double-trigger
    if not hasattr(session_scheduler, "_fired"):
        session_scheduler._fired = set()

    # Reset fired set each new day
    fire_key_prefix = today

    def already_fired(key):
        return f"{fire_key_prefix}:{key}" in session_scheduler._fired

    def mark_fired(key):
        session_scheduler._fired.add(f"{fire_key_prefix}:{key}")
        # Clean up old keys
        session_scheduler._fired = {k for k in session_scheduler._fired if k.startswith(today)}

    # Morning open - 9:00 AM Central
    if (current_hour, current_min) == (MORNING_OPEN.hour, MORNING_OPEN.minute) and not already_fired("morning_open"):
        mark_fired("morning_open")
        await open_registration("morning", channel)

    # Morning close - 9:30 AM Central
    elif (current_hour, current_min) == (MORNING_CLOSE.hour, MORNING_CLOSE.minute) and not already_fired("morning_close"):
        mark_fired("morning_close")
        await close_and_resolve(channel)

    # Evening open - 7:00 PM Central
    elif (current_hour, current_min) == (EVENING_OPEN.hour, EVENING_OPEN.minute) and not already_fired("evening_open"):
        mark_fired("evening_open")
        await open_registration("evening", channel)

    # Evening close - 7:30 PM Central
    elif (current_hour, current_min) == (EVENING_CLOSE.hour, EVENING_CLOSE.minute) and not already_fired("evening_close"):
        mark_fired("evening_close")
        await close_and_resolve(channel)


async def open_registration(session: str, channel: discord.TextChannel):
    """Open bracket registration for a session."""
    global active_bracket_id, registration_open

    bracket_id = get_bracket_id(session)
    active_bracket_id = bracket_id
    registration_open = True

    session_name = "☀️ Morning" if session == "morning" else "🌙 Night"
    # Discord timestamp tag: each reader sees it in their own timezone.
    emoji_time = f"<t:{int(datetime.now(timezone.utc).timestamp())}:t>"

    if session == "evening":
        await channel.send(
            f"@everyone\n"
            f"⚡ **ZAPPY CLASH - {session_name} Bracket is OPEN!**\n"
            f"\n"
            f"Registration is open for **30 minutes** ({emoji_time}).\n"
            f"Use `/clash` to enter your Zappy!\n"
            f"\n"
            f"Tonight's Night session has a **1.25x CP multiplier** on all wins. 🔥"
        )
    else:
        await channel.send(
            f"@everyone\n"
            f"⚡ **ZAPPY CLASH - {session_name} Bracket is OPEN!**\n"
            f"\n"
            f"Registration is open for **30 minutes** ({emoji_time}).\n"
            f"Use `/clash` to enter your Zappy!"
        )


async def close_and_resolve(channel: discord.TextChannel):
    """Close registration and run the full bracket."""
    global active_bracket_id, registration_open

    registration_open = False
    bracket_id = active_bracket_id

    # Drop stored entry-card message refs for this bracket — no more swaps
    # possible once registration is closed, so nothing left to track.
    for key in [k for k in _entry_card_messages if k[1] == bracket_id]:
        del _entry_card_messages[key]

    entries = await asyncio.to_thread(get_bracket_entries, bracket_id)
    n = len(entries)

    # Track every Spark ASA that entered this bracket — XP awarded once at the end
    spark_participant_ids = {e["spark_asa"] for e in entries if e.get("spark_asa")}
    champion_spark_asa = None  # set if/when a champion is crowned

    if n < 2:
        await channel.send(
            f"⚠️ Not enough players registered ({n}/2 minimum). Bracket cancelled. "
            f"Come back next session!"
        )
        active_bracket_id = None
        return

    await channel.send(
        f"🔒 **Registration closed!** {n} Zappies entered the bracket.\n"
        f"⚡ Fights starting in 30 seconds..."
    )

    await asyncio.sleep(30)

    # ── Chaos Modifiers ───────────────────────────────────────────────────────
    active_modifiers  = []
    oracle_embed_data = None
    freaky_swap       = None
    entries_for_seeding = entries  # fallback: use original order if chaos fails

    try:
        from database import get_supabase, get_player_rank as _get_rank
        db = get_supabase()

        participant_list = []
        for e in entries:
            cp = _get_rank(e["discord_user_id"]).get("cp_total", 0)
            participant_list.append({
                "user_id":    e["discord_user_id"],
                "asset_id":   e["asset_id"],
                "zappy_name": e.get("unit_name") or e.get("name") or f"ASA {e['asset_id']}",
                "cp":         cp,
            })

        chaos = apply_all_modifiers(db, participant_list)
        active_modifiers  = chaos["active_modifiers"]
        oracle_embed_data = chaos["oracle_embed"]
        freaky_swap       = chaos["freaky_friday_swap"]
        modified_parts    = chaos["participants"]

        # Post oracle embed BEFORE bracket seedings drop
        if oracle_embed_data:
            oracle_embed = discord.Embed(
                title       = oracle_embed_data["title"],
                description = oracle_embed_data["description"],
                color       = oracle_embed_data["color"],
            )
            oracle_embed.set_footer(text=oracle_embed_data["footer"]["text"])
            await channel.send(embed=oracle_embed)
            await asyncio.sleep(4)

        # Post modifier announcements (Gravity Flip, Equalizer)
        for announcement in chaos["announcements"]:
            await channel.send(announcement)
            await asyncio.sleep(2)

        # Freaky Friday reveal — posted NOW so people can react before fights start
        if freaky_swap and freaky_swap[0]:
            await channel.send(freaky_friday_reveal(freaky_swap[0], freaky_swap[1]))
            await asyncio.sleep(2)

        # Remap entries to use chaos-modified CP for seeding
        cp_override = {p["asset_id"]: p["cp"] for p in modified_parts}
        for e in entries:
            e["_chaos_cp"] = cp_override.get(e["asset_id"], 0)
        entries_for_seeding = sorted(entries, key=lambda x: x["_chaos_cp"], reverse=True)

    except Exception as chaos_err:
        print(f"⚠️ Chaos modifiers skipped due to error: {chaos_err}")
        entries_for_seeding = entries  # bracket runs normally, no modifiers
    # ─────────────────────────────────────────────────────────────────────────

    # Build display name lookup
    guild = bot.get_guild(GUILD_ID)
    def get_display_name(discord_user_id):
        try:
            member = guild.get_member(int(discord_user_id))
            return member.display_name if member else f"Player {str(discord_user_id)[:4]}"
        except Exception:
            return f"Player {str(discord_user_id)[:4]}"

    # Seed bracket using (possibly chaos-modified) ordering
    matchups = seed_bracket(entries_for_seeding)

    # Show bracket with modifier tags
    modifier_tag = ""
    if "gravity_flip" in active_modifiers:
        modifier_tag = " · 🌀 GRAVITY FLIP"
    elif "equalizer" in active_modifiers:
        modifier_tag = " · ⚖️ EQUALIZER"
    if "freaky_friday" in active_modifiers:
        modifier_tag += " · 🔀 FREAKY FRIDAY"

    bracket_lines = [f"⚡ **BRACKET START** - {n} fighters, {len(matchups)} first-round matchups!{modifier_tag}\n"]
    for i, entry in enumerate(entries_for_seeding):
        zappy_name  = entry.get("unit_name") or entry.get("name") or f"ASA {entry['asset_id']}"
        player_name = get_display_name(entry["discord_user_id"])
        bracket_lines.append(f"#{i+1} **{zappy_name}** · {player_name}")
    await channel.send("\n".join(bracket_lines))

    # Run all rounds
    current_round = matchups
    round_num = 1
    cp_multiplier = 1.25 if "evening" in bracket_id else 1.0

    while len(current_round) > 0:
        next_round = []
        # Count actual players remaining (byes count as 1 each)
        players_left = sum(2 if m[1] is not None else 1 for m in current_round)
        if players_left > 8:
            round_label = f"Round of {players_left}"
        elif players_left > 4:
            round_label = "Quarterfinals"
        elif players_left > 2:
            round_label = "Semifinals"
        else:
            round_label = "FINAL"
        await channel.send(f"\n🔔 **{round_label}**\n")
        await asyncio.sleep(3)

        for matchup in current_round:
            player_a, player_b = matchup

            # Handle byes
            if player_b is None:
                try:
                    bye_member = interaction.guild.get_member(int(player_a['discord_user_id'])) if hasattr(interaction, 'guild') else None
                    bye_name = bye_member.display_name if bye_member else f"<@{player_a['discord_user_id']}>"
                except Exception:
                    bye_name = f"<@{player_a['discord_user_id']}>"
                await channel.send(f"🎯 **{bye_name}** advances with a bye.")
                next_round.append(player_a)
                continue

            # Fetch Zappy data — use collection table for consistent stats
            from zappy_collection import ZAPPY_COLLECTION
            from algorand_lookup import HERO_ASSET_IDS, COLLAB_ASSET_IDS, HERO_IMAGES, COLLAB_IMAGES
            from stats_engine import calculate_stats, get_hero_stats, get_collab_stats, get_king_stats

            KING_ASA = 3562991430

            def _get_fighter_data(asset_id):
                # ── King Zappy #1200 — boosted stats + Royal Decree ──
                if asset_id == KING_ASA:
                    king_data = get_king_stats(asset_id)
                    if king_data:
                        entry = ZAPPY_COLLECTION.get(asset_id, {})
                        return {
                            "asset_id":  asset_id,
                            "name":      entry.get("name", "Zappy #1200"),
                            "unit_name": entry.get("unit_name", "ZAPP1200"),
                            "image_url": entry.get("image_url", ""),
                            "stats":     king_data,
                            "traits":    entry,
                        }

                # ── Heroes — hardcoded stats, not in ZAPPY_COLLECTION ──
                if asset_id in HERO_ASSET_IDS:
                    hero_type = HERO_ASSET_IDS[asset_id]
                    hero_data = get_hero_stats(hero_type)
                    if hero_data:
                        return {
                            "asset_id":  asset_id,
                            "name":      f"Zappy Hero — {hero_type}",
                            "unit_name": hero_type,
                            "image_url": HERO_IMAGES.get(hero_type, ""),
                            "stats":     hero_data,
                            "traits":    {"hero_type": hero_type},
                        }

                # ── Collabs — hardcoded stats, not in ZAPPY_COLLECTION ──
                if asset_id in COLLAB_ASSET_IDS:
                    collab_type = COLLAB_ASSET_IDS[asset_id]
                    collab_data = get_collab_stats(collab_type)
                    if collab_data:
                        return {
                            "asset_id":  asset_id,
                            "name":      f"{collab_type}",
                            "unit_name": collab_type,
                            "image_url": COLLAB_IMAGES.get(collab_type, ""),
                            "stats":     collab_data,
                            "traits":    {"collab_type": collab_type},
                        }

                # ── Regular Zappies — look up in collection ──
                entry = ZAPPY_COLLECTION.get(asset_id)
                if not entry:
                    return None
                traits = {
                    "background": entry.get("background",""),
                    "body":       entry.get("body",""),
                    "earring":    entry.get("earring","None"),
                    "eyes":       entry.get("eyes",""),
                    "eyewear":    entry.get("eyewear","None"),
                    "head":       entry.get("head",""),
                    "mouth":      entry.get("mouth",""),
                    "skin":       entry.get("skin",""),
                }
                stats = calculate_stats(traits)
                return {
                    "asset_id":  asset_id,
                    "name":      entry.get("name", f"Zappy #{asset_id}"),
                    "unit_name": entry.get("unit_name",""),
                    "image_url": entry.get("image_url",""),
                    "stats":     stats,
                    "traits":    traits,
                }

            zappy_a = _get_fighter_data(player_a["asset_id"])
            zappy_b = _get_fighter_data(player_b["asset_id"])

            # Fallback to live fetch if not in collection
            if not zappy_a:
                zappy_a = await fetch_zappy_traits(player_a["asset_id"])
            if not zappy_b:
                zappy_b = await fetch_zappy_traits(player_b["asset_id"])

            if not zappy_a or not zappy_b:
                await channel.send("⚠️ Couldn't load one fighter's stats - skipping this matchup.")
                continue

            fighter_a = build_fighter(zappy_a)
            fighter_b = build_fighter(zappy_b)

            # Attach Spark data from bracket entry (set at /clash registration)
            fighter_a.spark_asset_id = player_a.get("spark_asa")
            fighter_a.spark_type     = player_a.get("spark_type")
            fighter_a.spark_tier     = player_a.get("spark_tier") or 0
            fighter_b.spark_asset_id = player_b.get("spark_asa")
            fighter_b.spark_type     = player_b.get("spark_type")
            fighter_b.spark_tier     = player_b.get("spark_tier") or 0

            # Run the battle
            result = resolve_battle(fighter_a, fighter_b)

            # Get player display names for this matchup
            name_a = get_display_name(player_a["discord_user_id"])
            name_b = get_display_name(player_b["discord_user_id"])

            # -- Pre-fight: two embeds, one per fighter, VS in between --
            COMBO_DESCS = {
                "⚡ Storm Caller":        "Lightning earring + Chroma background — VLT and SPK surge. High risk, high reward.",
                "🛡️ Iron Shell":          "Armor body + Celeste/Cloudy/X-ray/Pastel skin — absorbs one lethal hit completely. Tough to put down.",
                "🎲 Lucky Fool":          "Pissed/Dead/Dizzy eyes + Green/Orange/Yellow background — massive SPK boost. The upset machine.",
                "👑 Zappy Prime":         "Chroma background + Chroma skin — all stats elevated. A well-rounded fighter.",
                "👑 Royal Command":       "Royal Robe body + Crown or Laurel Crown head — all stats boosted. Commands the battlefield.",
                "💀 Chaos Agent":         "Naked body + Dead eyes — unpredictable and dangerous. Thrives in disorder.",
                "🔥 Firebrand":           "Fiery Companion head + Red background or Crimson skin — VLT amplified. Aggression is the strategy.",
                "🥇 Gold Standard":       "Gold skin + any Suit body — solid across the board. Consistent performer.",
                "📡 Signal Lost":         "Cloudy skin + Dead eyes — signal scrambled. Frustrating wall to fight through.",
                "💀 Nothing Left to Lose": "Zombie skin + Naked body — nothing to protect, nothing to lose. Poison hits twice as hard.",
            }

            def _build_fighter_embed(fighter, player_name):
                val = (
                    f"⚡ VLT {fighter.VLT} · 🛡️ INS {fighter.INS} · 🎲 SPK {fighter.SPK}"
                )
                if fighter.combo:
                    # combo can be a single name or stacked ("A + B") if two
                    # combos fired on the same Zappy — look up each piece.
                    combo_parts = [c.strip() for c in fighter.combo.split(" + ")]
                    descs = [COMBO_DESCS[c] for c in combo_parts if c in COMBO_DESCS]
                    val += f"\n✨ **{fighter.combo}**"
                    if descs:
                        val += f" — {' / '.join(descs)}"
                for ab in fighter.abilities:
                    if isinstance(ab, dict):
                        val += f"\n⚡ **{ab.get('name','Ability')}** — {ab.get('desc','')}"
                if fighter.spark_type and fighter.spark_tier > 0:
                    tier_names = {1: "Spark", 2: "Flare", 3: "Blaze"}
                    spark_ability_map = {
                        "zolt":   {1: "⚡ Crit → +15 flat damage",      2: "⚡ Crit → +25 flat damage",      3: "⚡ Crit → +35 damage + crit 2.5×"},
                        "scorch": {1: "🔥 Opp ability → VLT −10",        2: "🔥 Opp ability → VLT −15",        3: "🔥 Opp ability → VLT −20, SPK −10"},
                        "jinx":   {1: "🎲 Sudden death → opp roll 75%",  2: "🎲 Sudden death → opp roll 50%",  3: "🎲 Sudden death → opp roll 30%"},
                        "moss":   {1: "🌿 Passive → INS +8 at start",    2: "🌿 Passive → INS +14 at start",   3: "🌿 Passive → INS +20, VLT +8"},
                        "glitch": {1: "💀 Below 25 HP → rolls 0.5–2.0",  2: "💀 Below 35 HP → rolls 0.4–2.2",  3: "💀 Below 40 HP → rolls 0.3–2.5"},
                        "null":   {1: "🌑 Opp ability → 50% cancel",     2: "🌑 Opp ability → 75% cancel",     3: "🌑 100% cancel + SPK +15"},
                    }
                    stype = fighter.spark_type
                    stier = fighter.spark_tier
                    ability_line = spark_ability_map.get(stype, {}).get(stier, "")
                    val += f"\n🌟 **{stype.capitalize()} {tier_names.get(stier, '')}** · {ability_line}"
                embed = discord.Embed(color=0xF5E642)
                embed.add_field(
                    name=f"{fighter.display_name} · {player_name}",
                    value=val,
                    inline=False,
                )
                if fighter.image_url:
                    embed.set_thumbnail(url=fighter.image_url)
                return embed

            embed_a = _build_fighter_embed(fighter_a, name_a)
            embed_b = _build_fighter_embed(fighter_b, name_b)

            # See-Through passive — add to the relevant fighter's embed
            for fighter, opp, embed in [(fighter_a, fighter_b, embed_a), (fighter_b, fighter_a, embed_b)]:
                ab = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "See-Through"), None)
                if ab:
                    opp_stats = {"VLT": opp.VLT, "INS": opp.INS, "SPK": opp.SPK}
                    dominant  = max(opp_stats, key=opp_stats.get)
                    bonus     = int(opp_stats[dominant] * 0.18)
                    counter   = "INS" if dominant == "VLT" else "VLT"
                    embed.add_field(
                        name="🩻 See-Through",
                        value=(
                            f"Reads {opp.display_name}'s dominant stat "
                            f"(**{dominant} {opp_stats[dominant]}**) — "
                            f"+{bonus} {counter} before round 1."
                        ),
                        inline=False,
                    )

            # Split Focus passive (Vitiligo) — reads opponent's two lowest stats,
            # adds half the gap to fighter's own weakest stat. Shown here since
            # resolve_battle() hasn't run yet — this embed uses pre-bonus stats.
            for fighter, opp, embed in [(fighter_a, fighter_b, embed_a), (fighter_b, fighter_a, embed_b)]:
                ab = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "Split Focus"), None)
                if ab:
                    opp_stats = {"VLT": opp.VLT, "INS": opp.INS, "SPK": opp.SPK}
                    opp_sorted = sorted(opp_stats, key=opp_stats.get)
                    low1, low2 = opp_sorted[0], opp_sorted[1]
                    gap = abs(opp_stats[low1] - opp_stats[low2])
                    bonus = max(1, gap // 2)
                    f_stats = {"VLT": fighter.VLT, "INS": fighter.INS, "SPK": fighter.SPK}
                    weakest_self = min(f_stats, key=f_stats.get)
                    embed.add_field(
                        name="🌸 Split Focus",
                        value=(
                            f"Reads {opp.display_name}'s two lowest stats "
                            f"(**{low1} {opp_stats[low1]}**, **{low2} {opp_stats[low2]}**) — "
                            f"+{bonus} {weakest_self} before round 1."
                        ),
                        inline=False,
                    )

            # Pattern Break passive (Zebra) — randomizes the opponent's crit
            # multiplier before battle starts. Actual roll happens in
            # resolve_battle(), so this just flags that it's coming.
            for fighter, opp, embed in [(fighter_a, fighter_b, embed_a), (fighter_b, fighter_a, embed_b)]:
                ab = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "Pattern Break"), None)
                if ab:
                    embed.add_field(
                        name="🦓 Pattern Break",
                        value=(
                            f"{opp.display_name}'s crit multiplier will be randomized "
                            f"(1.5x–3.0x) before round 1. They won't know which."
                        ),
                        inline=False,
                    )

            SPARK_T1_CIDS_PRE = {
                "zolt":   "bafkreign5ydt5zj4mltsays47lsp7d6stdzje756zvzehzx7tryqxmqv6q",
                "scorch": "bafkreihpdkwbg6gvn4zutkohrmig67zalqtprg4wln624zkukw5nlo4f3q",
                "jinx":   "bafkreierm7ti75i2hdpngztupgqpr5w7lbjull262outivdaanz4lshd7u",
                "moss":   "bafkreib2iprbja2zhfdxflulcgqyav2m5i4z5behc3n6kt4qglus36dqqm",
                "glitch": "bafkreidtjpiu4k44u5soltmqsfo6oyykef2p7mytw4jte6tn47dedrwhye",
                "null":   "bafkreif7otb4ifgcgkqqsvxu3jgxe62yrvdwrgnbe37b5vwr4l5ypnmnpe",
            }
            SPARK_T2_CIDS_PRE = {
                "zolt":   "bafybeia37zmaybuc6tiwy2ji22ub7fmuub6khdkjdl65s34inp5lzzwxae",
                "scorch": "bafybeieksknm2nt4akeiht6ezu3jnv3bkv3gvh5p42mrvinivldrkh663m",
                "jinx":   "bafybeicixawcaxwmzlegcylavymtv3flxanpoo35gljwbbqbt3jfx4ywtm",
                "moss":   "bafybeifqz2ffykrpsjxmt4ktp7zzob3nkxdeaxh5ht7l62ysoyvwux6wfm",
                "glitch": "bafybeiayhxvs72ceoygrpuirwuworkbrvuhdeuvqi3cvhn5grbc44k6lje",
                "null":   "bafkreiayd2s5tw3eo676ofwuw47p5lcslsisbjdh4bsgm5krokw6a4uwoy",
            }
            SPARK_T3_CIDS_PRE = {
                "zolt":   "bafybeigephla6nmi65gn46stp7dbz72p5or5rfeww4tvdpp2sv2cf5b3ou",
                "scorch": "bafybeiemybyw7g3h655mf6ikqdnvse6cx3uze7stkqzsmyqhh42v6lqjoa",
                "jinx":   "bafybeibziy5smed5hbfphrwoha4w2nbytrzulxvqgfrp3jyvblpmi2ng3i",
                "moss":   "bafybeicdmpnisqaldipjyfhxqukpk6xeo6rvoknomfvkxpeec63edpadnq",
                "glitch": "bafybeid4s6immn5o7sl62eyqydfsq4cyou3kxv6i42szz4ryjqtxhwwhzi",
                "null":   "bafybeihtecxwqvlknjwwtcq42emldzm6s3ohkof6vcziikzsyr5m62jjte",
            }
            SPARK_COLORS_PRE = {
                "zolt": 0xc8ff00, "scorch": 0xff5a1f, "jinx": 0xa78bfa,
                "moss": 0x3dff9a, "glitch": 0xff2d78, "null": 0x94a3b8,
            }

            def _spark_embed(fighter):
                if not fighter.spark_type or fighter.spark_tier == 0:
                    return None
                stype = fighter.spark_type
                stier = fighter.spark_tier
                cid_map = {1: SPARK_T1_CIDS_PRE, 2: SPARK_T2_CIDS_PRE, 3: SPARK_T3_CIDS_PRE}
                cid = cid_map.get(stier, SPARK_T1_CIDS_PRE).get(stype, "")
                img_url = f"https://scarlet-written-scallop-153.mypinata.cloud/ipfs/{cid}" if cid else ""
                tier_names = {1: "Spark", 2: "Flare", 3: "Blaze"}
                color = SPARK_COLORS_PRE.get(stype, 0xffffff)
                embed = discord.Embed(color=color)
                embed.add_field(
                    name=f"🌟 {stype.capitalize()} · T{stier} {tier_names.get(stier, '')}",
                    value="Companion equipped",
                    inline=False,
                )
                if img_url:
                    embed.set_thumbnail(url=img_url)
                return embed

            spark_embed_a = _spark_embed(fighter_a)
            spark_embed_b = _spark_embed(fighter_b)

            await channel.send(content="⚡ **BRACKET MATCH**", embed=embed_a)
            if spark_embed_a:
                await channel.send(embed=spark_embed_a)
            await channel.send(content="**vs.**", embed=embed_b)
            if spark_embed_b:
                await channel.send(embed=spark_embed_b)
            await asyncio.sleep(2)

            # -- Play-by-play text --
            log_lines = result["log"]
            try:
                start_idx = log_lines.index("---PLAY_BY_PLAY_START---") + 1
            except ValueError:
                start_idx = 6
            play_lines = log_lines[start_idx:-1]
            play_by_play = "\n".join(play_lines)
            chunks = [play_by_play[i:i+1800] for i in range(0, len(play_by_play), 1800)]
            for chunk in chunks:
                if chunk.strip():
                    await channel.send(chunk)
                    await asyncio.sleep(1)

            # -- Spark trigger embed (fires if a Spark triggered this battle) --
            SPARK_ABILITY_DESC = {
                "zolt":   {1: "+15 flat damage added to crit", 2: "+25 flat damage added to crit", 3: "+35 damage + crit multiplier 2.5×"},
                "scorch": {1: "Opponent's VLT −10 for remaining rounds", 2: "Opponent's VLT −15 for remaining rounds", 3: "Opponent's VLT −20 + SPK −10"},
                "jinx":   {1: "Opponent's sudden death roll capped at 75%", 2: "Opponent's roll capped at 50%", 3: "Opponent's roll capped at 30%"},
                "moss":   {1: "Your INS +8 at battle start", 2: "Your INS +14 at battle start", 3: "Your INS +20 + VLT +8"},
                "glitch": {1: "Damage rolls destabilize (0.5–2.0 range)", 2: "Damage rolls destabilize (0.4–2.2 range)", 3: "Damage rolls destabilize (0.3–2.5 range)"},
                "null":   {1: "50% chance to cancel opponent's ability", 2: "75% chance to cancel", 3: "100% cancel + your SPK +15"},
            }
            SPARK_COLORS = {
                "zolt": 0xc8ff00, "scorch": 0xff5a1f, "jinx": 0xa78bfa,
                "moss": 0x3dff9a, "glitch": 0xff2d78, "null": 0x94a3b8,
            }
            SPARK_T1_CIDS = {
                "zolt":   "bafkreign5ydt5zj4mltsays47lsp7d6stdzje756zvzehzx7tryqxmqv6q",
                "scorch": "bafkreihpdkwbg6gvn4zutkohrmig67zalqtprg4wln624zkukw5nlo4f3q",
                "jinx":   "bafkreierm7ti75i2hdpngztupgqpr5w7lbjull262outivdaanz4lshd7u",
                "moss":   "bafkreib2iprbja2zhfdxflulcgqyav2m5i4z5behc3n6kt4qglus36dqqm",
                "glitch": "bafkreidtjpiu4k44u5soltmqsfo6oyykef2p7mytw4jte6tn47dedrwhye",
                "null":   "bafkreif7otb4ifgcgkqqsvxu3jgxe62yrvdwrgnbe37b5vwr4l5ypnmnpe",
            }
            SPARK_T2_CIDS = {
                "zolt":   "bafybeia37zmaybuc6tiwy2ji22ub7fmuub6khdkjdl65s34inp5lzzwxae",
                "scorch": "bafybeieksknm2nt4akeiht6ezu3jnv3bkv3gvh5p42mrvinivldrkh663m",
                "jinx":   "bafybeicixawcaxwmzlegcylavymtv3flxanpoo35gljwbbqbt3jfx4ywtm",
                "moss":   "bafybeifqz2ffykrpsjxmt4ktp7zzob3nkxdeaxh5ht7l62ysoyvwux6wfm",
                "glitch": "bafybeiayhxvs72ceoygrpuirwuworkbrvuhdeuvqi3cvhn5grbc44k6lje",
                "null":   "bafkreiayd2s5tw3eo676ofwuw47p5lcslsisbjdh4bsgm5krokw6a4uwoy",
            }
            SPARK_T3_CIDS = {
                "zolt":   "bafybeigephla6nmi65gn46stp7dbz72p5or5rfeww4tvdpp2sv2cf5b3ou",
                "scorch": "bafybeiemybyw7g3h655mf6ikqdnvse6cx3uze7stkqzsmyqhh42v6lqjoa",
                "jinx":   "bafybeibziy5smed5hbfphrwoha4w2nbytrzulxvqgfrp3jyvblpmi2ng3i",
                "moss":   "bafybeicdmpnisqaldipjyfhxqukpk6xeo6rvoknomfvkxpeec63edpadnq",
                "glitch": "bafybeid4s6immn5o7sl62eyqydfsq4cyou3kxv6i42szz4ryjqtxhwwhzi",
                "null":   "bafybeihtecxwqvlknjwwtcq42emldzm6s3ohkof6vcziikzsyr5m62jjte",
            }

            async def _post_spark_trigger(fighter, fighter_name):
                if not fighter.spark_type or not fighter.spark_triggered:
                    return
                stype = fighter.spark_type
                stier = fighter.spark_tier
                cid_map = {1: SPARK_T1_CIDS, 2: SPARK_T2_CIDS, 3: SPARK_T3_CIDS}
                cid = cid_map.get(stier, SPARK_T1_CIDS).get(stype, "")
                img_url = f"https://scarlet-written-scallop-153.mypinata.cloud/ipfs/{cid}" if cid else ""
                desc = SPARK_ABILITY_DESC.get(stype, {}).get(stier, "")
                color = SPARK_COLORS.get(stype, 0xffffff)
                spark_embed = discord.Embed(
                    title=f"🌟 {stype.upper()} SPARK TRIGGERS — {fighter_name}",
                    description=desc,
                    color=color,
                )
                if img_url:
                    spark_embed.set_thumbnail(url=img_url)
                await channel.send(embed=spark_embed)

            if result.get("spark_a_triggered"):
                await _post_spark_trigger(fighter_a, name_a)
            if result.get("spark_b_triggered"):
                await _post_spark_trigger(fighter_b, name_b)

            # Award CP
            winner_id = player_a["discord_user_id"] if result["winner"].asset_id == player_a["asset_id"] else player_b["discord_user_id"]
            loser_id  = player_b["discord_user_id"] if winner_id == player_a["discord_user_id"] else player_a["discord_user_id"]

            win_cp   = int(CP_WIN * cp_multiplier)
            lose_cp  = int(CP_LOSS * cp_multiplier)
            upset_cp = int(CP_UPSET_BONUS * cp_multiplier) if result["is_upset"] else 0

            try:
                await asyncio.to_thread(award_cp, winner_id, win_cp + upset_cp, f"bracket_win_{bracket_id}")
            except Exception as cp_err:
                print(f"[ERROR] award_cp failed for winner {winner_id}: {cp_err}")

            try:
                await asyncio.to_thread(award_cp, loser_id, lose_cp, f"bracket_loss_{bracket_id}")
            except Exception as cp_err:
                print(f"[ERROR] award_cp failed for loser {loser_id}: {cp_err}")

            # Check CP milestones for both players
            from database import get_player_rank
            winner_cp = (await asyncio.to_thread(get_player_rank, winner_id)).get("cp_total", 0)
            loser_cp  = (await asyncio.to_thread(get_player_rank, loser_id)).get("cp_total", 0)
            await assign_cp_role(winner_id, winner_cp)
            await assign_cp_role(loser_id, loser_cp)

            # Update streaks
            winner_streak = await asyncio.to_thread(update_streak, winner_id, True)
            await asyncio.to_thread(update_streak, loser_id, False)

            # Get winner wallet early — needed for streak and token rewards
            winner_wallet = await asyncio.to_thread(get_wallet, winner_id)

            # Assign streak role if milestone hit
            current_streak = winner_streak.get("current_streak", 0)
            if current_streak in (3, 7, 14, 30):
                await assign_streak_role(winner_id, current_streak)

            # Streak milestone token rewards
            if winner_wallet and winner_streak.get("rewards"):
                for reward in winner_streak["rewards"]:
                    days = reward.get("days")
                    if days in (7, 30):
                        streak_token = await award_streak_tokens(winner_wallet, days)
                        if streak_token.get("success"):
                            await channel.send(
                                f"🔥 <@{winner_id}> hit a **{days}-day streak!** "
                                f"{streak_token['message']}"
                            )

            # Save result
            await asyncio.to_thread(save_battle_result,
                bracket_id=bracket_id,
                winner_discord_id=winner_id,
                loser_discord_id=loser_id,
                winner_asset_id=result["winner"].asset_id,
                loser_asset_id=result["loser"].asset_id,
                is_upset=result["is_upset"],
                round_num=round_num,
            )

            # Spark XP is awarded once per bracket entry at the end of the bracket —
            # not per match — see the end of close_and_resolve()
            winner_is_a = result["winner"].asset_id == player_a["asset_id"]

            # -- Token rewards --
            loser_wallet  = await asyncio.to_thread(get_wallet, loser_id)
            is_evening    = "evening" in bracket_id
            token_msg     = ""

            if winner_wallet:
                token_result = await award_win_tokens(
                    discord_user_id = winner_id,
                    wallet_address  = winner_wallet,
                    is_upset        = result["is_upset"],
                    is_champion     = False,
                    is_evening      = is_evening,
                )
                if token_result["success"]:
                    token_msg = f"\n{token_result['message']}"
                elif token_result.get("reason") == "not_opted_in":
                    token_msg = f"\n⚠️ <@{winner_id}>: {token_result['message']}"
                elif token_result.get("reason") == "algorand_paused":
                    token_msg = f"\n{token_result['message']}"

            # -- Winner embed — large image of winner --
            winner   = result["winner"]
            win_desc = f"💰 **+{win_cp + upset_cp} CP** → <@{winner_id}>"
            if result["is_upset"]:
                win_desc += f" *(+{upset_cp} upset bonus!)*"
            win_desc += f"\n💰 **+{lose_cp} CP** → <@{loser_id}>"
            if token_msg:
                win_desc += token_msg

            winner_name = name_a if result["winner"].asset_id == player_a["asset_id"] else name_b
            # Skip win embed for final round — champion card handles it
            is_final_round = len(current_round) == 1
            if not is_final_round:
                try:
                    win_embed = discord.Embed(
                        title=f"🏆 {winner.display_name} wins! ({winner_name})",
                        description=win_desc,
                        color=0xF5E642,
                    )
                    if winner.image_url:
                        win_embed.set_image(url=winner.image_url)
                    win_embed.set_footer(text="Use /rank to check your CP · /streak for daily streak")
                    await channel.send(embed=win_embed)
                except Exception as embed_err:
                    print(f"[battle] win embed failed: {embed_err}")
                    await channel.send(
                        f"🏆 **{winner.display_name}** ({winner_name}) wins!\n{win_desc}"
                    )

            # Determine who advances
            if result["winner"].asset_id == player_a["asset_id"]:
                next_round.append(player_a)
            else:
                next_round.append(player_b)

            await asyncio.sleep(3)

        # Deduplicate — remove any player that appears more than once
        seen_ids = set()
        deduped = []
        for p in next_round:
            pid = p["discord_user_id"]
            if pid not in seen_ids:
                seen_ids.add(pid)
                deduped.append(p)
        next_round = deduped

        # Pair next round: highest seed vs lowest seed
        current_round_pairs = []
        lo, hi = 0, len(next_round) - 1
        while lo < hi:
            current_round_pairs.append((next_round[lo], next_round[hi]))
            lo += 1
            hi -= 1
        # If odd number, last player gets a bye
        if len(next_round) % 2 == 1:
            current_round_pairs.append((next_round[len(next_round) // 2], None))

        current_round = current_round_pairs
        round_num += 1

        if len(next_round) == 1:
            # We have a bracket champion
            champion_id = next_round[0]["discord_user_id"]
            champion_spark_asa = next_round[0].get("spark_asa")
            champ_asset = await fetch_zappy_traits(next_round[0]["asset_id"])
            champ_name = champ_asset["name"] if champ_asset else f"ASA {next_round[0]['asset_id']}"

            bonus_cp = int(CP_BRACKET_WIN * cp_multiplier)
            try:
                await asyncio.to_thread(award_cp, champion_id, bonus_cp, f"bracket_champion_{bracket_id}")
            except Exception as cp_err:
                print(f"[ERROR] award_cp failed for champion {champion_id}: {cp_err}")

            # Set 48-hour cooldown on champion Zappy
            await asyncio.to_thread(set_champion_cooldown, next_round[0]["asset_id"])

            # Recalculate zappy_records so champ_wins stays current
            try:
                await cmd_seedzappyrecords_internal()
            except Exception as rec_err:
                print(f"[records] post-bracket recalc failed: {rec_err}")

            # Assign Clash Champion role
            await assign_champion_role(champion_id)

            # Schedule role removal after 48 hours
            async def remove_champ_role_later(uid):
                await asyncio.sleep(48 * 3600)
                await remove_champion_role(uid)
            asyncio.create_task(remove_champ_role_later(champion_id))

            # Champion token reward
            champ_wallet = await asyncio.to_thread(get_wallet, champion_id)
            champ_token_msg = ""
            if champ_wallet:
                champ_token = await award_win_tokens(
                    discord_user_id = champion_id,
                    wallet_address  = champ_wallet,
                    is_upset        = False,
                    is_champion     = True,
                    is_evening      = is_evening,
                )
                if champ_token["success"]:
                    champ_token_msg = f"\n{champ_token['message']}"
                elif champ_token.get("reason") == "not_opted_in":
                    champ_token_msg = f"\n⚠️ Opt in to ASA {os.environ.get('REWARD_TOKEN_ID', '2572874483')} to receive token rewards!"

            # -- NFT Drop (5% chance, champion only) --
            nft_drop_msg = ""
            if random.random() < 0.05 and champ_wallet:
                nft_drop_result = await award_nft_prize(champion_id, champ_wallet, source="clash")
                if nft_drop_result and nft_drop_result.get("success"):
                    nft_drop_msg = (
                        f"\n\n🎁 **NFT DROP!** The prize wallet is feeling generous — "
                        f"<@{champion_id}> won a Zappies NFT!\n"
                        f"Use `/claimnft` to collect your prize. ⚡"
                    )

            try:
                champ_member  = channel.guild.get_member(int(champion_id))
                champ_display = champ_member.display_name if champ_member else champion_id
                champ_record  = await asyncio.to_thread(get_zappy_record, next_round[0]["asset_id"])
                champ_card_buf = await render_winner_card(
                    zappy_name=champ_name,
                    display_name=champ_display,
                    record=champ_record,
                    image_url=champ_asset.get("image_url", "") if champ_asset else "",
                )
                await channel.send(
                    content=(
                        f"🏆 **BRACKET CHAMPION!**\n"
                        f"<@{champion_id}> wins it all with **{champ_name}**!\n"
                        f"💰 **+{bonus_cp} CP** bracket champion bonus!"
                        f"{champ_token_msg}"
                        f"{nft_drop_msg}\n"
                        f"⚡ Use `/top` to see the updated leaderboard."
                    ),
                    file=discord.File(champ_card_buf, filename="champion.png"),
                )

                # AI-generated champion recap based on NFT image
                recap_image_url = champ_asset.get("image_url", "") if champ_asset else ""
                if recap_image_url:
                    try:
                        recap_text = await generate_champion_recap(
                            zappy_name=champ_name,
                            display_name=champ_display,
                            image_url=recap_image_url,
                            wins=champ_record.get("wins", 0),
                            losses=champ_record.get("losses", 0),
                            champ_count=champ_record.get("champ_wins", 0),
                            cp_earned=bonus_cp,
                        )
                        if recap_text:
                            await channel.send(f"📜 {recap_text}")
                    except Exception as recap_err:
                        print(f"[recap] failed: {recap_err}")

            except Exception as _ce:
                print(f"[winner_card] render failed: {_ce}")
                await channel.send(
                    f"🏆 **BRACKET CHAMPION!**\n"
                    f"<@{champion_id}> wins it all with **{champ_name}**!\n"
                    f"💰 **+{bonus_cp} CP** bracket champion bonus!"
                    f"{champ_token_msg}"
                    f"{nft_drop_msg}\n"
                    f"⚡ Use `/top` to see the updated leaderboard."
                )
            break

    # ── Spark XP — awarded once per Spark per bracket, not per match ──
    # 50 XP for every Spark that entered, +50 bonus for the bracket champion's Spark
    for spark_asa in spark_participant_ids:
        won_bracket = (spark_asa == champion_spark_asa)
        await award_spark_xp(spark_asa, won=won_bracket, clash_channel=channel)

    active_bracket_id = None


# ---------------------------------------------
# Bot events
# ---------------------------------------------

_startup_done = False


@bot.event
async def on_ready():
    # on_ready fires again every time Discord makes the bot start a fresh
    # session (for example after a long freeze). Setup must only run once:
    # a second pass fails on "Cog named ... already loaded" and on loops that
    # are already running, which floods the logs.
    global _startup_done
    if _startup_done:
        print(f"⚡ Reconnected to Discord as {bot.user}")
        return
    _startup_done = True
    print(f"⚡ Zappy Clash bot online as {bot.user}")
    setup_auction_commands(bot, tree, GUILD_ID)

    # Attach Supabase client to bot so cogs can access it via bot.supabase
    from database import get_supabase
    bot.supabase = get_supabase()

    # Grand Prix
    await bot.add_cog(GrandPrixCog(bot))
    bot.add_view(grand_prix_cog.JoinAlgoView())
    bot.add_view(grand_prix_cog.JoinZapView())
    print("⚡ Grand Prix cog loaded")

    await bot.add_cog(SparkAdminCog(bot))
    await bot.add_cog(SparkJobsCog(bot))
    await bot.add_cog(SparkOfficeCog(bot))
    print("⚡ Spark admin cog loaded")

    await bot.add_cog(VoltballCog(bot))
    await bot.add_cog(VoltballRemindersCog(bot))
    await bot.add_cog(VoltballPracticeCog(bot))
    print("⚡ Voltball cog loaded")

    await bot.add_cog(MarketSyncCog(bot))
    print("⚡ Market sync cog loaded")

    # Games
    from hue_hunt_cog import HueHuntCog
    from zap_word_cog import ZapWordCog
    from games_panel_cog import GamesPanelCog
    from sudoku_cog import SudokuCog
    from zapzee_cog import ZapzeeCog

    await bot.add_cog(HueHuntCog(bot, bot.supabase))
    await bot.add_cog(ZapWordCog(bot, bot.supabase))
    await bot.add_cog(SudokuCog(bot, bot.supabase))
    await bot.add_cog(ZapzeeCog(bot, bot.supabase))
    await bot.add_cog(GamesPanelCog(bot))
    print("⚡ Games cogs loaded")

    # Chain Lightning — community relay (see chain_lightning_setup.sql for tables)
    from chain_lightning_cog import ChainLightningCog
    await bot.add_cog(ChainLightningCog(bot, bot.supabase))
    print("⚡ Chain Lightning cog loaded")

    # Zappy Agent Wire — autonomous Zappy agents file reports (see zappy_news_setup.sql for tables)
    from zappy_news_cog import ZappyNewsCog
    await bot.add_cog(ZappyNewsCog(bot, bot.supabase))
    print("⚡ Zappy Agent Wire cog loaded")

    # Zappy Chat — @mention the bot and a Zappy agent answers (cheap model, capped; no Algorand calls)
    from zappy_chat_cog import ZappyChatCog
    await bot.add_cog(ZappyChatCog(bot, bot.supabase))
    print("⚡ Zappy Chat cog loaded")

    # Zappy Question of the Day — one discussion question a day (no tables; no Algorand calls)
    from zappy_daily_question_cog import ZappyDailyQuestionCog
    await bot.add_cog(ZappyDailyQuestionCog(bot, bot.supabase))
    print("⚡ Zappy Question of the Day cog loaded")

    # The Bloom — cooperative garden prototype (see bloom_setup.sql; idle until /bloom setup)
    from bloom_cog import BloomCog
    await bot.add_cog(BloomCog(bot, bot.supabase))
    print("⚡ The Bloom cog loaded")

    # Zappese — nonsense job game for Zappies holders (see zappese_setup.sql;
    # off for everyone but admins in test mode until /zappese-admin switch on)
    from zappese_cog import ZappeseCog
    await bot.add_cog(ZappeseCog(bot, bot.supabase))
    print("⚡ Zappese cog loaded")

    await tree.sync(guild=discord.Object(id=GUILD_ID))
    print(f"✅ Slash commands synced to guild {GUILD_ID}")
    await tree.sync()
    print(f"✅ Slash commands synced globally")
    await asyncio.to_thread(_load_extra_zappies)
    session_scheduler.start()
    print("⏰ Session scheduler running")
    auction_checker.start()
    quota_warning_watcher.start()
    print("📊 AlgoNode quota warning watcher running")

def _load_extra_zappies():
    """Load Zappies added via /addzappies from Supabase into the live collection."""
    try:
        from database import get_supabase
        from zappy_collection import ZAPPY_COLLECTION, ZAPPY_ASSET_IDS
        db     = get_supabase()
        result = db.table("extra_zappies").select("*").execute()
        loaded = 0
        for row in result.data or []:
            asset_id = int(row["asset_id"])
            if asset_id not in ZAPPY_ASSET_IDS:
                ZAPPY_COLLECTION[asset_id] = {
                    "name":       row["name"],
                    "unit_name":  row["unit_name"],
                    "image_url":  row["image_url"],
                    "background": row["background"],
                    "body":       row["body"],
                    "earring":    row["earring"],
                    "eyes":       row["eyes"],
                    "eyewear":    row["eyewear"],
                    "head":       row["head"],
                    "mouth":      row["mouth"],
                    "skin":       row["skin"],
                }
                ZAPPY_ASSET_IDS.add(asset_id)
                loaded += 1
        if loaded:
            print(f"✅ Loaded {loaded} extra Zappies from Supabase")
    except Exception as e:
        print(f"⚠️ Could not load extra Zappies from Supabase: {e}")


# ---------------------------------------------
# /expedition_test — Apex Summit Zone 5 test
# No daily lock, no token payout, no leaderboard impact.
# Logs to apex_test_runs table in Supabase (non-fatal if missing).
# Set APEX_TEST_CHANNEL_ID env var to restrict to a channel, or leave
# unset to allow the command anywhere.
# ---------------------------------------------

def check_apex_test_channel(interaction: discord.Interaction) -> bool:
    if APEX_TEST_CHANNEL is None:
        return True
    return interaction.channel_id == APEX_TEST_CHANNEL


def save_apex_test_run(discord_user_id: str, run: dict):
    try:
        db.table("apex_test_runs").insert({
            "discord_user_id":    discord_user_id,
            "zone_num":           run["zone_num"],
            "total_cp":           run["total_cp"],
            "total_tokens":       run["total_tokens"],
            "momentum_end":       run.get("momentum"),
            "press_luck_gambled": run.get("press_luck_gambled", False),
            "press_luck_won":     run.get("press_luck_won", False),
            "nft_simulated":      run.get("nft_eligible", False),
            "beat_types":         [e.get("beat_type", "narrative") for e in run["events"]],
            "zappy_name":         run["zappy"].get("name", "unknown"),
        }).execute()
    except Exception as e:
        print(f"⚠️ apex_test_runs insert failed (non-fatal): {e}")


@tree.command(name="expedition_test", description="[TEST] Run the new Apex Summit mechanics — no tokens sent")
async def cmd_expedition_test(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)

    if not check_apex_test_channel(interaction):
        ch_mention = f"<#{APEX_TEST_CHANNEL}>" if APEX_TEST_CHANNEL else "the test channel"
        await interaction.followup.send(
            f"❌ Apex test runs in {ch_mention} only.", ephemeral=True
        )
        return

    user_id = str(interaction.user.id)

    existing = get_run(user_id)
    if existing:
        await interaction.followup.send(
            "⚠️ You have a run in progress. It will time out after 5 minutes of inactivity.",
            ephemeral=True,
        )
        return

    try:
        wallet = await asyncio.to_thread(get_wallet, user_id)
    except Exception as e:
        wallet = None
        print(f"⚠️ apex_test get_wallet: {e}")

    if not wallet:
        await interaction.followup.send(
            "❌ No wallet linked. Use `/linkwallet` first.", ephemeral=True
        )
        return

    # Mirror the real /expedition wallet verification — verify_wallet
    # caches internally (local + Supabase).
    ownership = await verify_wallet(user_id, wallet)

    if ownership.get("error"):
        await interaction.followup.send(
            f"❌ Couldn't reach the Algorand network: {ownership['error']}\nTry again in a moment.",
            ephemeral=True
        )
        return

    if not ownership["owns"]:
        await interaction.followup.send(
            "❌ No Zappies found. If you just linked your wallet, wait a moment and try again.",
            ephemeral=True,
        )
        return

    # Pre-load stats for all Zappies so the picker can show them
    from algorand_lookup import HERO_ASSET_IDS, COLLAB_ASSET_IDS
    from stats_engine import calculate_stats, get_hero_stats, get_collab_stats
    from zappy_collection import ZAPPY_COLLECTION

    all_zappies = (
        ownership["zappies"] +
        [{"asset_id": h["asset_id"], "name": h.get("name", h.get("hero_type", "Hero")), "unit_name": "Hero"}
         for h in ownership["heroes"]] +
        [{"asset_id": c["asset_id"], "name": c.get("name", "Collab"), "unit_name": "Collab"}
         for c in ownership["collabs"]]
    )
    zappy_count = len(ownership["zappies"]) + len(ownership["heroes"]) + len(ownership["collabs"])

    # Use the same ranked picker the real /expedition uses — zone 5, no entry fee
    ranked = await rank_zappies_for_zone(all_zappies, 5)
    if not ranked:
        await interaction.followup.send("❌ Couldn't load Zappy stats.", ephemeral=True)
        return

    zone        = ZONES[5]
    priority    = ZONE_STAT_PRIORITY.get(5, ("INS", "VLT", "SPK"))
    stat_labels = {"VLT": "Voltage (attack)", "INS": "Insulation (defense)", "SPK": "Spark (luck)"}

    embed = discord.Embed(
        title       = f"{zone['emoji']} Apex Summit Test — Pick your Zappy",
        description = (
            f"**Key stat for this zone: {stat_labels.get(priority[0], priority[0])}**\n"
            f"Top 5 Zappies ranked for Zone 5. No tokens sent — this is a test run."
        ),
        color = zone["color"],
    )
    for i, z in enumerate(ranked):
        medal  = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"][i]
        reason = build_zappy_reason(z, 5)
        embed.add_field(
            name   = f"{medal} {z.get('name', z.get('unit_name', 'Zappy'))}",
            value  = reason,
            inline = False,
        )
    embed.set_footer(text=f"You have {zappy_count} Zappies · Showing best 5 for Apex Summit")
    if ranked[0].get("image_url"):
        embed.set_thumbnail(url=ranked[0]["image_url"])

    async def on_zappy_selected(inter: discord.Interaction, asset_id: int):
        chosen = next((z for z in ranked if z["asset_id"] == asset_id), None)
        if not chosen:
            await inter.followup.send("Couldn't find that Zappy.", ephemeral=True)
            return
        zappy_data = {
            "asset_id":  chosen["asset_id"],
            "name":      chosen.get("name", chosen.get("unit_name", "")),
            "unit_name": chosen.get("unit_name", ""),
            "traits":    chosen.get("traits", {}),
            "stats":     chosen["stats"],
            "image_url": chosen.get("image_url", ""),
        }
        await _run_apex_test_beat(inter, user_id, zappy_data, zappy_count)

    await interaction.followup.send(
        embed=embed, view=SmartZappyView(ranked, 5, on_zappy_selected), ephemeral=True
    )



async def _run_apex_test_beat(
    interaction: discord.Interaction,
    user_id: str,
    zappy_data: dict,
    zappy_count: int,
):
    run = start_run(user_id, 5, zappy_data, zappy_count)

    async def send_next_beat(inter: discord.Interaction, run: dict):
        if run["complete"]:
            await finish_run(inter, run)
            return

        event      = run["events"][run["beat"]]
        beat_type  = event.get("beat_type", "narrative")
        image_path = f"./images/{event.get('image', '')}.png"
        files      = [discord.File(image_path)] if os.path.exists(image_path) else []

        if beat_type == "narrative":
            embed = build_scene_embed(run)
            view  = ExpeditionView(run, on_narrative_choice)
            await inter.followup.send(embed=embed, view=view, files=files, ephemeral=True)

        elif beat_type == "momentum":
            embed = build_momentum_scene_embed(run)
            view  = MomentumView(run, on_momentum_choice)
            await inter.followup.send(embed=embed, view=view, files=files, ephemeral=True)

        elif beat_type == "encounter":
            start_encounter(user_id)
            embed = build_encounter_intro_embed(run)
            await inter.followup.send(embed=embed, files=files, ephemeral=True)
            await send_encounter_round(inter, run)

        elif beat_type == "resource":
            embed = build_resource_bet_embed(run)
            view  = ResourceView(run, on_resource_decision)
            await inter.followup.send(embed=embed, view=view, files=files, ephemeral=True)

        elif beat_type == "press_luck":
            embed = build_press_luck_embed(run)
            view  = PressLuckView(run, on_press_luck_decision)
            await inter.followup.send(embed=embed, view=view, files=files, ephemeral=True)

    async def send_encounter_round(inter: discord.Interaction, run: dict):
        event  = run["events"][run["beat"]]
        estate = run["encounter_state"]
        rnd    = estate["round"]

        round_embed = discord.Embed(
            title       = f"⚔️ Round {rnd + 1} of 3  —  {event['guardian_name']}",
            description = event["round_prompts"][rnd],
            color       = 0xD85A30,
        )
        round_embed.add_field(
            name  = "Score",
            value = f"Wins: {estate['wins']}  ·  Losses: {rnd - estate['wins']}",
            inline=False,
        )
        round_embed.set_footer(text="Pick which stat to use this round.")
        await inter.followup.send(
            embed=round_embed, view=EncounterView(run, on_encounter_round), ephemeral=True
        )

    async def finish_run(inter: discord.Interaction, run: dict):
        nft_simulated = check_nft_drop(run)
        save_apex_test_run(user_id, run)

        final_embed = build_run_complete_embed(run, nft_drop=False)
        final_embed.set_footer(
            text=(
                f"[TEST — no tokens sent] · "
                f"Would have paid: {run['total_tokens']} tokens · "
                f"NFT roll: {'🎉 WOULD HAVE TRIGGERED' if nft_simulated else 'did not trigger'}"
            )
        )
        await inter.followup.send(embed=final_embed, ephemeral=True)

        beat_order = " → ".join(e.get("beat_type", "?") for e in run["events"])
        await inter.followup.send(
            f"**Test summary:**\n"
            f"`{beat_order}`\n"
            f"Tokens: **{run['total_tokens']}** · CP: **{run['total_cp']}** · "
            f"Momentum: **{run.get('momentum', 'N/A')}**\n"
            f"Gambled: {run.get('press_luck_gambled')} · "
            f"Won: {run.get('press_luck_won')} · "
            f"NFT sim: {nft_simulated}",
            ephemeral=True,
        )
        end_run(user_id)

    # ── Beat callbacks ──────────────────────────────────────────────

    async def on_narrative_choice(inter: discord.Interaction, choice_index: int):
        updated = advance_beat(user_id, choice_index)
        if not updated:
            await inter.followup.send("Something went wrong.", ephemeral=True); return
        await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
        await send_next_beat(inter, updated)

    async def on_momentum_choice(inter: discord.Interaction, choice_index: int):
        updated = advance_momentum_beat(user_id, choice_index)
        if not updated:
            await inter.followup.send("Something went wrong.", ephemeral=True); return
        await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
        await send_next_beat(inter, updated)

    async def on_encounter_round(inter: discord.Interaction, stat_choice: str):
        updated = advance_encounter_round(user_id, stat_choice)
        if not updated:
            await inter.followup.send("Something went wrong.", ephemeral=True); return

        last_log  = updated["encounter_state"]["log"][-1]
        round_num = last_log["round"]
        result_embed = build_encounter_round_embed(
            updated, round_num, last_log["won"], last_log["flavor"]
        )
        await inter.followup.send(embed=result_embed, ephemeral=True)

        if updated["encounter_state"]["complete"]:
            await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
            await send_next_beat(inter, updated)
        else:
            await send_encounter_round(inter, updated)

    async def on_resource_decision(inter: discord.Interaction, accept: bool):
        updated = advance_resource_beat(user_id, accept)
        if not updated:
            await inter.followup.send("Something went wrong.", ephemeral=True); return
        await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
        await send_next_beat(inter, updated)

    async def on_press_luck_decision(inter: discord.Interaction, gamble: bool):
        updated = advance_press_luck(user_id, gamble)
        if not updated:
            await inter.followup.send("Something went wrong.", ephemeral=True); return
        await inter.followup.send(embed=build_outcome_embed(updated), ephemeral=True)
        await finish_run(inter, updated)

    # ── Start the run ───────────────────────────────────────────────
    await send_next_beat(interaction, run)


# ─────────────────────────────────────────────
# Spark XP + Upgrade
# ─────────────────────────────────────────────

async def award_spark_xp(spark_asset_id: int, won: bool, clash_channel: discord.TextChannel = None):
    """Award XP to a Spark after a Clash event and check for tier upgrade."""
    if not spark_asset_id:
        return

    from database import award_spark_xp as db_award_spark_xp, push_spark_arc19_upgrade
    result = await asyncio.to_thread(db_award_spark_xp, spark_asset_id, won)
    if not result:
        return

    # Announce upgrade if tier changed — posts to the holder channel rather
    # than the Clash channel itself, so it doesn't get lost in bracket chatter
    # (same reasoning as Spark Jobs' tier-up announcements: all tier upgrades,
    # regardless of source, land in one place).
    if result.get("upgraded") and result.get("discord_user_id"):
        new_tier = result["tier_after"]
        tier_names = {2: "Flare", 3: "Blaze"}

        holder_channel = bot.get_channel(HOLDER_CHANNEL)
        if holder_channel:
            await holder_channel.send(
                f"🌟 **SPARK UPGRADE!** <@{result['discord_user_id']}>'s "
                f"**{result['name']}** has evolved to **T{new_tier} {tier_names[new_tier]}**! "
                f"({result['new_xp']} XP total)"
            )

        # Push ARC-19 on-chain update — always runs even if the channel lookup
        # above failed, since the on-chain metadata update shouldn't depend on
        # whether the announcement posted.
        await asyncio.to_thread(
            push_spark_arc19_upgrade, spark_asset_id, result["spark_type"], new_tier
        )


# ---------------------------------------------
# Run the bot
# ---------------------------------------------
if __name__ == "__main__":
    bot.run(BOT_TOKEN)
