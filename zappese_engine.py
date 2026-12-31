"""
zappese_engine.py
-----------------
The rules of Zappese, with no Discord and no database in it, so it can be
tested on its own.

Nothing here says what any word means. The words, their meanings, their
glyphs and every salt live only in Supabase (zappese_words, zappese_glyphs,
zappese_config), because this repo is public. The code only ever handles
meaning *keys* and dial values that it reads from those rows.

Pieces:
  * Lexicon      — the words table loaded into memory, plus drift.
  * deal_cards   — which Zappies a holder gets today (hash of ID + date).
  * build_card   — which words and glyphs a Zappy offers today.
  * resolve_job  — what came back, including Hero effects.
  * build_report — the spelled Zappese report.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    CENTRAL = ZoneInfo("America/Chicago")
except Exception:                     # pragma: no cover
    CENTRAL = timezone(timedelta(hours=-6))

DIALECTS = ["Yellow", "Red", "Green", "Blue", "Purple", "Orange", "Chroma"]
HANDS = 4


# ─────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────

def h(*parts) -> int:
    """Stable hash of the parts (Python's hash() changes between restarts)."""
    raw = "|".join(str(p) for p in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big")


def rng_for(*parts) -> random.Random:
    return random.Random(h(*parts))


DEFAULT_PAYDAY_HOUR = 9      # Central: when Zappies come back, get paid and new cards open


def today_central(now: datetime | None = None, hour: int = DEFAULT_PAYDAY_HOUR) -> date:
    """The Zappese day. It runs from one payday to the next (9 AM Central by
    default), so a Zappy sent at 11 PM and one sent at 8 AM the next morning
    are on the same day's cards and come back together."""
    local = (now or datetime.now(timezone.utc)).astimezone(CENTRAL)
    return (local - timedelta(hours=int(hour))).date()


def payday_after(day: date, hour: int = DEFAULT_PAYDAY_HOUR, days: int = 1) -> datetime:
    """UTC time of the payday that ends this Zappese day (or a later one)."""
    local = datetime.combine(day + timedelta(days=days), datetime.min.time(), tzinfo=CENTRAL) \
        + timedelta(hours=int(hour))
    return local.astimezone(timezone.utc)


def cards_per_day(holdings: int) -> int:
    if holdings <= 0:
        return 0
    if holdings <= 5:
        return 1
    if holdings <= 15:
        return 2
    if holdings <= 50:
        return 3
    return 4


# ─────────────────────────────────────────────
# Spelling. Real words and filler come from the same syllables, so nothing
# about a word's shape says whether it means anything.
# ─────────────────────────────────────────────
ONSETS = ["b", "bl", "br", "d", "dr", "f", "fl", "g", "gl", "gr", "k", "kr", "kl", "l", "m", "n",
          "p", "pl", "pr", "r", "s", "sk", "sn", "sp", "t", "th", "tr", "v", "vr", "w", "y", "z",
          "zz", "ch", "sh", "j", "h", "x"]
VOWELS = ["a", "a", "e", "i", "o", "o", "u", "u", "oo", "ee", "aa", "ü", "ö", "y"]
CODAS = ["", "", "", "p", "k", "t", "rp", "zz", "b", "m", "n", "sh", "x", "lt", "ck", "rm",
         "nk", "ff", "pp", "l", "r", "g"]


def spell_word(rng: random.Random, syllables: int | None = None) -> str:
    n = syllables or rng.choice([1, 1, 2, 2, 2, 3])
    parts = []
    for i in range(n):
        onset = rng.choice(ONSETS) if (i == 0 or rng.random() < .7) else ""
        coda = rng.choice(CODAS) if (i == n - 1 or rng.random() < .3) else ""
        parts.append(onset + rng.choice(VOWELS) + coda)
    word = "".join(parts)
    if n == 1 and rng.random() < .12:
        word = f"{word}-{word}"           # ün-ün
    return word


def filler(rng: random.Random, taken: set[str]) -> str:
    for _ in range(40):
        w = spell_word(rng)
        if w not in taken and len(w) <= 10:
            return w
    return "zzm"


def cap(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


# ─────────────────────────────────────────────
# Hero effects. Each Hero word names one of these with its own numbers, so a
# new Hero gets a word by adding a row (or /zappese-admin hero-word), with no
# code change. Units are "normal payouts" (one unit = base_amount ALGO).
# ─────────────────────────────────────────────
EFFECTS: dict[str, dict] = {
    "none":          {"desc": "Plays like an ordinary job word", "params": {}},
    "miss_floor":    {"desc": "A miss still pays a small amount instead of nothing", "params": {"floor": 0.4}},
    "lock_middle":   {"desc": "Locks the payout to the middle: no jackpot, no zero", "params": {"units": 0.5}},
    "reroll_miss":   {"desc": "A miss rolls again", "params": {"times": 1}},
    "jackpot_mult":  {"desc": "Jackpots pay more than usual", "params": {"mult": 3.0}},
    "pack_bonus":    {"desc": "Pays more for each other Zappy the holder sends out the same day",
                      "params": {"per_job": 0.25, "cap": 1.0}},
    "sure_thing":    {"desc": "A job that can't miss", "params": {"units": 0.6}},
    "big_or_normal": {"desc": "Half the time a big hit, otherwise a normal shift",
                      "params": {"chance": 0.5, "big": 1.8}},
    "steady_others": {"desc": "Lowers the risk on the holder's other cards that day", "params": {"boost": 0.15}},
    "drip":          {"desc": "Pays a small drip for every hour it's away, so sending it early pays more",
                      "params": {"per_hour": 0.02}},
    "frenzy":        {"desc": "Pays more the more other holders missed today", "params": {"per_miss": 0.02, "cap": 1.5}},
    "foreign_word":  {"desc": "Its report carries a word from a dialect the holder doesn't own", "params": {}},
    "half_time":     {"desc": "Its report comes back early, a few hours after it's sent", "params": {"hours": 4}},
    "flat":          {"desc": "A flat bonus with no luck involved", "params": {"units": 0.55}},
    "miss_streak":   {"desc": "Pays more for each miss in a row the holder has had",
                      "params": {"per_miss": 0.25, "cap": 1.5}},
    "installments":  {"desc": "Pays in parts over the next two days, more each time",
                      "params": {"parts": [0.3, 0.45, 0.6]}},
    "daily_mystery": {"desc": "Its meaning changes every day", "params": {}},
}
MYSTERY_POOL = [k for k in EFFECTS if k not in ("none", "daily_mystery", "installments")]

RISK_ODDS = {          # (chance of a jackpot) by risk; hit chance is stored per meaning
    "low": 0.01, "mid": 0.03, "high": 0.06, "gamble": 0.10,
}


# ─────────────────────────────────────────────
# Lexicon
# ─────────────────────────────────────────────

@dataclass
class Word:
    word: str
    kind: str                 # job | day | hero | outcome | number
    dialect: str              # a background colour, "shared", "any" or "hero"
    pool: str                 # background:Yellow | shared | mouth:<g> | rare | hero | report
    meaning_key: str
    meaning_text: str = ""
    time_hours: float = 4
    pay_mult: float = 1.0
    risk: str = "mid"
    p_hit: float = 0.35
    day_rules: dict = field(default_factory=dict)
    hero: str | None = None
    hero_asset_id: int | None = None
    effect: dict = field(default_factory=dict)
    glyph_id: int | None = None
    active: bool = True


def _word_from_row(r: dict) -> Word:
    return Word(
        word=r["word"], kind=r["kind"], dialect=r.get("dialect") or "any", pool=r.get("pool") or "report",
        meaning_key=r.get("meaning_key") or r["word"], meaning_text=r.get("meaning_text") or "",
        time_hours=float(r.get("time_hours") or 4), pay_mult=float(r.get("pay_mult") or 1),
        risk=r.get("risk") or "mid", p_hit=float(r.get("p_hit") if r.get("p_hit") is not None else .35),
        day_rules=r.get("day_rules") or {}, hero=r.get("hero"),
        hero_asset_id=int(r["hero_asset_id"]) if r.get("hero_asset_id") else None,
        effect=r.get("effect") or {}, glyph_id=r.get("glyph_id"),
        active=r.get("active", True) is not False,
    )


class Lexicon:
    def __init__(self, rows: list[dict], secrets: dict, settings: dict | None = None):
        self.words: dict[str, Word] = {}
        for r in rows:
            w = _word_from_row(r)
            if w.active:
                self.words[w.word] = w
        self.secrets = secrets or {}
        self.settings = settings or {}
        self.pools: dict[str, list[str]] = {}
        for w in self.words.values():
            if w.kind in ("job", "day"):
                self.pools.setdefault(w.pool, []).append(w.word)
        for v in self.pools.values():
            v.sort()
        self.outcomes: dict[str, list[str]] = {}
        self.numbers: dict[int, str] = {}
        self.heroes: dict[str, Word] = {}            # hero name (lower) -> word
        self.hero_assets: dict[int, Word] = {}
        for w in self.words.values():
            if w.kind == "outcome":
                self.outcomes.setdefault(w.meaning_key, []).append(w.word)
            elif w.kind == "number":
                try:
                    self.numbers[int(w.meaning_key.split(":")[1])] = w.word
                except (IndexError, ValueError):
                    pass
            elif w.kind == "hero":
                if w.hero:
                    self.heroes[w.hero.lower()] = w
                if w.hero_asset_id:
                    self.hero_assets[w.hero_asset_id] = w
        for v in self.outcomes.values():
            v.sort()
        # The meaning each key started with (dials + text), from its first row.
        self.meanings: dict[str, Word] = {}
        for w in sorted(self.words.values(), key=lambda x: x.word):
            self.meanings.setdefault(w.meaning_key, w)
        self._drift_cache: dict[str, dict[str, str]] = {}

    # ── drift ────────────────────────────────────────────────────────────
    def _month_index(self, d: date) -> int:
        start = self.secrets.get("drift_start") or "2027-01"
        y, m = (int(x) for x in start.split("-"))
        return (d.year - y) * 12 + (d.month - m)

    def drift_map(self, d: date) -> dict[str, str]:
        """word -> the meaning key it has this month. Day words swap a few
        pairs every month; job words swap one pair every third month. The
        swaps pile up, so the language keeps moving away from its start."""
        months = self._month_index(d)
        key = str(months)
        if key in self._drift_cache:
            return self._drift_cache[key]
        current = {w.word: w.meaning_key for w in self.words.values()}
        day_words = sorted(w.word for w in self.words.values() if w.kind == "day")
        job_words = sorted(w.word for w in self.words.values() if w.kind == "job")
        salt = self.secrets.get("drift_salt", "")
        for m in range(1, max(0, months) + 1):
            rng = rng_for("drift", salt, m)
            if len(day_words) >= 2:
                for _ in range(rng.choice([2, 3])):
                    a, b = rng.sample(day_words, 2)
                    current[a], current[b] = current[b], current[a]
            if m % 3 == 0 and len(job_words) >= 2:
                a, b = rng.sample(job_words, 2)
                current[a], current[b] = current[b], current[a]
        self._drift_cache = {key: current}
        return current

    def meaning_of(self, word: str, d: date) -> Word | None:
        w = self.words.get(word)
        if not w:
            return None
        if w.kind not in ("job", "day"):
            return w
        key = self.drift_map(d).get(word, w.meaning_key)
        return self.meanings.get(key, w)

    def synonyms(self, word: str, d: date) -> list[str]:
        """Other job or day words that mean the same as this one right now."""
        dm = self.drift_map(d)
        key = dm.get(word)
        if key is None:
            return []
        return sorted(x for x, k in dm.items() if k == key and x != word)

    def glyph(self, word: str) -> int | None:
        w = self.words.get(word)
        return w.glyph_id if w else None

    def hero_word_for(self, holding: dict) -> Word | None:
        aid = holding.get("asset_id")
        if aid and int(aid) in self.hero_assets:
            return self.hero_assets[int(aid)]
        name = (holding.get("hero") or "").lower()
        return self.heroes.get(name) if name else None


# ─────────────────────────────────────────────
# Dealing
# ─────────────────────────────────────────────

def deal_cards(lex: Lexicon, user_id: str, day: date, holdings: list[dict],
               swap: dict | None = None) -> list[dict]:
    """Today's cards: [{"slot": 0.., "holding": {...}}]. Random but the same
    every time it's asked for the same holder and day. A swap made today
    replaces one slot with the Zappy the holder picked."""
    n = cards_per_day(len(holdings))
    if not n:
        return []
    ordered = sorted(holdings, key=lambda x: int(x["asset_id"]))
    rng = rng_for("deal", lex.secrets.get("deal_salt", ""), user_id, day.isoformat())
    picked = rng.sample(ordered, n)
    cards = [{"slot": i, "holding": hd} for i, hd in enumerate(picked)]
    if swap and swap.get("date") == day.isoformat():
        slot = int(swap.get("slot", -1))
        aid = int(swap.get("asset_id", 0))
        chosen = next((x for x in ordered if int(x["asset_id"]) == aid), None)
        if chosen and 0 <= slot < n and all(int(c["holding"]["asset_id"]) != aid for c in cards):
            cards[slot] = {"slot": slot, "holding": chosen, "swapped": True}
    return cards


def dialect_of(lex: Lexicon, holding: dict) -> str:
    bg = holding.get("background")
    if bg in DIALECTS:
        return bg
    hero_d = (lex.secrets.get("hero_dialects") or {}).get(holding.get("hero") or "")
    if hero_d in DIALECTS:
        return hero_d
    return DIALECTS[h("dialect", lex.secrets.get("card_salt", ""), holding.get("asset_id")) % len(DIALECTS)]


def hand_of(lex: Lexicon, holding: dict) -> int:
    skin = holding.get("skin")
    hands = lex.secrets.get("skin_hands") or {}
    if skin in hands:
        return int(hands[skin]) % HANDS
    if skin:
        return h("hand", lex.secrets.get("card_salt", ""), skin) % HANDS
    return 0


def mouth_pool(lex: Lexicon, holding: dict) -> str | None:
    groups = lex.secrets.get("mouth_groups") or {}
    mouth = holding.get("mouth")
    g = groups.get(mouth) if mouth else None
    pools = sorted(p for p in lex.pools if p.startswith("mouth:"))
    if g and f"mouth:{g}" in lex.pools:
        return f"mouth:{g}"
    if not pools:
        return None
    return pools[h("mouth", lex.secrets.get("card_salt", ""), mouth or holding.get("asset_id")) % len(pools)]


def _pick(rng: random.Random, options: list[str], avoid: set[str]) -> str | None:
    opts = [o for o in options if o not in avoid]
    return rng.choice(opts) if opts else None


def build_card(lex: Lexicon, holding: dict, day: date) -> dict:
    """The words, glyphs and filler line a Zappy offers today. Same all day.

    Returns {"buttons": [{"word": str | None, "glyph": int | None, "hand": int,
             "decoy": bool}], "line": str, "dialect": str, "hand": int}
    """
    st = lex.settings
    salt = lex.secrets.get("card_salt", "")
    rng = rng_for("card", salt, holding.get("asset_id"), day.isoformat())
    dialect = dialect_of(lex, holding)
    hand = hand_of(lex, holding)
    used: set[str] = set()
    words: list[str] = []

    left = _pick(rng, lex.pools.get(f"background:{dialect}", []), used)
    if left:
        words.append(left)
        used.add(left)

    weekday = day.weekday()
    shared = lex.pools.get("shared", [])
    todays = [w for w in shared if lex.words[w].kind == "day" and lex.words[w].day_rules.get("home") == weekday]
    other_days = [w for w in shared if lex.words[w].kind == "day" and w not in todays]
    shared_jobs = [w for w in shared if lex.words[w].kind == "job"]
    roll = rng.random()
    pool = todays if roll < .5 else (other_days if roll < .75 else shared_jobs)
    mid = _pick(rng, pool or shared, used)
    if mid:
        words.append(mid)
        used.add(mid)

    mp = mouth_pool(lex, holding)
    right = _pick(rng, lex.pools.get(mp, []) if mp else [], used)
    if right:
        words.append(right)
        used.add(right)

    has_eyewear = holding.get("eyewear") not in (None, "", "None")
    if has_eyewear and rng.random() < float(st.get("rare_chance", .15)):
        rare = _pick(rng, lex.pools.get("rare", []), used)
        if rare:
            words.append(rare)
            used.add(rare)

    hero = lex.hero_word_for(holding)
    if hero:
        words.append(hero.word)
        used.add(hero.word)

    buttons = [{"word": w, "glyph": lex.glyph(w), "hand": hand, "decoy": False} for w in words]
    if len(words) >= 2 and rng.random() < float(st.get("decoy_chance", .10)):
        buttons.append({"word": None, "glyph": 0, "hand": hand, "decoy": True})
    rng.shuffle(buttons)

    taken = set(lex.words)
    line = " ".join(filler(rng, taken) for _ in range(rng.choice([2, 3, 3, 4])))
    return {"buttons": buttons, "line": cap(line) + "?", "dialect": dialect, "hand": hand}


def decoy_target(card: dict, rng: random.Random) -> str | None:
    """A decoy does what one of the other buttons does, picked fresh each press."""
    real = [b["word"] for b in card["buttons"] if not b["decoy"] and b["word"]]
    return rng.choice(real) if real else None


# ─────────────────────────────────────────────
# Pressing: snapshot what the word means right now
# ─────────────────────────────────────────────

def effective_effect(lex: Lexicon, w: Word, day: date) -> dict:
    eff = dict(w.effect or {})
    if eff.get("type") == "daily_mystery":
        kind = MYSTERY_POOL[h("mystery", lex.secrets.get("drift_salt", ""), day.isoformat()) % len(MYSTERY_POOL)]
        eff = {"type": kind, **EFFECTS[kind]["params"]}
    return eff


def press_snapshot(lex: Lexicon, word: str, day: date) -> dict:
    """Everything resolve_job needs, frozen at the press so a mid-job drift
    or a settings change can't change an answer already in flight."""
    m = lex.meaning_of(word, day)
    w = lex.words[word]
    weekday = day.weekday()
    pay = float(m.pay_mult)
    rules = m.day_rules or {}
    pay *= float((rules.get("pay") or {}).get(str(weekday), rules.get("pay_else", 1.0)))
    eff = effective_effect(lex, w, day) if w.kind == "hero" else {}
    # Every Zappy comes back at the next payday. Only an early-return word
    # brings its report back sooner (the Zappy still works once a day).
    early = float(eff.get("hours", 4)) if eff.get("type") == "half_time" else None
    return {
        "meaning_key": m.meaning_key, "kind": w.kind, "early_hours": early, "pay": round(pay, 4),
        "risk": m.risk, "p_hit": float(m.p_hit), "p_jack": RISK_ODDS.get(m.risk, .03),
        "effect": eff, "weekday": weekday,
    }


# ─────────────────────────────────────────────
# Resolving
# ─────────────────────────────────────────────

def resolve_job(snap: dict, settings: dict, ctx: dict, rng: random.Random) -> dict:
    """What came back. Amounts are in ALGO.

    ctx: {"active_jobs": n, "misses_today": n, "miss_streak": n, "steady_boost": x, "hours_away": h}
    Returns {"band": "miss"|"paid"|"jackpot"|"small", "units": float, "algo": float,
             "parts": [float] | None, "outcome": outcome key, "early": bool}
    """
    odds = float(settings.get("odds_scale", 1.0))
    jackpot_mult = float(settings.get("jackpot_mult", 2.0))
    eff = snap.get("effect") or {}
    et = eff.get("type")
    p_hit = min(.97, snap["p_hit"] * odds + float(ctx.get("steady_boost", 0)))
    p_jack = min(.5, snap["p_jack"] * odds)
    pay = float(snap["pay"])

    def roll():
        r = rng.random()
        if r < p_jack:
            return "jackpot"
        if r < p_jack + p_hit:
            return "paid"
        return "miss"

    band = roll()
    if et == "reroll_miss":
        for _ in range(int(eff.get("times", 1))):
            if band == "miss":
                band = roll()
    if et in ("lock_middle", "sure_thing", "flat"):
        band = "paid"
        pay = float(eff.get("units", .5))
    big = et == "big_or_normal" and rng.random() < float(eff.get("chance", .5))
    if big and band != "miss":
        band = "jackpot"

    units = 0.0
    if band == "paid":
        units = pay
    elif band == "jackpot":
        mult = float(eff.get("big", 1.8)) if big else (
            float(eff.get("mult", 3.0)) if et == "jackpot_mult" else jackpot_mult)
        units = pay * mult
    if band == "miss" and et == "miss_floor":
        band, units = "small", pay * float(eff.get("floor", .4))

    bonus = 0.0
    if et == "pack_bonus":
        bonus = min(float(eff.get("cap", 1)), float(eff.get("per_job", .25)) * int(ctx.get("active_jobs", 0)))
    elif et == "frenzy":
        bonus = min(float(eff.get("cap", 1.5)), float(eff.get("per_miss", .02)) * int(ctx.get("misses_today", 0)))
    elif et == "miss_streak":
        bonus = min(float(eff.get("cap", 1.5)), float(eff.get("per_miss", .25)) * int(ctx.get("miss_streak", 0)))
    if units and bonus:
        units *= 1 + bonus
    if et == "drip":
        units += float(eff.get("per_hour", .02)) * float(ctx.get("hours_away", 12))
        if band == "miss":
            band = "small"

    base = float(settings.get("base_amount", .03)) * float(settings.get("amount_scale", 1.0))
    cap_ = float(settings.get("max_job_payout", .5))
    algo = round(min(units * base, cap_), 4) if units > 0 else 0.0

    parts = None
    if et == "installments" and algo > 0:
        shares = [float(x) for x in eff.get("parts", [.3, .45, .6])]
        total = sum(shares)
        parts = [round(algo * s / total, 4) for s in shares]
        band = "parts"

    outcome = {"miss": "out:nothing", "paid": "out:paid", "jackpot": "out:jackpot",
               "small": "out:small", "parts": "out:parts"}[band]
    if et == "half_time" and band != "miss":
        outcome = "out:early"
    return {"band": band, "units": round(units, 4), "algo": algo, "parts": parts,
            "outcome": outcome, "early": et == "half_time"}


# ─────────────────────────────────────────────
# Reports
# ─────────────────────────────────────────────

def number_tokens(lex: Lexicon, units: float) -> list[str]:
    """Number words count how big the payout was, in half shares of a normal
    payout (a 1x payout is 2, a jackpot can be 8 and more). A miss has none.
    It's the one foothold: it lines up with the readable payout line."""
    n = int(round(float(units or 0) * 2))
    out = []
    while n > 0:
        step = min(8, n)
        if lex.numbers.get(step):
            out.append(lex.numbers[step])
        n -= step
    return out


def build_report(lex: Lexicon, *, word: str, glyph_text: str | None, dialect: str, outcome: str,
                 units: float, day: date, rng: random.Random, settings: dict,
                 extra_tokens: list[str] | None = None) -> tuple[str, bool]:
    """Spelled Zappese for a returned job. Returns (text, rosetta_shown).

    Loose reports (about 1 in 4) swap the job word for a synonym or drop it.
    About 1 in 20 shows the pressed glyph beside its spoken word: the only
    direct link between the two halves of the language.
    """
    rosetta = False
    job_token: str | None = word
    if rng.random() < float(settings.get("loose_chance", .25)):
        syns = lex.synonyms(word, day)
        job_token = rng.choice(syns) if (syns and rng.random() < .6) else None
    elif glyph_text and rng.random() < float(settings.get("rosetta_chance", .05)):
        job_token = f"{word} {glyph_text}"
        rosetta = True

    outs = lex.outcomes.get(outcome) or lex.outcomes.get("out:paid") or []
    out_token = rng.choice(outs) if outs else None
    nums = number_tokens(lex, units)

    order = (lex.secrets.get("dialect_orders") or {}).get(dialect, "JON")
    slots = {"J": [job_token] if job_token else [], "O": [out_token] if out_token else [],
             "N": [" ".join(nums)] if nums else []}
    tokens: list[str] = []
    for k in order:
        tokens.extend(slots.get(k, []))
    taken = set(lex.words)
    for _ in range(rng.choice([1, 1, 2, 3])):
        tokens.insert(rng.randint(0, len(tokens)), filler(rng, taken))
    for t in extra_tokens or []:
        tokens.insert(rng.randint(0, len(tokens)), t)
    if len(tokens) > 3:
        i = rng.randint(1, len(tokens) - 2)
        tokens[i] = tokens[i] + ","
    end = "!" if outcome == "out:jackpot" else rng.choice([".", ".", ".", "?"])
    return cap(" ".join(tokens)) + end, rosetta


def foreign_word(lex: Lexicon, own_dialects: set[str], rng: random.Random) -> str | None:
    others = [d for d in DIALECTS if d not in own_dialects]
    if not others:
        return None
    pool = lex.pools.get(f"background:{rng.choice(others)}", [])
    return rng.choice(pool) if pool else None


def expected_algo_per_job(lex: Lexicon, settings: dict) -> float:
    """Average ALGO a random press pays, for the budget check."""
    snaps, total = 0, 0.0
    d = today_central()
    for w in lex.words.values():
        if w.kind not in ("job", "day"):
            continue
        snap = press_snapshot(lex, w.word, d)
        p_hit = min(.97, snap["p_hit"] * float(settings.get("odds_scale", 1)))
        p_jack = min(.5, snap["p_jack"] * float(settings.get("odds_scale", 1)))
        units = snap["pay"] * (p_hit + p_jack * float(settings.get("jackpot_mult", 2)))
        total += units
        snaps += 1
    if not snaps:
        return 0.0
    base = float(settings.get("base_amount", .03)) * float(settings.get("amount_scale", 1))
    return round(total / snaps * base, 5)
