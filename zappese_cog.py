"""
zappese_cog.py — Zappese, decoding a lost language from a buried archive.

Zappese is the language of the first Zappies, carved on tablets in a ruin.
Each day a holder's Zappies dig up fragments. You press the glyph you think
the fragment says, your Zappy goes into the archive to decipher it (from 1 to
about 12 hours, set by the word), and comes back with a recovered fragment,
still in Zappese, plus any ALGO found in the dig. Each Zappy reads once a day;
new fragments open for everyone at 9 AM Central. Holders crack the language
together; the bot never confirms a guess.

Setup (see zappese_setup.sql, then the private seed file):
  1. Run zappese_setup.sql in Supabase, then the private seed SQL.
  2. Set ZAPPESE_CHANNEL_ID (where dig posts and recovered fragments go) on Railway.
  3. /zappese-admin upload-glyphs  (makes the bot-owned glyph emoji)
  4. /zappese-admin glyph-sheet to look them over, reroll-glyph any you dislike.
  5. Admins can play right away in test mode (fast timers, never pays).
  6. /zappese-admin switch on  when it should go live for everyone.

Players:  /zappese dig · swap · history · translate · give · glyph
Heroes:   /zappese-admin hero-word gives a newly finished Hero its word,
          with no code change. /zappese-admin hero-words lists who's missing.

Nothing in this file says what a word means. The words, meanings, glyph
mapping and salts live only in Supabase (the repo is public).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import random
import re
import secrets as pysecrets
from datetime import date, datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import poll_gate
import zappese_card as ZC
import zappese_engine as E
import zappese_glyphs as G
from algorand_lookup import (HERO_ASSET_IDS, HERO_IMAGES, KING_ASA, get_last_known_wallet_result,
                             verify_wallet_owns_zappy)
from database import get_wallet
from zappy_collection import ZAPPY_COLLECTION

CHANNEL_ID = int(os.environ["ZAPPESE_CHANNEL_ID"]) if os.environ.get("ZAPPESE_CHANNEL_ID") else None
GOLD = 0xF5C518
QUIET = discord.AllowedMentions.none()
LEXICON_TTL = timedelta(minutes=10)
GATE = "zappese_jobs"
HISTORY_LIMIT = 12

# Settings an admin may change with /zappese-admin set (all numbers).
TUNABLE = ["base_amount", "amount_scale", "odds_scale", "jackpot_mult", "max_job_payout",
           "daily_cap_algo", "nft_chance", "translator_chance", "decoy_chance", "rosetta_chance",
           "loose_chance", "rare_chance", "hero_echo_chance", "day_start_hour", "test_minutes_per_hour"]

DEFAULT_SETTINGS = {
    "enabled": False, "base_amount": 0.03, "amount_scale": 1.0, "odds_scale": 1.0, "jackpot_mult": 2.0,
    "max_job_payout": 0.5, "daily_cap_algo": 3.0, "nft_chance": 0.002, "translator_chance": 0.01,
    "decoy_chance": 0.10, "rosetta_chance": 0.05, "loose_chance": 0.25, "rare_chance": 0.15,
    "hero_echo_chance": 0.15, "day_start_hour": 9, "test_minutes_per_hour": 1,
}


def _is_admin(interaction: discord.Interaction) -> bool:
    perms = getattr(interaction.user, "guild_permissions", None)
    return bool(perms and (perms.manage_guild or perms.administrator))


def _key_kind() -> str:
    """Which kind of Supabase key the bot runs with (RLS blocks anon)."""
    key = os.environ.get("SUPABASE_KEY", "")
    if key.startswith("sb_secret_"):
        return "secret"
    if key.startswith("sb_publishable_"):
        return "publishable (anon)"
    try:
        payload = key.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("role", "unknown")
    except Exception:
        return "unknown"


def _parse_day(s: str) -> date | None:
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError:
        return None


_HERE = os.path.dirname(os.path.abspath(__file__))


def _fallback_label(gid: int | None, hand: int) -> str:
    """Before the glyph emoji are uploaded: a rune stands in, for testing."""
    if gid is None:
        return "?"
    return chr(0x16A0 + (int(gid) * 7 + hand * 3) % 81)


def holdings_from(result: dict) -> list[dict]:
    """Wallet lookup result -> the Zappies and Heroes Zappese can deal."""
    out = []
    for z in result.get("zappies") or []:
        aid = int(z["asset_id"])
        entry = ZAPPY_COLLECTION.get(aid, {})
        out.append({
            "asset_id": aid, "name": z.get("name") or entry.get("name") or f"Zappy {aid}",
            "image_url": z.get("image_url") or entry.get("image_url"),
            "background": entry.get("background"), "mouth": entry.get("mouth"),
            "eyewear": entry.get("eyewear"), "skin": entry.get("skin"),
            "hero": "King" if aid == KING_ASA else None,
        })
    for hz in result.get("heroes") or []:
        aid = int(hz["asset_id"])
        kind = hz.get("hero_type") or HERO_ASSET_IDS.get(aid)
        out.append({"asset_id": aid, "name": hz.get("name") or f"Zappy Hero — {kind}",
                    "image_url": HERO_IMAGES.get(kind), "hero": kind})
    return out


class GlyphButton(discord.ui.DynamicItem[discord.ui.Button], template=r"zpx:(?P<d>[0-9]{8}):(?P<s>[0-9]):(?P<a>[0-9]+):(?P<b>[0-9])"):
    """One glyph on a card. The custom_id carries the day, the card slot, the
    Zappy and the button position; everything else is worked out again from
    the date, so cards survive restarts and never need storing."""

    def __init__(self, day: str, slot: int, asset_id: int, index: int, emoji=None, label=None):
        super().__init__(discord.ui.Button(style=discord.ButtonStyle.secondary, emoji=emoji, label=label,
                                           custom_id=f"zpx:{day}:{slot}:{asset_id}:{index}"))
        self.day, self.slot, self.asset_id, self.index = day, slot, asset_id, index

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["d"], int(match["s"]), int(match["a"]), int(match["b"]))

    async def callback(self, interaction: discord.Interaction):
        cog = interaction.client.get_cog("ZappeseCog")
        if not cog:
            await interaction.response.send_message("Zappese isn't running right now.", ephemeral=True)
            return
        await cog.handle_press(interaction, self.day, self.slot, self.asset_id, self.index)


class ShareGlyphSelect(discord.ui.Select):
    """Pick one of the glyphs you've seen on your own fragments, to post it."""

    def __init__(self, cog: "ZappeseCog", seen: list[dict]):
        self.cog = cog
        self.seen = seen
        options = []
        for i, g in enumerate(seen[:25]):
            em = cog.emoji_text(g["glyph"], g["hand"])
            options.append(discord.SelectOption(
                label=f"Seen {g['day']} on {g['zappy']}"[:100], value=str(i),
                emoji=discord.PartialEmoji.from_str(em) if em else None,
                description="The one you pressed" if g["pressed"] else None))
        super().__init__(placeholder="Which glyph do you want to show?", options=options)

    async def callback(self, interaction: discord.Interaction):
        g = self.seen[int(self.values[0])]
        png = await asyncio.to_thread(G.glyph_png, self.cog.glyph_specs.get(int(g["glyph"]), {}), int(g["hand"]), 128)
        await interaction.response.edit_message(content="Posted.", view=None)
        try:
            await interaction.channel.send(f"{interaction.user.mention} saw this glyph:",
                                           file=discord.File(io.BytesIO(png), filename="glyph.png"),
                                           allowed_mentions=QUIET)
        except discord.HTTPException:
            await interaction.followup.send("I couldn't post in this channel.", ephemeral=True)


