"""
bloom_cog.py — The Bloom, a cooperative garden (PROTOTYPE).

Nothing happens until an admin runs /bloom setup in the channel it should live
in. One message holds the garden; its picture is redrawn after actions.

Buttons: Plant, Water, Tend, My flower. Replies are private.
Schedule (Central): Monday 9am a new garden, 9am Tue-Sun a morning note,
Sunday 6pm the final bloom with a thread of keepsakes. Nothing pings anyone.
Admin testing: /bloom test  (fill, solo, next day, scene, note, close, pause, stats, reset)

Ownership is read from Supabase: Sparks from spark_holdings, Zappies from the
wallet cache first, so presses don't add Algorand calls for known wallets.
"""

import asyncio
import random
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

import bloom_engine as engine
import bloom_render as render
from algorand_lookup import get_last_known_wallet_result, verify_wallet_owns_zappy
from database import get_sparks_for_wallet, get_wallet

REDRAW_DELAY = 8          # seconds: bundles quick actions into one image update
GOLD = 0xFFD60A
QUIET = discord.AllowedMentions.none()


def _safe(name: str) -> str:
    return discord.utils.escape_markdown(name)


def _openings(g: dict, since: int, uid: str) -> tuple[list[str], int | None]:
    """Lines for buds that opened after log position `since`, yours first."""
    new = [x for x in g["log"][since:] if x["kind"] == "open"]
    new.sort(key=lambda x: x["u"] != uid)
    lines = []
    for x in new[:4]:
        who = "Your" if x["u"] == uid else _safe(engine.name_of(g, x["u"])) + "'s"
        lines.append(f"\U0001F381 **{who} bud opened into a {engine.FORMS[x['type']]}!**")
    return lines, new[0]["no"] if new else None


def _label(f: dict) -> str:
    return f"#{f['no']} {f['name']} · {engine.bloom_name(f)}"


