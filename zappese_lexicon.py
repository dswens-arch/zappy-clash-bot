"""
zappese_lexicon.py
------------------
Makes a whole Zappese language from a secret seed: the words, what each one
means, which glyph says it, and the salts the bot uses to deal cards. The
output is a SQL file to run once in Supabase.

    python zappese_lexicon.py --heroes heroes_private.json --out zappese_seed_private.sql \
        --sheet glyph_sheet.png

The seed is random unless you pass --seed. NEVER commit the output: it is
the dictionary. Files matching *_private.* are in .gitignore.

heroes_private.json is a list of Hero words, one per Hero:
    [{"hero": "Bear", "word": "...", "effect": {"type": "miss_floor", "floor": 0.4},
      "meaning_text": "..."}]
A Hero that's finished later gets its word with /zappese-admin hero-word
instead, with no code change and no re-seed.
"""

from __future__ import annotations

import argparse
import json
import random
import secrets as pysecrets

import zappese_engine as E
import zappese_glyphs as G

BACKGROUND_SLOTS = 12          # job words per dialect
SHARED_JOB_SLOTS = 6
MOUTH_GROUPS = 9
MOUTH_SLOTS = 12
RARE_SLOTS = 6
JOB_MEANINGS = 30
FALSE_FRIENDS = 8              # florp / flörp pairs across dialects
SHARED_GLYPHS = 10             # one glyph, two words in different dialects
LOOKALIKE_GLYPHS = 10          # glyph pairs that differ by one stroke or dot

MOUTHS = ["Standard", "Burp", "Bored", "Sulk", "Smirk", "Nerd", "Smile", "Kiss", "Yummy", "Sleepy",
          "Surprised", "Lip Bite", "Whistle", "Tense", "Tongue Out", "Big Smile", "Mustache", "Rawr",
          "Long Mustache", "Bubble Gum", "Party Horn", "Pizza", "Happy Pill", "Piece of Straw",
          "Cigar", "Pacifier", "Colorfall"]