class ShareGlyphView(discord.ui.View):
    def __init__(self, cog: "ZappeseCog", seen: list[dict]):
        super().__init__(timeout=180)
        self.add_item(ShareGlyphSelect(cog, seen))


class ZappeseCog(commands.Cog):
    def __init__(self, bot: commands.Bot, db):
        self.bot = bot
        self.db = db
        self.lex: E.Lexicon | None = None
        self.settings: dict = dict(DEFAULT_SETTINGS)
        self.secrets: dict = {}
        self.emoji: dict[int, dict] = {}          # glyph_id -> {"0": "<:n:id>", ...}
        self.glyph_specs: dict[int, dict] = {}
        self._loaded_at: datetime | None = None
        self._lock = asyncio.Lock()
        self._upload_task: asyncio.Task | None = None
        self._pics: dict[str, bytes] = {}

    async def cog_load(self):
        self.bot.add_dynamic_items(GlyphButton)
        self.resolver.start()

    async def cog_unload(self):
        self.resolver.cancel()
        if self._upload_task:
            self._upload_task.cancel()

    # ── storage (supabase-py is sync -> run in a thread) ─────────────────────

    async def _q(self, fn):
        return await asyncio.to_thread(fn)

    async def load(self, force: bool = False) -> E.Lexicon | None:
        now = datetime.now(timezone.utc)
        if not force and self.lex and self._loaded_at and now - self._loaded_at < LEXICON_TTL:
            return self.lex
        async with self._lock:
            try:
                words = await self._q(lambda: self.db.table("zappese_words").select("*").execute())
                glyphs = await self._q(lambda: self.db.table("zappese_glyphs").select("glyph_id,spec,emoji").execute())
                conf = await self._q(lambda: self.db.table("zappese_config").select("key,value").execute())
            except Exception as e:
                print(f"[zappese] load failed: {e}")
                return self.lex
            cfg = {r["key"]: r["value"] for r in conf.data or []}
            self.settings = {**DEFAULT_SETTINGS, **(cfg.get("settings") or {})}
            self.secrets = cfg.get("secrets") or {}
            self.emoji = {int(r["glyph_id"]): r.get("emoji") or {} for r in glyphs.data or []}
            self.glyph_specs = {int(r["glyph_id"]): r["spec"] for r in glyphs.data or []}
            self.lex = E.Lexicon(words.data or [], self.secrets, self.settings) if words.data else None
            self._loaded_at = now
            return self.lex

    async def save_settings(self):
        value = {k: self.settings[k] for k in self.settings}
        await self._q(lambda: self.db.table("zappese_config").upsert(
            {"key": "settings", "value": value, "updated_at": datetime.now(timezone.utc).isoformat()}).execute())

    def channel(self):
        return self.bot.get_channel(CHANNEL_ID) if CHANNEL_ID else None

    def day_start_hour(self) -> int:
        try:
            return int(self.settings.get("day_start_hour", E.DEFAULT_DAY_START_HOUR)) % 24
        except (TypeError, ValueError):
            return E.DEFAULT_DAY_START_HOUR

    def today(self) -> date:
        """The Zappese day: new cards open at 9 AM Central for everyone."""
        return E.today_central(hour=self.day_start_hour())

    def live(self) -> bool:
        return bool(self.settings.get("enabled")) and self.channel() is not None

    def emoji_text(self, gid: int | None, hand: int) -> str | None:
        if gid is None:
            return None
        return (self.emoji.get(int(gid)) or {}).get(str(hand))

    # ── ownership ────────────────────────────────────────────────────────────

    async def holder(self, user_id: str) -> tuple[str | None, list[dict], str]:
        wallet = await asyncio.to_thread(get_wallet, user_id)
        if not wallet:
            return None, [], "Link your wallet first with `/link`."
        result = await asyncio.to_thread(get_last_known_wallet_result, wallet)
        if not result:
            result = await verify_wallet_owns_zappy(wallet)
        if result.get("error"):
            return None, [], "I couldn't check your wallet just now. Try again in a bit."
        holdings = holdings_from(result)
        if not holdings:
            return None, [], "Zappese is only for Zappies holders."
        return wallet, holdings, ""

    async def _items(self, user_id: str) -> dict:
        res = await self._q(lambda: self.db.table("zappese_items").select("*")
                            .eq("discord_user_id", user_id).limit(1).execute())
        return res.data[0] if res.data else {"discord_user_id": user_id, "translators": 0, "translated_words": []}

    async def _save_items(self, row: dict):
        row = {**row, "updated_at": datetime.now(timezone.utc).isoformat()}
        await self._q(lambda: self.db.table("zappese_items").upsert(row, on_conflict="discord_user_id").execute())

    async def _todays_jobs(self, user_id: str, day: date) -> list[dict]:
        res = await self._q(lambda: self.db.table("zappese_jobs").select("*").eq("discord_user_id", user_id)
                            .eq("card_date", day.isoformat()).eq("kind", "job").execute())
        return res.data or []

    # ── cards ────────────────────────────────────────────────────────────────

    async def picture(self, url: str | None) -> bytes | None:
        """A Zappy's picture. Most live in this repo's zappy-images-full/ folder."""
        if not url:
            return None
        if url in self._pics:
            return self._pics[url]
        data = None
        local = os.path.join(_HERE, "zappy-images-full", os.path.basename(url.split("?")[0]))
        if os.path.exists(local):
            data = await asyncio.to_thread(lambda: open(local, "rb").read())
        else:
            try:
                async with aiohttp.ClientSession() as sess:
                    async with sess.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                        if r.status == 200:
                            data = await r.read()
            except Exception as e:
                print(f"[zappese] picture failed {url}: {e}")
        if data:
            if len(self._pics) > 400:
                self._pics.clear()
            self._pics[url] = data
        return data

    def _glyph(self, gid, hand) -> tuple[dict, int]:
        return self.glyph_specs.get(int(gid), {}), int(hand or 0)

    async def card_file(self, holding: dict, card: dict, test: bool, pressed: dict | None = None) -> discord.File | None:
        """The drawn card, or None if drawing fails (the text embed stands in)."""
        try:
            glyphs = [self._glyph(b["glyph"], b["hand"]) for b in card["buttons"]]
            idx = None
            if pressed:
                pg, ph = pressed.get("pressed_glyph"), int(pressed.get("pressed_hand") or 0)
                idx = next((i for i, b in enumerate(card["buttons"])
                            if int(b["glyph"]) == int(pg) and int(b["hand"]) == ph),
                           next((i for i, b in enumerate(card["buttons"]) if int(b["glyph"]) == int(pg)), None))
            pic = await self.picture(holding.get("image_url"))
            png = await asyncio.to_thread(ZC.fragment_card, zappy_name=holding["name"], line=card["line"],
                                          picture=pic, glyphs=glyphs, pressed=idx, test=test,
                                          seed=int(holding["asset_id"]))
            return discord.File(io.BytesIO(png), filename="zappese_card.png")
        except Exception as e:
            print(f"[zappese] card art failed: {e}")
            return None

    async def send_card(self, interaction, holding, card, test, day=None, slot=None, pressed=None):
        view = self.card_view(day, slot, holding, card) if pressed is None else None
        f = await self.card_file(holding, card, test, pressed)
        kw = {"ephemeral": True}
        if view:
            kw["view"] = view
        if f:
            await interaction.followup.send(file=f, **kw)
        else:
            await interaction.followup.send(embed=self.card_embed(holding, card, test, pressed), **kw)

    def _report_tokens(self, row: dict) -> list:
        """Split a report into words and glyphs so the slip can draw the glyphs."""
        text = row.get("report_text") or ""
        back = {v: (int(g), int(h)) for g, hands in self.emoji.items() for h, v in hands.items()}
        own = _fallback_label(row.get("pressed_glyph"), int(row.get("pressed_hand") or 0)) \
            if row.get("pressed_glyph") is not None else None
        out = []
        for part in re.split(r"(<a?:\w+:\d+>)", text):
            if not part:
                continue
            if part in back and back[part][0] in self.glyph_specs:
                out.append(self._glyph(*back[part]))
            elif own and own in part:
                for i, bit in enumerate(part.split(own)):
                    if i:
                        out.append(self._glyph(row["pressed_glyph"], row.get("pressed_hand")))
                    if bit.strip():
                        out.append(bit)
            else:
                out.append(part)
        return out

    async def report_file(self, row: dict, payout_line: str, extras: list[str], n: int) -> discord.File | None:
        try:
            meta = row.get("meta") or {}
            pic = await self.picture(meta.get("image_url"))
            png = await asyncio.to_thread(ZC.recovered_card, zappy_name=row.get("zappy_name") or "",
                                          report=self._report_tokens(row), payout=payout_line, picture=pic,
                                          extras=extras, test=bool(row.get("test")),
                                          paid=float(row.get("payout") or 0) > 0,
                                          seed=int(row.get("zappy_asset_id") or 0))
            return discord.File(io.BytesIO(png), filename=f"zappese_report_{n}.png")
        except Exception as e:
            print(f"[zappese] report art failed: {e}")
            return None

    def card_embed(self, holding: dict, card: dict, test: bool, pressed: dict | None = None) -> discord.Embed:
        desc = f"*{card['line']}*"
        if pressed:
            g = self.emoji_text(pressed.get("pressed_glyph"), pressed.get("pressed_hand") or 0)
            desc += "\n\n" + (g or _fallback_label(pressed.get("pressed_glyph"), pressed.get("pressed_hand") or 0))
        embed = discord.Embed(title=holding["name"], description=desc, color=GOLD)
        if holding.get("image_url"):
            embed.set_thumbnail(url=holding["image_url"])
        if test:
            embed.set_footer(text="Zappese · test mode, no ALGO")
        return embed

    def card_view(self, day: date, slot: int, holding: dict, card: dict) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        for i, b in enumerate(card["buttons"]):
            em = self.emoji_text(b["glyph"], b["hand"])
            item = GlyphButton(day.strftime("%Y%m%d"), slot, int(holding["asset_id"]), i,
                               emoji=discord.PartialEmoji.from_str(em) if em else None,
                               label=None if em else _fallback_label(b["glyph"], b["hand"]))
            view.add_item(item)
        return view

    def _playable(self, interaction) -> tuple[bool, bool, str]:
        """(may play, test mode, why not)."""
        if self.settings.get("enabled"):
            if not self.channel():
                return False, False, "Zappese is switched on but its channel isn't set up yet."
            return True, False, ""
        if _is_admin(interaction):
            return True, True, ""
        return False, False, "Zappese isn't open yet."

    zappese = app_commands.Group(name="zappese", description="Zappese: decode fragments of a lost language")

    @zappese.command(name="dig", description="Dig up today's Zappese fragments")
    async def dig_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load()
        if not lex:
            await interaction.followup.send("Zappese isn't set up yet.", ephemeral=True)
            return
        ok, test, why = self._playable(interaction)
        if not ok:
            await interaction.followup.send(why, ephemeral=True)
            return
        uid = str(interaction.user.id)
        wallet, holdings, why = await self.holder(uid)
        if not wallet:
            await interaction.followup.send(why, ephemeral=True)
            return
        day = self.today()
        items = await self._items(uid)
        cards = E.deal_cards(lex, uid, day, holdings, items.get("swap"))
        done = {j["card_slot"]: j for j in await self._todays_jobs(uid, day)}
        for c in cards:
            hd = c["holding"]
            card = E.build_card(lex, hd, day)
            pressed = done.get(c["slot"])
            if pressed and int(pressed["zappy_asset_id"]) == int(hd["asset_id"]):
                await self.send_card(interaction, hd, card, test, pressed=pressed)
            else:
                await self.send_card(interaction, hd, card, test, day=day, slot=c["slot"])

    async def handle_press(self, interaction: discord.Interaction, day_s: str, slot: int, asset_id: int, index: int):
        day = _parse_day(day_s)
        today = self.today()
        if day != today:
            await interaction.response.send_message("That fragment was from another day. Run `/zappese dig` for today's.",
                                                    ephemeral=True)
            return
        await interaction.response.defer()
        lex = await self.load()
        ok, test, why = self._playable(interaction) if lex else (False, False, "Zappese isn't set up yet.")
        if not ok:
            await interaction.followup.send(why, ephemeral=True)
            return
        uid = str(interaction.user.id)
        wallet, holdings, why = await self.holder(uid)
        if not wallet:
            await interaction.followup.send(why, ephemeral=True)
            return
        items = await self._items(uid)
        cards = E.deal_cards(lex, uid, day, holdings, items.get("swap"))
        dealt = next((c for c in cards if c["slot"] == slot and int(c["holding"]["asset_id"]) == asset_id), None)
        if not dealt:
            await interaction.followup.send("That fragment isn't yours. Run `/zappese dig` for your own.",
                                            ephemeral=True)
            return
        hd = dealt["holding"]
        card = E.build_card(lex, hd, day)
        if not 0 <= index < len(card["buttons"]):
            await interaction.followup.send("That fragment changed. Run `/zappese dig` again.", ephemeral=True)
            return
        btn = card["buttons"][index]
        word = btn["word"] if not btn["decoy"] else E.decoy_target(card, random.Random())
        if not word or word not in lex.words:
            await interaction.followup.send("That fragment changed. Run `/zappese dig` again.", ephemeral=True)
            return
        snap = E.press_snapshot(lex, word, day)
        etype = (snap.get("effect") or {}).get("type")
        now = datetime.now(timezone.utc)
        if etype == "pack_bonus":
            res = await self._q(lambda: self.db.table("zappese_jobs").select("id").eq("discord_user_id", uid)
                                .eq("status", "working").execute())
            snap["active_jobs"] = len(res.data or [])
        own = sorted({E.dialect_of(lex, x) for x in holdings})
        hours = snap["hours"]
        away = timedelta(minutes=hours * float(self.settings.get("test_minutes_per_hour", 1))) if test \
            else timedelta(hours=hours)
        row = {
            "kind": "job", "discord_user_id": uid, "wallet": wallet, "zappy_asset_id": int(hd["asset_id"]),
            "zappy_name": hd["name"], "card_date": day.isoformat(), "card_slot": slot,
            "shown_words": [{"word": b["word"], "glyph": b["glyph"], "decoy": b["decoy"]} for b in card["buttons"]],
            "chosen_word": word, "pressed_glyph": btn["glyph"], "pressed_hand": btn["hand"], "decoy": btn["decoy"],
            "meta": {"snap": snap, "dialect": card["dialect"], "own_dialects": own, "line": card["line"],
                     "channel_id": str(interaction.channel_id) if test else None,
                     "image_url": hd.get("image_url")},
            "started_at": now.isoformat(), "returns_at": (now + away).isoformat(), "status": "working",
            "test": test,
        }
        try:
            await self._q(lambda: self.db.table("zappese_jobs").insert(row).execute())
        except Exception as e:
            msg = str(e)
            if "duplicate" in msg or "23505" in msg:
                await interaction.followup.send("That Zappy has already been in the archive today.", ephemeral=True)
            else:
                print(f"[zappese] press insert failed: {e}")
                await interaction.followup.send("Something went wrong. Try again in a bit.", ephemeral=True)
            return
        poll_gate.wake(GATE)
        try:
            f = await self.card_file(hd, card, test, row)
            if f:
                await interaction.edit_original_response(attachments=[f], embed=None, view=None)
            else:
                await interaction.edit_original_response(embed=self.card_embed(hd, card, test, row), view=None)
        except discord.HTTPException:
            pass
        if not test and self.channel():
            await self.channel().send(f"<@{uid}> sends **{discord.utils.escape_markdown(hd['name'])}** into the archive.",
                                      allowed_mentions=QUIET)

    # ── swap ─────────────────────────────────────────────────────────────────

    @zappese.command(name="swap", description="Once a day, swap one unread fragment for a Zappy you pick")
    @app_commands.describe(card="Which fragment to swap (1 is the first)", zappy="The Zappy to read it instead")
    async def swap_cmd(self, interaction: discord.Interaction, card: app_commands.Range[int, 1, 4], zappy: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load()
        ok, test, why = self._playable(interaction) if lex else (False, False, "Zappese isn't set up yet.")
        if not ok:
            await interaction.followup.send(why, ephemeral=True)
            return
        uid = str(interaction.user.id)
        wallet, holdings, why = await self.holder(uid)
        if not wallet:
            await interaction.followup.send(why, ephemeral=True)
            return
        day = self.today()
        items = await self._items(uid)
        if items.get("last_swap_date") == day.isoformat():
            await interaction.followup.send("You've already swapped a fragment today.", ephemeral=True)
            return
        cards = E.deal_cards(lex, uid, day, holdings, items.get("swap"))
        slot = card - 1
        if slot >= len(cards):
            await interaction.followup.send(f"You have {len(cards)} fragment(s) today.", ephemeral=True)
            return
        jobs = await self._todays_jobs(uid, day)
        if any(j["card_slot"] == slot for j in jobs):
            await interaction.followup.send("That fragment has already been read.", ephemeral=True)
            return
        target = next((x for x in holdings if str(x["asset_id"]) == zappy.strip()), None) or \
            next((x for x in holdings if x["name"].lower() == zappy.strip().lower()), None)
        if not target:
            await interaction.followup.send("Pick one of your own Zappies from the list.", ephemeral=True)
            return
        if any(int(c["holding"]["asset_id"]) == int(target["asset_id"]) for c in cards):
            await interaction.followup.send("That Zappy is already on one of today's fragments.", ephemeral=True)
            return
        if any(int(j["zappy_asset_id"]) == int(target["asset_id"]) for j in jobs):
            await interaction.followup.send("That Zappy has already been in the archive today.", ephemeral=True)
            return
        items.update({"last_swap_date": day.isoformat(),
                      "swap": {"date": day.isoformat(), "slot": slot, "asset_id": int(target["asset_id"])}})
        items.pop("updated_at", None)
        await self._save_items(items)
        new = E.build_card(lex, target, day)
        await self.send_card(interaction, target, new, test, day=day, slot=slot)

    @swap_cmd.autocomplete("zappy")
    async def swap_auto(self, interaction: discord.Interaction, current: str):
        wallet, holdings, _ = await self.holder(str(interaction.user.id))
        cur = (current or "").lower()
        hits = [x for x in holdings if cur in x["name"].lower()][:25]
        return [app_commands.Choice(name=x["name"][:100], value=str(x["asset_id"])) for x in hits]

    @zappese.command(name="glyph", description="Post a glyph you've seen on your fragments, to talk about it")
    async def glyph_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load()
        uid = str(interaction.user.id)
        res = await self._q(lambda: self.db.table("zappese_jobs").select(
            "zappy_name,card_date,shown_words,pressed_glyph,pressed_hand")
            .eq("discord_user_id", uid).eq("kind", "job").order("started_at", desc=True).limit(40).execute())
        seen, have = [], set()
        for r in res.data or []:
            hand = int(r.get("pressed_hand") or 0)
            day = datetime.fromisoformat(r["card_date"]).strftime("%b %-d")
            glyphs = [r.get("pressed_glyph")] + [b.get("glyph") for b in r.get("shown_words") or []]
            for gid in glyphs:
                if gid is None or (int(gid), hand) in have or int(gid) not in self.glyph_specs:
                    continue
                have.add((int(gid), hand))
                seen.append({"glyph": int(gid), "hand": hand, "day": day, "zappy": r.get("zappy_name") or "a Zappy",
                             "pressed": gid == r.get("pressed_glyph")})
        if not seen:
            await interaction.followup.send("You haven't seen any glyphs yet. Try `/zappese dig`.", ephemeral=True)
            return
        await interaction.followup.send("Pick a glyph from your own fragments. I'll post it here, with nothing about "
                                        "what it means.", view=ShareGlyphView(self, seen[:25]), ephemeral=True)

    # ── history, translate, give ─────────────────────────────────────────────

    @zappese.command(name="history", description="Your own past fragments and what came back (private)")
    async def history_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load()
        uid = str(interaction.user.id)
        res = await self._q(lambda: self.db.table("zappese_jobs").select(
            "zappy_name,card_date,pressed_glyph,pressed_hand,status,report_text,payout,nft_name,translator,test")
            .eq("discord_user_id", uid).eq("kind", "job").order("started_at", desc=True)
            .limit(HISTORY_LIMIT).execute())
        rows = res.data or []
        if not rows:
            await interaction.followup.send("No fragments yet. Try `/zappese dig`.", ephemeral=True)
            return
        lines = []
        for r in rows:
            g = self.emoji_text(r["pressed_glyph"], r.get("pressed_hand") or 0) or \
                _fallback_label(r["pressed_glyph"], r.get("pressed_hand") or 0)
            day = datetime.fromisoformat(r["card_date"]).strftime("%b %-d")
            if r["status"] != "complete":
                lines.append(f"**{day}** · {discord.utils.escape_markdown(r['zappy_name'] or '')} · {g} · away")
                continue
            pay = float(r.get("payout") or 0)
            tail = f"+{pay:g} ALGO found" if pay else "nothing recovered"
            if r.get("nft_name"):
                tail += f", {r['nft_name']}"
            if r.get("translator"):
                tail += ", a Translator"
            if r.get("test"):
                tail += " (test)"
            lines.append(f"**{day}** · {discord.utils.escape_markdown(r['zappy_name'] or '')} · {g}\n"
                         f"> *{r.get('report_text') or ''}* · {tail}")
        embed = discord.Embed(title="Your recovered fragments", description="\n".join(lines)[:4000], color=GOLD)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @zappese.command(name="translate", description="Use a Zappy Translator to read one word (private)")
    @app_commands.describe(word="A spelled Zappese word from a fragment or report")
    async def translate_cmd(self, interaction: discord.Interaction, word: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load()
        if not lex:
            await interaction.followup.send("Zappese isn't set up yet.", ephemeral=True)
            return
        uid = str(interaction.user.id)
        items = await self._items(uid)
        if int(items.get("translators") or 0) <= 0:
            await interaction.followup.send("You don't have a Zappy Translator. Some digs turn one up.",
                                            ephemeral=True)
            return
        w = word.strip().lower().strip(".,!?")
        if w not in lex.words:
            await interaction.followup.send("Your Translator doesn't know that word. It's still yours.",
                                            ephemeral=True)
            return
        m = lex.meaning_of(w, self.today())
        base = lex.words[w]
        where = f" ({base.dialect} dialect)" if base.dialect in E.DIALECTS else ""
        items["translators"] = int(items["translators"]) - 1
        items["translated_words"] = list(items.get("translated_words") or []) + [w]
        items.pop("updated_at", None)
        await self._save_items(items)
        await interaction.followup.send(
            f"📜 **{w}**{where}: {m.meaning_text or 'it means something, but the Translator can’t say what.'}\n"
            f"Translators left: {items['translators']}.", ephemeral=True)

    @zappese.command(name="give", description="Give one of your Zappy Translators to another holder")
    async def give_cmd(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        if member.bot or member.id == interaction.user.id:
            await interaction.followup.send("Pick another holder.", ephemeral=True)
            return
        mine = await self._items(uid)
        if int(mine.get("translators") or 0) <= 0:
            await interaction.followup.send("You don't have a Translator to give.", ephemeral=True)
            return
        theirs = await self._items(str(member.id))
        mine["translators"] = int(mine["translators"]) - 1
        theirs["translators"] = int(theirs.get("translators") or 0) + 1
        mine.pop("updated_at", None)
        theirs.pop("updated_at", None)
        await self._save_items(mine)
        await self._save_items(theirs)
        await interaction.followup.send(f"Gave a Zappy Translator to {member.mention}.", ephemeral=True,
                                        allowed_mentions=QUIET)

    # ── resolver ─────────────────────────────────────────────────────────────

    @tasks.loop(seconds=30)
    async def resolver(self):
        gate = poll_gate.gate(GATE)
        now = datetime.now(timezone.utc)
        if not gate.ready(now):
            return
        try:
            lex = await self.load()
            res = await self._q(lambda: self.db.table("zappese_jobs").select("*").eq("status", "working")
                                .lte("returns_at", gate.horizon(now).isoformat()).order("returns_at")
                                .limit(300).execute())
            rows = res.data or []
        except Exception as e:
            wait = gate.failed(now)
            print(f"[zappese] resolver read failed, next try in {wait}: {e}")
            return
        due = [r for r in rows if poll_gate.parse_ts(r["returns_at"]) <= now]
        later = [poll_gate.parse_ts(r["returns_at"]) for r in rows if r not in due]
        try:
            if due and lex:
                done = await self._resolve(lex, due)
                await self._post_reports(done)
            if self.settings.get("enabled"):
                await self._pay()
        except Exception as e:
            print(f"[zappese] resolver error: {e}")
            gate.failed(now)
            return
        gate.schedule(poll_gate.earliest(later), now)

    @resolver.before_loop
    async def before_resolver(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(90)     # Spark Jobs waits 60s and Spark Office 150s after boot

    async def _resolve(self, lex: E.Lexicon, rows: list[dict]) -> list[dict]:
        today = self.today()
        start = E.day_start(today, self.day_start_hour())
        dates = sorted({r["card_date"] for r in rows})
        res = await self._q(lambda: self.db.table("zappese_jobs").select(
            "id,discord_user_id,chosen_word,outcome,status,payout,test,resolved_at,kind,card_date")
            .in_("card_date", dates).execute())
        todays = res.data or []
        # The daily cap counts what was paid out today, including later parts
        # of jobs from earlier days.
        paid_today = await self._q(lambda: self.db.table("zappese_jobs").select("payout")
                                   .eq("status", "complete").eq("test", False)
                                   .gte("resolved_at", start.isoformat()).execute())
        spent = sum(float(r.get("payout") or 0) for r in paid_today.data or [])
        misses: dict[str, int] = {}
        for r in todays:
            if r.get("outcome") == "out:nothing":
                misses[r["card_date"]] = misses.get(r["card_date"], 0) + 1
        hero_today = [(r["card_date"], r["discord_user_id"], r["chosen_word"]) for r in todays
                      if r.get("kind") == "job" and r.get("chosen_word") in lex.words
                      and lex.words[r["chosen_word"]].kind == "hero"]
        cap = float(self.settings.get("daily_cap_algo", 3.0))

        # A word that counts other holders' misses goes last in a batch.
        def counts_misses(r):
            w = lex.words.get(r.get("chosen_word") or "")
            return bool(w and (w.effect or {}).get("type") == "frenzy")

        done = []
        for row in sorted(rows, key=counts_misses):
            try:
                out = await self._resolve_one(lex, row, misses.get(row["card_date"], 0), hero_today, todays,
                                              spent, cap)
            except Exception as e:
                print(f"[zappese] couldn't resolve job {row.get('id')}: {e}")
                continue
            if not row.get("test"):
                spent += float(out.get("payout") or 0)
            if out.get("outcome") == "out:nothing":
                misses[row["card_date"]] = misses.get(row["card_date"], 0) + 1
            done.append(out)
        return done

    async def _resolve_one(self, lex, row, misses_today, hero_today, todays, spent, cap) -> dict:
        rng = random.Random()
        meta = row.get("meta") or {}
        test = bool(row.get("test"))
        uid = row["discord_user_id"]
        day = date.fromisoformat(row["card_date"])
        now = datetime.now(timezone.utc)

        if row.get("kind") == "part":
            algo = float(meta.get("part_algo") or 0)
            if not test and spent + algo > cap:
                algo = 0.0
            text, _ = E.build_report(lex, word=row["chosen_word"], glyph_text=None, dialect=meta.get("dialect", ""),
                                     outcome="out:parts" if algo else "out:nothing", hours=meta.get("snap", {}).get("hours", 4),
                                     day=day, rng=rng, settings={**self.settings, "loose_chance": 1.0})
            upd = {"status": "complete", "resolved_at": now.isoformat(), "outcome": "out:parts",
                   "payout": algo, "report_text": text}
            await self._q(lambda: self.db.table("zappese_jobs").update(upd).eq("id", row["id"]).execute())
            return {**row, **upd}

        snap = meta.get("snap") or E.press_snapshot(lex, row["chosen_word"], day)
        etype = (snap.get("effect") or {}).get("type")
        ctx = {"active_jobs": snap.get("active_jobs", 0), "misses_today": misses_today}
        if etype == "miss_streak":
            res = await self._q(lambda: self.db.table("zappese_jobs").select("outcome").eq("discord_user_id", uid)
                                .eq("kind", "job").eq("status", "complete").order("resolved_at", desc=True)
                                .limit(10).execute())
            streak = 0
            for r in res.data or []:
                if r.get("outcome") != "out:nothing":
                    break
                streak += 1
            ctx["miss_streak"] = streak
        if etype != "steady_others":
            for r in todays:
                w = lex.words.get(r.get("chosen_word") or "")
                if r["discord_user_id"] == uid and r["card_date"] == row["card_date"] and w and w.kind == "hero" and \
                        (w.effect or {}).get("type") == "steady_others":
                    ctx["steady_boost"] = float(w.effect.get("boost", .15))
                    break

        result = E.resolve_job(snap, self.settings, ctx, rng)
        algo = result["algo"]
        parts = result.get("parts")
        pay_now = parts[0] if parts else algo
        outcome = result["outcome"]
        if not test and pay_now and spent + pay_now > cap:
            print(f"[zappese] daily cap reached, job {row['id']} pays 0 (would have been {pay_now})")
            pay_now, parts, outcome = 0.0, None, "out:nothing"

        extra = []
        if etype == "foreign_word":
            fw = E.foreign_word(lex, set(meta.get("own_dialects") or []), rng)
            if fw:
                extra.append(fw)
        others = [w for d, u, w in hero_today if u != uid and d == row["card_date"]]
        if others and rng.random() < float(self.settings.get("hero_echo_chance", .15)):
            extra.append(rng.choice(others))
        glyph_text = self.emoji_text(row.get("pressed_glyph"), row.get("pressed_hand") or 0)
        text, rosetta = E.build_report(lex, word=row["chosen_word"], glyph_text=glyph_text,
                                       dialect=meta.get("dialect", ""), outcome=outcome, hours=snap["hours"],
                                       day=day, rng=rng, settings=self.settings, extra_tokens=extra)

        translator = rng.random() < float(self.settings.get("translator_chance", .01))
        nft_asa = nft_name = None
        if not test and rng.random() < float(self.settings.get("nft_chance", .002)):
            from nft_rewards import award_nft_prize
            prize = await award_nft_prize(uid, row["wallet"], source="zappese")
            if prize.get("success"):
                nft_asa, nft_name = prize["asset_id"], prize["name"]

        upd = {"status": "complete", "resolved_at": now.isoformat(), "outcome": outcome, "payout": pay_now,
               "report_text": text, "translator": translator, "nft_prize": nft_asa, "nft_name": nft_name,
               "meta": {**meta, "band": result["band"], "rosetta": rosetta, "parts": parts}}
        await self._q(lambda: self.db.table("zappese_jobs").update(upd).eq("id", row["id"]).execute())

        if parts and len(parts) > 1:
            for i, part in enumerate(parts[1:], start=1):
                later = now + (timedelta(minutes=i * 24 * float(self.settings.get("test_minutes_per_hour", 1)))
                               if test else timedelta(hours=24 * i))
                child = {k: row[k] for k in ("discord_user_id", "wallet", "zappy_asset_id", "zappy_name",
                                             "card_date", "chosen_word", "pressed_glyph", "pressed_hand", "test")}
                child.update({"kind": "part", "parent_id": row["id"], "returns_at": later.isoformat(),
                              "status": "working", "meta": {**meta, "part_algo": part, "part": i + 1}})
                await self._q(lambda c=child: self.db.table("zappese_jobs").insert(c).execute())
            poll_gate.wake(GATE)

        if translator:
            items = await self._items(uid)
            items["translators"] = int(items.get("translators") or 0) + 1
            items.pop("updated_at", None)
            await self._save_items(items)
        return {**row, **upd}

    async def _pay(self):
        """One ALGO payment per wallet for everything unpaid, like Spark Jobs."""
        from algo_layer import _send_algo
        from algo_quota_guard import is_quota_blocked
        if await asyncio.to_thread(is_quota_blocked):
            return
        res = await self._q(lambda: self.db.table("zappese_jobs").select("id,wallet,payout")
                            .eq("status", "complete").eq("paid", False).eq("test", False).gt("payout", 0)
                            .limit(500).execute())
        by_wallet: dict[str, list] = {}
        for r in res.data or []:
            by_wallet.setdefault(r["wallet"], []).append(r)
        for wallet, rows in by_wallet.items():
            total = round(sum(float(r["payout"]) for r in rows), 4)
            if total <= 0:
                continue
            ids = [r["id"] for r in rows]
            try:
                txid = await asyncio.to_thread(_send_algo, wallet, int(round(total * 1_000_000)),
                                               f"zappese:payout:{wallet[:8]}")
                await self._q(lambda: self.db.table("zappese_jobs").update({"paid": True, "tx_id": txid})
                              .in_("id", ids).execute())
                print(f"[zappese] paid {total} ALGO to {wallet[:8]}... ({len(rows)} jobs) txid={txid}")
            except Exception as e:
                print(f"[zappese] payout failed for {wallet[:8]}...: {e}; will retry")

    async def _post_reports(self, done: list[dict]):
        groups: dict[tuple, list] = {}
        for r in done:
            test = bool(r.get("test"))
            ch_id = (r.get("meta") or {}).get("channel_id") if test else CHANNEL_ID
            if not ch_id:
                continue
            groups.setdefault((int(ch_id), r["discord_user_id"], test), []).append(r)
        for (ch_id, uid, test), rows in groups.items():
            ch = self.bot.get_channel(ch_id)
            if not ch:
                continue
            lines, files = [], []
            for n, r in enumerate(rows):
                pay = float(r.get("payout") or 0)
                if r.get("kind") == "part":
                    pay_line = f"+{pay:g} ALGO found" if pay else "Nothing recovered this time"
                else:
                    parts = (r.get("meta") or {}).get("parts")
                    pay_line = (f"+{pay:g} ALGO now, more on each of the next two days" if parts and pay
                                else (f"+{pay:g} ALGO found" if pay else "Nothing recovered this time"))
                extras_txt, extras_md = [], []
                if r.get("nft_name"):
                    extras_txt.append(f"Found {r['nft_name']}! Opt in to the ASA and run /claimnft to collect it.")
                    extras_md.append(f"🎁 Found **{r['nft_name']}**! Opt in to the ASA and run `/claimnft` to collect it.")
                if r.get("translator"):
                    extras_txt.append("Found a Zappy Translator! Use /zappese translate to read one word.")
                    extras_md.append("📜 Found a Zappy Translator! Use `/zappese translate` to read one word.")
                line = f"**{discord.utils.escape_markdown(r.get('zappy_name') or '')}**: *{r.get('report_text')}*\n"
                lines.append(line + "\n".join([pay_line] + extras_md))
                files.append(await self.report_file(r, pay_line, extras_txt, n))
            if files and all(files):
                # Drawn slips, ten to a message (Discord's limit)
                for i in range(0, len(files), 10):
                    try:
                        await ch.send(content=f"<@{uid}>" if i == 0 else None, files=files[i:i + 10],
                                      allowed_mentions=QUIET)
                    except discord.HTTPException as e:
                        print(f"[zappese] couldn't post report: {e}")
                continue
            embed = discord.Embed(description="\n\n".join(lines)[:4000], color=GOLD)
            if test:
                embed.set_footer(text="Zappese test mode: no ALGO or NFTs sent")
            try:
                await ch.send(content=f"<@{uid}>", embed=embed, allowed_mentions=QUIET)
            except discord.HTTPException as e:
                print(f"[zappese] couldn't post report: {e}")

    # ── admin ────────────────────────────────────────────────────────────────

    admin = app_commands.Group(name="zappese-admin", description="Zappese settings (admin)",
                               default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    @admin.command(name="status", description="Is Zappese ready? Words, glyphs, key, today's numbers")
    async def status_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load(force=True)
        kinds: dict[str, int] = {}
        for w in (lex.words.values() if lex else []):
            kinds[w.kind] = kinds.get(w.kind, 0) + 1
        need = {(int(w.glyph_id), h) for w in (lex.words.values() if lex else [])
                if w.glyph_id is not None for h in range(E.HANDS)} | {(0, h) for h in range(E.HANDS)}
        have = {(g, int(h)) for g, m in self.emoji.items() for h in m}
        today = self.today()
        res = await self._q(lambda: self.db.table("zappese_jobs").select("payout,status,test")
                            .eq("card_date", today.isoformat()).execute())
        rows = res.data or []
        live_rows = [r for r in rows if not r.get("test")]
        scale = os.environ.get("SPARK_JOBS_PAYOUT_SCALE", "1.0")
        opens = E.day_start(today + timedelta(days=1), self.day_start_hour())
        lines = [
            f"**Switched on:** {'yes' if self.settings.get('enabled') else 'no (admins can play in test mode)'}",
            f"**Next fragments open:** <t:{int(opens.timestamp())}:f>",
            f"**Channel:** {f'<#{CHANNEL_ID}>' if self.channel() else 'not set (ZAPPESE_CHANNEL_ID)'}",
            f"**Words:** {sum(kinds.values())} " + (", ".join(f"{v} {k}" for k, v in sorted(kinds.items())) or "none"),
            f"**Glyph emoji uploaded:** {len(need & have)} of {len(need)}",
            f"**Supabase key:** {_key_kind()}" + ("" if _key_kind() in ("service_role", "secret")
                                                   else " (the tables need the service_role / secret key)"),
            f"**Today:** {len(live_rows)} digs, {sum(float(r.get('payout') or 0) for r in live_rows):g} ALGO "
            f"of the {self.settings.get('daily_cap_algo')} cap; {len(rows) - len(live_rows)} test digs",
            f"**Expected ALGO per press:** {E.expected_algo_per_job(lex, self.settings) if lex else 0}",
            f"**Spark Jobs payout scale:** {scale}" + (" (set SPARK_JOBS_PAYOUT_SCALE=0.5 to fund Zappese)"
                                                        if scale in ("1", "1.0") else ""),
        ]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @admin.command(name="switch", description="Turn Zappese on or off for everyone")
    @app_commands.choices(state=[app_commands.Choice(name="on", value="on"),
                                 app_commands.Choice(name="off", value="off")])
    async def switch_cmd(self, interaction: discord.Interaction, state: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load(force=True)
        if state.value == "on":
            if not lex:
                await interaction.followup.send("There are no words yet. Run the seed SQL first.", ephemeral=True)
                return
            if not self.channel():
                await interaction.followup.send("Set ZAPPESE_CHANNEL_ID first, so reports have somewhere to go.",
                                                ephemeral=True)
                return
        self.settings["enabled"] = state.value == "on"
        await self.save_settings()
        await interaction.followup.send(f"Zappese is {'on for everyone' if self.settings['enabled'] else 'off'}.",
                                        ephemeral=True)

    @admin.command(name="set", description="Change a Zappese number (payouts, odds, chances)")
    @app_commands.choices(setting=[app_commands.Choice(name=k, value=k) for k in TUNABLE[:25]])
    async def set_cmd(self, interaction: discord.Interaction, setting: app_commands.Choice[str], value: float):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load(force=True)
        if value < 0 or (setting.value.endswith("_chance") and value > 1):
            await interaction.followup.send("That value is out of range.", ephemeral=True)
            return
        old = self.settings.get(setting.value)
        self.settings[setting.value] = value
        await self.save_settings()
        await interaction.followup.send(f"**{setting.value}**: {old} → {value}", ephemeral=True)

    @admin.command(name="budget", description="Compare Zappese and Spark Jobs ALGO over the last 30 days")
    async def budget_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load()
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        try:
            sj = await self._q(lambda: self.db.table("spark_job_payouts").select("total_algo")
                               .gte("created_at", since).limit(5000).execute())
            spark = sum(float(r.get("total_algo") or 0) for r in sj.data or [])
            spark_line = f"{spark:g} ALGO"
        except Exception as e:
            spark_line = f"couldn't read ({str(e)[:80]})"
        zs = await self._q(lambda: self.db.table("zappese_jobs").select("payout,status")
                           .eq("test", False).gte("started_at", since).limit(20000).execute())
        zrows = zs.data or []
        zpaid = sum(float(r.get("payout") or 0) for r in zrows)
        per = E.expected_algo_per_job(lex, self.settings) if lex else 0
        await interaction.followup.send(
            f"**Last 30 days**\nSpark Jobs paid: {spark_line}\nZappese paid: {zpaid:g} ALGO over {len(zrows)} digs\n"
            f"Zappese expects about {per} ALGO a press at today's settings.\n"
            "To keep the two even, Zappese should pay about what Spark Jobs gave up when its payouts were halved. "
            "Change `base_amount` or `odds_scale` with `/zappese-admin set`.", ephemeral=True)

    # ── glyph emoji ──────────────────────────────────────────────────────────

    async def _create_emoji(self, gid: int, hand: int) -> str:
        spec = self.glyph_specs[gid]
        png = G.glyph_png(spec, hand)
        name = "z" + pysecrets.token_hex(6)          # random, so the name gives nothing away
        create = getattr(self.bot, "create_application_emoji", None)
        if not create:
            raise RuntimeError("this discord.py is too old for bot-owned emoji (needs 2.5+)")
        em = await create(name=name, image=png)
        return f"<:{em.name}:{em.id}>"

    async def _save_glyph_emoji(self, gid: int):
        m = self.emoji.get(gid, {})
        await self._q(lambda: self.db.table("zappese_glyphs").update({"emoji": m}).eq("glyph_id", gid).execute())

    async def _upload_missing(self, report):
        made = failed = 0
        for gid in sorted(self.glyph_specs):
            for hand in range(E.HANDS):
                if str(hand) in self.emoji.get(gid, {}):
                    continue
                try:
                    self.emoji.setdefault(gid, {})[str(hand)] = await self._create_emoji(gid, hand)
                    await self._save_glyph_emoji(gid)
                    made += 1
                except discord.HTTPException as e:
                    failed += 1
                    print(f"[zappese] emoji upload failed for glyph {gid} hand {hand}: {e}")
                    await asyncio.sleep(10)
                await asyncio.sleep(1.2)
        await report(f"Glyph upload finished: {made} made, {failed} failed. "
                     "Run it again to retry any that failed.")

    @admin.command(name="upload-glyphs", description="Make the bot-owned glyph emoji (about 520, takes a while)")
    async def upload_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load(force=True)
        if not self.glyph_specs:
            await interaction.followup.send("No glyphs yet. Run the seed SQL first.", ephemeral=True)
            return
        if self._upload_task and not self._upload_task.done():
            await interaction.followup.send("An upload is already running.", ephemeral=True)
            return
        if not hasattr(self.bot, "create_application_emoji"):
            await interaction.followup.send("This bot's discord.py is too old for bot-owned emoji (needs 2.5 or newer).",
                                            ephemeral=True)
            return
        missing = sum(1 for g in self.glyph_specs for h in range(E.HANDS) if str(h) not in self.emoji.get(g, {}))
        user = interaction.user

        async def report(msg):
            try:
                await user.send(msg)
            except discord.HTTPException:
                print(f"[zappese] {msg}")

        self._upload_task = asyncio.create_task(self._upload_missing(report))
        await interaction.followup.send(f"Uploading {missing} glyph emoji in the background. "
                                        "I'll DM you when it's done.", ephemeral=True)

    @admin.command(name="glyph-sheet", description="See every glyph on one sheet (only you see it)")
    @app_commands.describe(hands="Show all four hands of the first 30 glyphs")
    async def sheet_cmd(self, interaction: discord.Interaction, hands: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load(force=True)
        items = sorted(self.glyph_specs.items())
        if not items:
            await interaction.followup.send("No glyphs yet.", ephemeral=True)
            return
        if hands:
            png = await asyncio.to_thread(G.contact_sheet, items[:30], (0, 1, 2, 3), 6, 96, "Zappese glyphs, four hands")
        else:
            png = await asyncio.to_thread(G.contact_sheet, items)
        await interaction.followup.send("Reroll any glyph you don't like with `/zappese-admin reroll-glyph`.",
                                        file=discord.File(io.BytesIO(png), filename="glyphs.png"),
                                        ephemeral=True)

    @admin.command(name="reroll-glyph", description="Replace one glyph with a new one")
    async def reroll_cmd(self, interaction: discord.Interaction, glyph_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.load(force=True)
        if glyph_id not in self.glyph_specs or glyph_id == 0:
            await interaction.followup.send("No such glyph.", ephemeral=True)
            return
        others = [s for g, s in self.glyph_specs.items() if g not in (glyph_id, 0)]
        builder = await asyncio.to_thread(G.GlyphBuilder, random.Random(), others)
        spec = await asyncio.to_thread(builder.add)
        old = self.emoji.get(glyph_id, {})
        await self._delete_emoji(old.values())
        self.glyph_specs[glyph_id] = spec
        self.emoji[glyph_id] = {}
        await self._q(lambda: self.db.table("zappese_glyphs").update({"spec": spec, "emoji": {}})
                      .eq("glyph_id", glyph_id).execute())
        made = 0
        if hasattr(self.bot, "create_application_emoji"):
            for hand in range(E.HANDS):
                try:
                    self.emoji[glyph_id][str(hand)] = await self._create_emoji(glyph_id, hand)
                    made += 1
                except discord.HTTPException as e:
                    print(f"[zappese] reroll upload failed: {e}")
            await self._save_glyph_emoji(glyph_id)
        png = await asyncio.to_thread(G.contact_sheet, [(glyph_id, spec)], (0, 1, 2, 3), 1, 96, f"Glyph #{glyph_id}")
        await interaction.followup.send(f"Glyph #{glyph_id} is new ({made} of 4 hands uploaded).",
                                        file=discord.File(io.BytesIO(png), filename="glyph.png"),
                                        ephemeral=True)

    async def _delete_emoji(self, texts):
        fetch = getattr(self.bot, "fetch_application_emoji", None)
        for t in texts:
            try:
                eid = int(str(t).rstrip(">").split(":")[-1])
                if fetch:
                    em = await fetch(eid)
                    await em.delete()
            except Exception as e:
                print(f"[zappese] couldn't delete old glyph emoji {t}: {e}")

    # ── Hero words (no code change needed for a new Hero) ────────────────────

    @admin.command(name="hero-words", description="Which Heroes have a Zappese word, and which still need one")
    async def hero_words_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load(force=True)
        have = {w.hero.lower(): w for w in (lex.words.values() if lex else []) if w.kind == "hero" and w.hero}
        known = sorted(set(HERO_ASSET_IDS.values()) | {"King"})
        lines = []
        for name in known:
            w = have.get(name.lower())
            if w:
                lines.append(f"✅ **{name}**: {w.word} · {(w.effect or {}).get('type', 'none')}")
            else:
                lines.append(f"⬜ **{name}**: no word yet")
        extra = [w for k, w in have.items() if k not in {n.lower() for n in known}]
        for w in extra:
            lines.append(f"✅ **{w.hero}** (not in the bot's Hero list yet): {w.word}")
        lines.append("\nAdd one with `/zappese-admin hero-word`. Effects: " + ", ".join(sorted(E.EFFECTS)))
        await interaction.followup.send("\n".join(lines)[:1990], ephemeral=True)

    @admin.command(name="hero-word", description="Give a Hero its Old Zappese word (or replace it)")
    @app_commands.describe(hero="The Hero's name as the bot knows it, e.g. Porcupine",
                           word="Its signature word, e.g. kwillzz",
                           effect="What the word does on a dig",
                           numbers='Optional numbers for the effect as JSON, e.g. {"floor": 0.5}',
                           meaning="Optional plain-English meaning a Translator shows")
    @app_commands.choices(effect=[app_commands.Choice(name=f"{k}: {v['desc']}"[:100], value=k)
                                  for k, v in list(E.EFFECTS.items())[:25]])
    async def hero_word_cmd(self, interaction: discord.Interaction, hero: str, word: str,
                            effect: app_commands.Choice[str], numbers: str | None = None,
                            meaning: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        lex = await self.load(force=True)
        w = word.strip().lower()
        if not w or len(w) > 20 or any(c.isspace() for c in w):
            await interaction.followup.send("A Hero word is one word, up to 20 letters.", ephemeral=True)
            return
        if lex and w in lex.words and lex.words[w].hero and lex.words[w].hero.lower() != hero.lower():
            await interaction.followup.send("That word already belongs to another Hero.", ephemeral=True)
            return
        if lex and w in lex.words and lex.words[w].kind != "hero":
            await interaction.followup.send("That word is already used in Zappese. Pick another.", ephemeral=True)
            return
        eff = {"type": effect.value, **E.EFFECTS[effect.value]["params"]}
        if numbers:
            try:
                extra = json.loads(numbers)
                if not isinstance(extra, dict):
                    raise ValueError
                eff.update({k: v for k, v in extra.items() if k != "type"})
            except ValueError:
                await interaction.followup.send('The numbers need to be JSON, like {"floor": 0.5}.', ephemeral=True)
                return
        hero_name = hero.strip()
        asset = KING_ASA if hero_name.lower() == "king" else None
        old = lex.heroes.get(hero_name.lower()) if lex else None
        glyph_id = old.glyph_id if old else None
        if glyph_id is None:
            others = [s for g, s in self.glyph_specs.items() if g != 0]
            builder = await asyncio.to_thread(G.GlyphBuilder, random.Random(), others)
            spec = await asyncio.to_thread(builder.add)
            glyph_id = (max(self.glyph_specs) + 1) if self.glyph_specs else 1
            await self._q(lambda: self.db.table("zappese_glyphs").insert({"glyph_id": glyph_id, "spec": spec}).execute())
            self.glyph_specs[glyph_id] = spec
        if old:
            await self._q(lambda: self.db.table("zappese_words").update({"active": False})
                          .eq("word", old.word).execute())
        row = {"word": w, "kind": "hero", "dialect": "hero", "pool": "hero",
               "meaning_key": f"hero:{hero_name.lower()}", "hero": hero_name, "hero_asset_id": asset,
               "meaning_text": meaning or E.EFFECTS[effect.value]["desc"], "time_hours": 4, "pay_mult": 1.0,
               "risk": "mid", "p_hit": 0.36, "effect": eff, "glyph_id": glyph_id, "active": True}
        await self._q(lambda: self.db.table("zappese_words").upsert(row, on_conflict="word").execute())
        made = 0
        if hasattr(self.bot, "create_application_emoji"):
            for hand in range(E.HANDS):
                if str(hand) in self.emoji.get(glyph_id, {}):
                    continue
                try:
                    self.emoji.setdefault(glyph_id, {})[str(hand)] = await self._create_emoji(glyph_id, hand)
                    made += 1
                except discord.HTTPException as e:
                    print(f"[zappese] hero glyph upload failed: {e}")
            await self._save_glyph_emoji(glyph_id)
        await self.load(force=True)
        known = hero_name in set(HERO_ASSET_IDS.values()) or hero_name.lower() == "king"
        note = "" if known else (f"\n{hero_name} isn't in the bot's Hero list yet, so the word shows up once "
                                 "the Hero itself is built into the bot.")
        await interaction.followup.send(
            f"**{hero_name}** now speaks **{w}** ({effect.value}). Its glyph is #{glyph_id} "
            f"({made} hands uploaded now).{note}", ephemeral=True)

    @admin.command(name="test-reset", description="Clear your own test digs from today, to test again")
    async def test_reset_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        day = self.today().isoformat()
        await self._q(lambda: self.db.table("zappese_jobs").delete().eq("discord_user_id", uid)
                      .eq("card_date", day).eq("test", True).execute())
        items = await self._items(uid)
        if items.get("last_swap_date") == day:
            items["last_swap_date"] = None
            items["swap"] = None
            items.pop("updated_at", None)
            await self._save_items(items)
        await interaction.followup.send("Your test digs from today are cleared.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ZappeseCog(bot, bot.supabase))