class GardenView(discord.ui.View):
    """Persistent buttons under the garden. Registered once at startup."""

    def __init__(self, cog: "BloomCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Plant", emoji="\U0001F331", style=discord.ButtonStyle.success, custom_id="bloom:plant")
    async def plant(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_plant(interaction)

    @discord.ui.button(label="Water", emoji="\U0001F4A7", style=discord.ButtonStyle.primary, custom_id="bloom:water")
    async def water(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_water_menu(interaction)

    @discord.ui.button(label="Tend", emoji="✨", style=discord.ButtonStyle.secondary, custom_id="bloom:tend")
    async def tend(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_tend_menu(interaction)

    @discord.ui.button(label="My flower", emoji="\U0001F338", style=discord.ButtonStyle.secondary, custom_id="bloom:mine")
    async def mine(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_mine(interaction)


class FlowerSelect(discord.ui.Select):
    """Pick a flower. The first option is the bot's suggestion."""

    def __init__(self, flowers: list[dict], placeholder: str, action):
        options = [discord.SelectOption(label=_label(f)[:100], value=str(f["no"]),
                                        description="Suggested: needs it most" if i == 0 else None)
                   for i, f in enumerate(flowers[:25])]
        super().__init__(placeholder=placeholder, options=options)
        self.action = action

    async def callback(self, interaction: discord.Interaction):
        await self.action(interaction, int(self.values[0]))


class WaterView(discord.ui.View):
    def __init__(self, cog: "BloomCog", flowers: list[dict]):
        super().__init__(timeout=180)
        self.add_item(FlowerSelect(flowers, "Whose flower will you water?", cog.do_water))


class TendView(discord.ui.View):
    def __init__(self, cog: "BloomCog", flowers: list[dict], sparks: list[dict]):
        super().__init__(timeout=180)
        self.cog = cog
        self.sparks = sparks

        async def one(interaction, no):
            await cog.do_tend(interaction, no, sparks)

        self.add_item(FlowerSelect(flowers, "Or pick one flower to help", one))

    @discord.ui.button(label="Send all my Sparks where they help most", style=discord.ButtonStyle.success, row=1)
    async def send_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_tend(interaction, None, self.sparks)


class BloomCog(commands.Cog):
    def __init__(self, bot: commands.Bot, db):
        self.bot = bot
        self.db = db
        self._lock = asyncio.Lock()            # one change to a garden at a time
        self._redraws: dict[str, asyncio.Task] = {}

    async def cog_load(self):
        self.bot.add_view(GardenView(self))
        self.schedule.start()

    async def cog_unload(self):
        self.schedule.cancel()
        for task in self._redraws.values():
            task.cancel()

    # ── storage (supabase-py is sync -> run in a thread) ──────────────────────

    async def load(self, guild_id) -> dict | None:
        res = await asyncio.to_thread(lambda: self.db.table("bloom_gardens").select("*")
                                      .eq("guild_id", str(guild_id)).limit(1).execute())
        row = res.data[0] if res.data else None
        if row:
            engine.settle(row["data"])
        return row

    async def save(self, row: dict):
        row["updated_at"] = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(lambda: self.db.table("bloom_gardens")
                                .upsert(row, on_conflict="guild_id").execute())

    # ── ownership ────────────────────────────────────────────────────────────

    async def holder(self, user_id) -> tuple[str | None, str]:
        """(wallet, "") if they hold a Zappy, else (None, why)."""
        wallet = await asyncio.to_thread(get_wallet, str(user_id))
        if not wallet:
            return None, "Link your wallet first, then come plant."
        result = await asyncio.to_thread(get_last_known_wallet_result, wallet)
        if not result:
            result = await verify_wallet_owns_zappy(wallet)
        if result.get("error"):
            return None, "I couldn't check your wallet just now. Try again in a bit."
        if not (result.get("zappies") or result.get("heroes")):
            return None, "You need a Zappy to join the garden."
        return wallet, ""

    async def sparks_of(self, user_id) -> list[dict]:
        wallet = await asyncio.to_thread(get_wallet, str(user_id))
        return await asyncio.to_thread(get_sparks_for_wallet, wallet) if wallet else []

    # ── the garden message ───────────────────────────────────────────────────

    async def picture(self, data: dict) -> discord.File:
        buf = await asyncio.to_thread(render.render_garden, data)
        return discord.File(buf, filename="garden.jpg")

    async def card(self, data: dict, no: int) -> discord.File:
        buf = await asyncio.to_thread(render.render_card, data, no)
        return discord.File(buf, filename="flower.jpg")

    def schedule_redraw(self, guild_id):
        key = str(guild_id)
        task = self._redraws.get(key)
        if task and not task.done():
            return                              # the pending one will pick this up
        self._redraws[key] = asyncio.create_task(self._redraw_later(key))

    async def _redraw_later(self, guild_id: str):
        await asyncio.sleep(REDRAW_DELAY)
        self._redraws.pop(guild_id, None)       # actions from here on queue another
        try:
            await self.redraw(guild_id)
        except Exception as e:
            print(f"[bloom] redraw error: {e}")

    async def redraw(self, guild_id):
        row = await self.load(guild_id)
        if not row or not row.get("message_id"):
            return
        channel = self.bot.get_channel(int(row["channel_id"])) or await self.bot.fetch_channel(int(row["channel_id"]))
        message = channel.get_partial_message(int(row["message_id"]))
        await message.edit(attachments=[await self.picture(row["data"])])

    async def post_garden(self, channel, row: dict):
        message = await channel.send(file=await self.picture(row["data"]), view=GardenView(self))
        row["channel_id"], row["message_id"] = str(channel.id), str(message.id)
        await self.save(row)
        try:
            await message.pin()
        except discord.HTTPException:
            pass

    # ── the week: schedule, morning note, bloom, keepsakes ───────────────────

    # Every 5 minutes (was 60s): the schedule only acts at 9am and Sunday
    # 6pm, so a post can land up to 5 minutes after the hour. One read per
    # check: the gardens come back whole, and a guild is only re-loaded
    # (under the lock) when something is actually due.
    @tasks.loop(minutes=5)
    async def schedule(self):
        try:
            res = await asyncio.to_thread(
                lambda: self.db.table("bloom_gardens").select("guild_id, channel_id, data").execute())
        except Exception as e:                  # e.g. table not created yet
            print(f"[bloom] schedule could not read gardens: {e}")
            return
        now = engine.now_central()
        for item in res.data or []:
            try:
                if not item.get("channel_id") or not item.get("data"):
                    continue
                engine.settle(item["data"])
                if not engine.due(item["data"], now):
                    continue
                await self.tick(item["guild_id"], now)
            except Exception as e:
                print(f"[bloom] schedule error for {item['guild_id']}: {e}")

    @schedule.before_loop
    async def before_schedule(self):
        await self.bot.wait_until_ready()

    async def tick(self, guild_id, now=None):
        now = now or engine.now_central()
        row = await self.load(guild_id)
        if not row or not row.get("channel_id"):
            return
        for action in engine.due(row["data"], now):
            if action == "bloom":
                await self.bloom_week(guild_id)
            elif action == "open":
                await self.open_week(guild_id)
            elif action == "note":
                await self.post_note(guild_id, now.date().isoformat())

    async def channel_for(self, row: dict):
        cid = int(row["channel_id"])
        return self.bot.get_channel(cid) or await self.bot.fetch_channel(cid)

    async def post_note(self, guild_id, date: str | None = None):
        async with self._lock:
            row = await self.load(guild_id)
            if not row:
                return
            text = engine.morning_note(row["data"], _safe)
            if date:
                row["data"]["note_date"] = date      # saved first: never posted twice
            await self.save(row)
        channel = await self.channel_for(row)
        message = await channel.send(text[:2000], allowed_mentions=QUIET)
        async with self._lock:
            fresh = await self.load(guild_id)
            old_note = fresh["data"].get("note_id")
            fresh["data"]["note_id"] = str(message.id)
            await self.save(fresh)
        await self.remove_note(channel, old_note)   # only ever one recap in the channel
        self.schedule_redraw(guild_id)          # a new day can mean new light

    async def remove_note(self, channel, note_id):
        if not note_id:
            return
        try:
            await channel.get_partial_message(int(note_id)).delete()
        except discord.HTTPException:
            pass                                # already gone

    async def bloom_week(self, guild_id):
        async with self._lock:
            row = await self.load(guild_id)
            if not row:
                return
            row["data"]["closed"] = True
            old_note = row["data"].pop("note_id", None)
            await self.save(row)
        g = row["data"]
        channel = await self.channel_for(row)
        message = await channel.send(content=final_post(g), file=await self.picture(g),
                                     allowed_mentions=QUIET)
        await self.remove_note(channel, old_note)   # the final bloom replaces it
        async with self._lock:
            fresh = await self.load(guild_id)
            fresh["data"]["final_posted"] = True
            await self.save(fresh)
        await self.redraw(guild_id)
        await self.post_keepsakes(message, g)

    async def post_keepsakes(self, message, g: dict):
        if not g["flowers"]:
            return
        try:
            thread = await message.create_thread(name=f"Week {g['week']} keepsakes")
        except discord.HTTPException as e:
            print(f"[bloom] could not open keepsake thread: {e}")
            return                                  # My flower still hands them out
        for f in g["flowers"]:
            try:
                buf = await asyncio.to_thread(render.render_keepsake, g, f["no"])
                await thread.send(f"**{_safe(f['name'])}'s flower**",
                                  file=discord.File(buf, filename=f"keepsake-{f['no']}.jpg"),
                                  allowed_mentions=QUIET)
                await asyncio.sleep(1)
            except Exception as e:
                print(f"[bloom] keepsake #{f['no']} failed: {e}")

    async def open_week(self, guild_id):
        async with self._lock:
            row = await self.load(guild_id)
            if not row:
                return
            old = row["data"]
            channel = await self.channel_for(row)
            old_message = row.get("message_id")
            row["data"] = engine.new_garden(old["week"] + (1 if old["flowers"] else 0))
            row["data"]["history"] = old.get("history", [])
            if old["flowers"]:                      # kept so the experiment can be judged
                row["data"]["history"].append(engine.week_stats(old))
                print(f"[bloom] {engine.stats_line(row['data']['history'][-1])}")
            row["data"]["note_date"] = engine.now_central().date().isoformat()
            await self.post_garden(channel, row)
        await self.remove_note(channel, old.get("note_id"))
        if old_message:                             # retire last week's buttons
            try:
                message = channel.get_partial_message(int(old_message))
                await message.edit(view=None)
                await message.unpin()
            except discord.HTTPException:
                pass

    # ── replies ──────────────────────────────────────────────────────────────

    async def reply(self, interaction, text: str, data: dict | None = None, no: int | None = None):
        """Private reply, with a close-up when a flower changed. Call after defer()."""
        if data is not None and no is not None:
            await interaction.followup.send(text, file=await self.card(data, no), ephemeral=True)
        else:
            await interaction.followup.send(text, ephemeral=True)

    async def current(self, interaction) -> dict | None:
        row = await self.load(interaction.guild_id)
        if not row:
            await self.reply(interaction, "There's no garden yet.")
        return row

    # ── actions ──────────────────────────────────────────────────────────────

    async def handle_plant(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        wallet, why = await self.holder(uid)
        if not wallet:
            return await self.reply(interaction, why)
        async with self._lock:
            row = await self.current(interaction)
            if not row:
                return
            f, why = engine.plant(row["data"], uid, interaction.user.display_name)
            if f:
                await self.save(row)
        if not f:
            return await self.reply(interaction, why)
        self.schedule_redraw(interaction.guild_id)
        await self.reply(interaction, f"\U0001F331 **You planted #{f['no']}.** A friend needs to water it before it can grow.",
                         row["data"], f["no"])

    async def handle_water_menu(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        wallet, why = await self.holder(uid)
        if not wallet:
            return await self.reply(interaction, why)
        row = await self.current(interaction)
        if not row:
            return
        g = row["data"]
        flowers = engine.waterable(g, uid)
        if g["closed"] or not flowers:
            return await self.reply(interaction, "Nothing needs your water right now. Lovely.")
        left = engine.waters_left(g, uid)
        if left <= 0 and not g["solo"]:
            return await self.reply(interaction, "You've used today's three waters. Come back tomorrow.")
        note = "Solo test mode: no limits." if g["solo"] else f"You have {left} left today."
        await interaction.followup.send(note, view=WaterView(self, flowers), ephemeral=True)

    async def do_water(self, interaction: discord.Interaction, no: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        async with self._lock:
            row = await self.current(interaction)
            if not row:
                return
            g = row["data"]
            before = {m["key"] for m in engine.progress(g)["marks"] if m["unlocked"]}
            seen = len(g["log"])
            why = engine.water(g, uid, no)
            if not why:
                engine.set_name(g, uid, interaction.user.display_name)
                await self.save(row)
        if why:
            return await self.reply(interaction, why)
        self.schedule_redraw(interaction.guild_id)
        f = engine.flower(g, no)
        opened, _ = _openings(g, seen, uid)
        grew = {1: "It sprouted!", 2: "It grew a bud!"}.get(f["water"], "It grew a little.")
        new = [m["label"] for m in engine.progress(g)["marks"] if m["unlocked"] and m["key"] not in before]
        tail = f"\U0001F389 You just unlocked **{', '.join(new)}** for everyone!" if new else engine.goal_line(g) + "."
        if f["tends"]:
            react = ", ".join(
                f"{'your' if u == uid else _safe(engine.name_of(g, u)) + chr(39) + 's'} {t.title()}"
                for t, u in f["tends"].items())
            tail = f"✨ Sparks reacted and grew: {react}.\n{tail}"
        head = "".join(line + "\n" for line in opened)
        await self.reply(interaction, f"{head}\U0001F4A7 **You watered {_safe(f['name'])}'s #{no}. {grew}**\n{tail}", g, no)

    async def handle_tend_menu(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        sparks = await self.sparks_of(uid)
        if not sparks:
            return await self.reply(interaction, "Tending needs a Spark. You can still plant and water.")
        row = await self.current(interaction)
        if not row:
            return
        g = row["data"]
        if g["closed"]:
            return await self.reply(interaction, "This garden has bloomed.")
        if not engine.available_sparks(g, sparks):
            return await self.reply(interaction, "Your Sparks have all helped this week. Thank you.")
        flowers = [f for f in g["flowers"] if engine.spark_for(g, uid, f, sparks)]
        if not flowers:
            return await self.reply(interaction, "No flower can use your Sparks right now. Watered flowers open up first.")
        flowers.sort(key=engine.closeness)
        ready = len(engine.available_sparks(g, sparks))
        await interaction.followup.send(f"You have {ready} Spark{'s' if ready != 1 else ''} ready.",
                                        view=TendView(self, flowers, sparks), ephemeral=True)

    async def do_tend(self, interaction: discord.Interaction, no: int | None, sparks: list[dict]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        uid = str(interaction.user.id)
        async with self._lock:
            row = await self.current(interaction)
            if not row:
                return
            g = row["data"]
            seen = len(g["log"])
            if no is None:
                done = engine.tend_all(g, uid, sparks)
            else:
                sent = engine.tend(g, uid, no, sparks)
                done = [(no, *sent)] if sent else []
            if done:
                engine.set_name(g, uid, interaction.user.display_name)
                await self.save(row)
        if not done:
            return await self.reply(interaction, "No Spark of yours fits there right now.")
        self.schedule_redraw(interaction.guild_id)
        lines = []
        for n, kind, boost in done[:10]:
            f = engine.flower(g, n)
            who = _safe(f["name"])
            if boost:
                lines.append(f"Your {kind.title()} **boosted** {who}'s #{n}. "
                             f"{kind.title()} is now ×{engine.level(f, kind)}.")
                continue
            left = 6 - len(f["tends"])
            nxt = "It's a **Giant**!" if not left else f"{left} more type{'s' if left > 1 else ''} for a Giant."
            lines.append(f"Your {kind.title()} helped {who}'s #{n}. {nxt}")
        if len(done) > 10:
            lines.append(f"...and {len(done) - 10} more.")
        if no is None:
            boosts = sum(1 for d in done if d[2])
            waiting = len(engine.available_sparks(g, sparks))
            tail = f" {waiting} still ready as more flowers get watered." if waiting else ""
            lines.append(f"**{len(done)} sent:** {len(done) - boosts} new types, {boosts} boosts.{tail}")
        opened, shown = _openings(g, seen, uid)
        await self.reply(interaction, "\n".join(opened + ["✨ " + lines[0]] + lines[1:]), g,
                         shown or done[0][0])

    async def handle_mine(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await self.current(interaction)
        if not row:
            return
        f = engine.my_flower(row["data"], str(interaction.user.id))
        if not f:
            return await self.reply(interaction, "You haven't planted this week. Press Plant.")
        if row["data"]["closed"]:
            buf = await asyncio.to_thread(render.render_keepsake, row["data"], f["no"])
            return await interaction.followup.send("Your keepsake from this week.", ephemeral=True,
                                                   file=discord.File(buf, filename="keepsake.jpg"))
        await self.reply(interaction, f"Your flower is **#{f['no']}**.", row["data"], f["no"])

    # ── admin commands ───────────────────────────────────────────────────────

    bloom = app_commands.Group(name="bloom", description="The Bloom garden (admin)",
                               default_permissions=discord.Permissions(manage_guild=True), guild_only=True)

    @bloom.command(name="setup", description="Post the garden in this channel")
    async def setup_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock:
            row = await self.load(interaction.guild_id) or {
                "guild_id": str(interaction.guild_id), "data": engine.new_garden()}
            today = engine.now_central().date().isoformat()
            row["data"].setdefault("note_date", None)
            row["data"]["note_date"] = row["data"]["note_date"] or today   # first note tomorrow
            await self.post_garden(interaction.channel, row)
        await self.reply(interaction, "The garden is up. Try `/bloom test` with Fill to see it with flowers.")

    @bloom.command(name="test", description="Prototype testing tools")
    @app_commands.choices(action=[
        app_commands.Choice(name="Fill with pretend flowers", value="fill"),
        app_commands.Choice(name="Solo mode on/off (no limits, help your own)", value="solo"),
        app_commands.Choice(name="Skip to next day", value="day"),
        app_commands.Choice(name="Switch to the other scene", value="scene"),
        app_commands.Choice(name="Post the morning note now", value="note"),
        app_commands.Choice(name="Close the week (final bloom and keepsakes)", value="close"),
        app_commands.Choice(name="Pause or resume the automatic schedule", value="pause"),
        app_commands.Choice(name="Show who came back (weekly numbers)", value="stats"),
        app_commands.Choice(name="Reset to an empty garden", value="reset"),
    ])
    async def test_cmd(self, interaction: discord.Interaction, action: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock:
            row = await self.current(interaction)
            if not row:
                return
            g, msg = row["data"], "Done."
            if action.value == "fill":
                msg = f"Added {fill(g)} pretend flowers."
            elif action.value == "solo":
                g["solo"] = not g["solo"]
                msg = "Solo mode is ON for everyone." if g["solo"] else "Solo mode is off."
            elif action.value == "day":
                g["day_offset"] += 1
                msg = f"Now on day {engine.day_index(g) + 1} of 7."
            elif action.value == "scene":
                names = engine.ROTATION
                now = g.get("theme", "winter")
                g["theme"] = names[(names.index(now) + 1) % len(names)] if now in names else names[0]
                msg = f"Now showing the {render.theme_of(g)['name'].lower()}."
            elif action.value == "pause":
                g["paused"] = not g.get("paused")
                msg = "The schedule is paused." if g["paused"] else "The schedule is running."
            elif action.value == "stats":
                weeks = g.get("history", [])[-8:] + [engine.week_stats(g)]
                msg = "\n".join(engine.stats_line(w) for w in weeks) + " (this week so far)"
            elif action.value == "reset":
                paused, history = g.get("paused", False), g.get("history", [])
                note_id = g.get("note_id")
                row["data"] = g = engine.new_garden(g["week"] + (1 if g["closed"] else 0))
                g["paused"], g["history"] = paused, history
                if note_id:
                    g["note_id"] = note_id           # so the next recap still replaces it
                g["note_date"] = engine.now_central().date().isoformat()
            if action.value not in ("note", "close", "stats"):
                await self.save(row)
        if action.value == "note":
            await self.post_note(interaction.guild_id)
            msg = "Posted. It covers yesterday, so skip a day first to see activity."
        elif action.value == "close":
            await self.bloom_week(interaction.guild_id)
            msg = "The week is closed. The bloom and keepsake thread are posted."
        elif action.value != "stats":
            await self.redraw(interaction.guild_id)
        await self.reply(interaction, msg)


def fill(g: dict, count: int = 12) -> int:
    """Pretend flowers with a spread of water and Sparks, for testing."""
    pretend = ["Pixel", "Moxie", "Juniper", "Rook", "Sunny", "Tato", "Echo", "Biscuit", "Nova", "Fig",
               "Wren", "Ozzy", "Clover", "Mango", "Pip", "Sable", "Dot", "Kiwi", "Bo", "Lumen"]
    ids = {name: f"test-{name}" for name in pretend}
    for name, uid in ids.items():
        engine.set_name(g, uid, name)
    added, today = 0, engine.day_index(g)
    for name in pretend:
        if added >= count:
            break
        if engine.my_flower(g, ids[name]):
            continue
        f, _ = engine.plant(g, ids[name], name)
        if not f:
            break
        added += 1
        others = [u for u in ids.values() if u != ids[name]]
        days = random.sample(range(today + 1), k=random.randint(0, today + 1))
        f["day"] = 0
        f["water"] = max(len(days), random.choice([0, 1, 2, 3, 4]))
        f["waterers"] = {str(d): random.choice(others) for d in days}
        for d, uid in f["waterers"].items():
            g["log"].append({"day": int(d), "u": uid, "no": f["no"], "kind": "water", "type": None})
        if f["water"]:
            kinds = random.sample(engine.SPARK_TYPES, random.choice([0, 0, 1, 2, 3, 4]))
            for kind, uid in zip(kinds, random.sample(others, len(kinds))):
                f["tends"][kind] = uid
                g["log"].append({"day": today, "u": uid, "no": f["no"], "kind": "spark", "type": kind})
                if random.random() < .25:
                    f["boosts"][kind] = [random.choice(others)]
        engine.check_form(g, f)
    return added


def final_post(g: dict) -> str:
    flowers = [f for f in g["flowers"] if f["water"]]
    names = ", ".join(f"#{f['no']} {_safe(f['name'])}" for f in flowers)
    people = {f["owner"] for f in g["flowers"]}
    for f in g["flowers"]:
        people.update(user for user, _, _ in engine.helpers(f))
    thanks = ", ".join(sorted(_safe(engine.name_of(g, u)) for u in people))
    text = (f"\U0001F338 **Week {g['week']} bloomed.** {len(flowers)} flowers grown together.\n{names}")
    if thanks:
        text += f"\nGrown by {thanks}. Keepsakes are in the thread."
    return text[:1900]


async def setup(bot: commands.Bot):
    await bot.add_cog(BloomCog(bot, bot.supabase))