SKINS = ["Ivory", "Sienna", "Pastel", "Celeste", "Crimson", "Kisses", "Tattooed", "Patterned",
         "Vitiligo", "Infected", "Chef", "Zebra", "Cloudy", "X-ray", "Chroma", "Gold"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

OUTCOMES = {"out:paid": 5, "out:nothing": 5, "out:jackpot": 3, "out:early": 2, "out:small": 3, "out:parts": 2}

DEFAULT_SETTINGS = {
    "enabled": False,
    "base_amount": 0.03,        # ALGO for one normal payout (1x)
    "amount_scale": 1.0,
    "odds_scale": 1.0,
    "jackpot_mult": 2.0,
    "max_job_payout": 0.5,
    "daily_cap_algo": 3.0,      # safety net: no more ALGO than this per day
    "nft_chance": 0.002,
    "translator_chance": 0.01,
    "decoy_chance": 0.10,
    "rosetta_chance": 0.05,
    "loose_chance": 0.25,
    "rare_chance": 0.15,
    "hero_echo_chance": 0.15,
    "day_start_hour": 9,        # Central: new cards open for everyone
    "test_minutes_per_hour": 1,  # admin test jobs come back this fast
}


def _risk_text(risk: str) -> str:
    return {"low": "usually pays", "mid": "pays about half the time",
            "high": "pays now and then", "gamble": "nothing or a big win"}[risk]


def _hours_name(hours: float) -> str:
    if hours <= 1:
        return "A quick look"
    if hours <= 3:
        return "A shallow dig"
    if hours <= 5:
        return "A careful dig"
    return "A deep dig"


def _p_hit(pay: float, risk: str, edge: float, jackpot_mult: float = 2.0) -> float:
    """Hit chance that gives this meaning its target value (about 0.35 normal
    payouts a press, nudged by its edge), after its jackpot share."""
    target = 0.35 * edge
    p_jack = E.RISK_ODDS[risk]
    p = (target - p_jack * pay * jackpot_mult) / pay
    lo, hi = {"low": (.55, .9), "mid": (.3, .6), "high": (.15, .35), "gamble": (.05, .15)}[risk]
    return round(max(lo, min(hi, p)), 4)


def _meanings(rng: random.Random) -> list[dict]:
    risks = ["low"] * 9 + ["mid"] * 9 + ["high"] * 7 + ["gamble"] * 5
    rng.shuffle(risks)
    out = []
    for i, risk in enumerate(risks):
        hours = rng.choice([1, 2, 3, 4, 4, 5, 6, 8, 10, 12])
        pay = {"low": [0.5, 0.75, 1.0], "mid": [0.75, 1.0, 1.25, 1.5],
               "high": [1.25, 1.5, 2.0], "gamble": [2.5, 3.0]}[risk]
        pay = rng.choice(pay)
        if hours >= 8 and risk in ("low", "mid"):
            pay = max(pay, 1.5)
        edge = round(rng.uniform(.8, 1.2), 3)
        key = f"m{i:02d}"
        text = (f"{_hours_name(hours)}: about {hours} hour{'s' if hours != 1 else ''} to decipher, "
                f"pays {pay:g}x when it pays, {_risk_text(risk)}.")
        out.append({"key": key, "hours": hours, "pay": pay, "risk": risk,
                    "p_hit": _p_hit(pay, risk, edge), "text": text})
    return out


def _variant(word: str, rng: random.Random) -> str | None:
    swaps = [("o", "ö"), ("u", "ü"), ("a", "ä"), ("e", "ë"), ("i", "ï")]
    rng.shuffle(swaps)
    for a, b in swaps:
        if a in word:
            i = rng.choice([k for k, ch in enumerate(word) if ch == a])
            return word[:i] + b + word[i + 1:]
    return None


def build(seed: str, heroes: list[dict]) -> dict:
    rng = random.Random(E.h("zappese-seed", seed))
    taken: set[str] = set()

    def new_word(min_len=3, max_len=9) -> str:
        for _ in range(500):
            w = E.spell_word(rng)
            if w not in taken and min_len <= len(w) <= max_len:
                taken.add(w)
                return w
        raise RuntimeError("ran out of words")

    for hw in heroes:
        taken.add(hw["word"].lower())

    meanings = _meanings(rng)
    risky = [m for m in meanings if m["risk"] in ("high", "gamble")]

    # Slots: (pool, dialect)
    slots: list[tuple[str, str]] = []
    for d in E.DIALECTS:
        slots += [(f"background:{d}", d)] * BACKGROUND_SLOTS
    slots += [("shared", "shared")] * SHARED_JOB_SLOTS
    groups = [f"g{i}" for i in range(MOUTH_GROUPS)]
    mouth_slots = [(f"mouth:{groups[i % MOUTH_GROUPS]}", "shared") for i in range(MOUTH_SLOTS)]
    rare_slots = [("rare", "shared")] * RARE_SLOTS

    # Each meaning gets 3 or 4 words: 18 x 4 + 12 x 3 = 108 slots.
    counts = [4] * 18 + [3] * 12
    rng.shuffle(counts)
    copies_risky, copies_calm = [], []
    for m, c in zip(meanings, counts):
        (copies_risky if m in risky else copies_calm).extend([m] * c)
    rng.shuffle(copies_risky)
    rng.shuffle(copies_calm)

    assigned: list[tuple[tuple[str, str], dict]] = []
    for s in mouth_slots + rare_slots:
        src = copies_risky or copies_calm
        assigned.append((s, src.pop()))
    rest = copies_risky + copies_calm
    rng.shuffle(rest)
    open_slots = list(slots)
    # Spread each meaning over different pools where possible.
    for m in rest:
        idx = next((i for i, s in enumerate(open_slots)
                    if not any(a[0][0] == s[0] and a[1]["key"] == m["key"] for a in assigned)), 0)
        assigned.append((open_slots.pop(idx), m))

    words: list[dict] = []
    for (pool, dialect), m in assigned:
        words.append({"word": new_word(), "kind": "job", "dialect": dialect, "pool": pool,
                      "meaning_key": m["key"], "meaning_text": m["text"], "time_hours": m["hours"],
                      "pay_mult": m["pay"], "risk": m["risk"], "p_hit": m["p_hit"], "day_rules": {}})

    # False friends: a near-spelling in another dialect with another meaning.
    bg_words = [w for w in words if w["pool"].startswith("background:")]
    rng.shuffle(bg_words)
    made = 0
    for base in bg_words:
        if made >= FALSE_FRIENDS:
            break
        target = next((w for w in bg_words if w["dialect"] != base["dialect"]
                       and w["meaning_key"] != base["meaning_key"] and not w.get("_ff")), None)
        v = _variant(base["word"], rng)
        if not target or not v or v in taken:
            continue
        taken.discard(target["word"])
        target["word"] = v
        taken.add(v)
        target["_ff"] = base["_ff"] = True
        made += 1

    # Day words: two per weekday, in the shared pool.
    for d in range(7):
        far = (d + 4) % 7
        words.append({"word": new_word(), "kind": "day", "dialect": "shared", "pool": "shared",
                      "meaning_key": f"day{d}a", "time_hours": 4, "pay_mult": 1.0, "risk": "mid",
                      "p_hit": _p_hit(1.0, "mid", 1.0),
                      "day_rules": {"home": d, "pay": {str(d): 1.7, str(far): 0.5}},
                      "meaning_text": f"{WEEKDAYS[d]} luck: pays much more on {WEEKDAYS[d]}s and "
                                      f"less on {WEEKDAYS[far]}s."})
        words.append({"word": new_word(), "kind": "day", "dialect": "shared", "pool": "shared",
                      "meaning_key": f"day{d}b", "time_hours": 3, "pay_mult": 1.0, "risk": "low",
                      "p_hit": _p_hit(1.0, "low", 1.0),
                      "day_rules": {"home": d, "pay": {str(d): 2.0}, "pay_else": 0.6, "hours": {str(d): 8}},
                      "meaning_text": f"{WEEKDAYS[d]} rest: an 8-hour dig that pays 2x on {WEEKDAYS[d]}s, "
                                      f"and a poor shallow dig on other days."})

    # Outcome and number words (reports only).
    for key, n in OUTCOMES.items():
        for _ in range(n):
            words.append({"word": new_word(3, 7), "kind": "outcome", "dialect": "any", "pool": "report",
                          "meaning_key": key, "meaning_text": {
                              "out:paid": "It paid.", "out:nothing": "Nothing found.",
                              "out:jackpot": "Jackpot!", "out:early": "Back early.",
                              "out:small": "A little something.", "out:parts": "Paid in parts."}[key]})
    for n in range(1, 13):
        words.append({"word": new_word(2, 6), "kind": "number", "dialect": "any", "pool": "report",
                      "meaning_key": f"num:{n}", "meaning_text": f"The number {n} (hours in the archive)."})

    # Hero words.
    for hw in heroes:
        eff = hw.get("effect") or {"type": "none"}
        words.append({"word": hw["word"].lower(), "kind": "hero", "dialect": "hero", "pool": "hero",
                      "meaning_key": f"hero:{hw['hero'].lower()}", "hero": hw["hero"],
                      "hero_asset_id": hw.get("hero_asset_id"),
                      "meaning_text": hw.get("meaning_text") or E.EFFECTS.get(eff["type"], {}).get("desc", ""),
                      "time_hours": hw.get("time_hours", 4), "pay_mult": hw.get("pay_mult", 1.0),
                      "risk": hw.get("risk", "mid"), "p_hit": hw.get("p_hit", _p_hit(1.0, "mid", 1.15)),
                      "effect": eff, "day_rules": {}})

    # Glyphs: every button word gets one. Some glyphs say two words in two
    # dialects (glyph false friends); some come in look-alike pairs.
    builder = G.GlyphBuilder(rng)
    button_words = [w for w in words if w["kind"] in ("job", "day", "hero")]
    rng.shuffle(button_words)
    share_pairs: list[tuple[dict, dict]] = []
    bg = [w for w in button_words if w["pool"].startswith("background:")]
    used = set()
    for a in bg:
        if len(share_pairs) >= SHARED_GLYPHS:
            break
        if id(a) in used:
            continue
        b = next((x for x in bg if id(x) not in used and x is not a and x["dialect"] != a["dialect"]
                  and x["meaning_key"] != a["meaning_key"]), None)
        if b:
            share_pairs.append((a, b))
            used.update({id(a), id(b)})

    glyphs: list[dict] = [{"glyph_id": 0, "spec": G.decoy_spec()}]
    next_id = 1

    def new_glyph(lookalike_of: int | None = None) -> int:
        nonlocal next_id
        spec = None
        if lookalike_of is not None:
            spec = builder.add_lookalike(lookalike_of - 1)
        if spec is None:
            spec = builder.add()
        gid = next_id
        glyphs.append({"glyph_id": gid, "spec": spec})
        next_id += 1
        return gid

    for a, b in share_pairs:
        a["glyph_id"] = b["glyph_id"] = new_glyph()
    pending = [w for w in button_words if id(w) not in used]
    lookalike_bases: list[int] = []
    for w in pending:
        if len(lookalike_bases) < LOOKALIKE_GLYPHS and rng.random() < .15 and next_id > 1:
            base = rng.randint(1, next_id - 1)
            w["glyph_id"] = new_glyph(lookalike_of=base)
            lookalike_bases.append(base)
        else:
            w["glyph_id"] = new_glyph()

    for w in words:
        w.pop("_ff", None)

    orders = ["JON", "OJN", "JNO", "ONJ", "NJO", "NOJ"]
    secrets = {
        "deal_salt": f"d{E.h('deal', seed)}",
        "card_salt": f"c{E.h('card', seed)}",
        "drift_salt": f"r{E.h('drift', seed)}",
        "drift_start": "2027-01",
        "dialect_orders": {d: rng.choice(orders) for d in E.DIALECTS},
        "mouth_groups": {m: groups[rng.randrange(MOUTH_GROUPS)] for m in MOUTHS},
        "skin_hands": {s: rng.randrange(E.HANDS) for s in SKINS},
        "hero_dialects": {hw["hero"]: rng.choice(E.DIALECTS) for hw in heroes},
    }
    # Make sure every mouth group is used by at least one mouth.
    for i, g in enumerate(groups):
        if g not in secrets["mouth_groups"].values():
            secrets["mouth_groups"][MOUTHS[i]] = g
    return {"settings": dict(DEFAULT_SETTINGS), "secrets": secrets, "words": words, "glyphs": glyphs}


# ─────────────────────────────────────────────
# SQL output
# ─────────────────────────────────────────────

def _q(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (dict, list)):
        return "'" + json.dumps(v, ensure_ascii=False).replace("'", "''") + "'::jsonb"
    return "'" + str(v).replace("'", "''") + "'"


WORD_COLS = ["word", "kind", "dialect", "pool", "meaning_key", "meaning_text", "time_hours", "pay_mult",
             "risk", "p_hit", "day_rules", "hero", "hero_asset_id", "effect", "glyph_id"]


def to_sql(lang: dict) -> str:
    out = ["-- Zappese dictionary. PRIVATE: this is the answer key. Never commit or share it.",
           "-- Run once in the Supabase SQL Editor, after zappese_setup.sql.",
           "BEGIN;",
           "INSERT INTO zappese_config (key, value) VALUES "
           f"('settings', {_q(lang['settings'])}), ('secrets', {_q(lang['secrets'])}) "
           "ON CONFLICT (key) DO NOTHING;"]
    for g in lang["glyphs"]:
        out.append(f"INSERT INTO zappese_glyphs (glyph_id, spec) VALUES ({g['glyph_id']}, {_q(g['spec'])}) "
                   "ON CONFLICT (glyph_id) DO NOTHING;")
    for w in lang["words"]:
        vals = ", ".join(_q(w.get(c)) for c in WORD_COLS)
        out.append(f"INSERT INTO zappese_words ({', '.join(WORD_COLS)}) VALUES ({vals}) "
                   "ON CONFLICT (word) DO NOTHING;")
    out.append("COMMIT;")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--heroes", help="JSON list of Hero words (private)")
    ap.add_argument("--seed", default=None, help="secret seed (random if left out)")
    ap.add_argument("--out", default="zappese_seed_private.sql")
    ap.add_argument("--sheet", help="also write a contact sheet PNG of every glyph")
    args = ap.parse_args()
    heroes = json.load(open(args.heroes, encoding="utf-8")) if args.heroes else []
    seed = args.seed or pysecrets.token_hex(16)
    lang = build(seed, heroes)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(to_sql(lang))
    if args.sheet:
        with open(args.sheet, "wb") as f:
            f.write(G.contact_sheet([(g["glyph_id"], g["spec"]) for g in lang["glyphs"]]))
    kinds: dict[str, int] = {}
    for w in lang["words"]:
        kinds[w["kind"]] = kinds.get(w["kind"], 0) + 1
    print(f"Wrote {args.out}: {len(lang['words'])} words {kinds}, {len(lang['glyphs'])} glyphs.")


if __name__ == "__main__":
    main()
