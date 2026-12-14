"""
bloom_engine.py — rules for The Bloom (no Discord or database code in here).

State is one JSON-friendly dict per server. Nothing can be lost: no wilting,
no penalties. Nothing you do alone counts, except in admin solo-test mode.
"""

import math
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")

SPARK_TYPES = ["zolt", "scorch", "jinx", "moss", "glitch", "null"]
PLOTS = 20
WATERS_PER_DAY = 3
MAX_LEVEL = 3          # one Spark plus two boosts of the same type
MILESTONES = [(1 / 3, "grass", "Grass"), (1 / 2, "butterflies", "Butterflies"),
              (3 / 4, "visitor", "Rare visitor")]


# The scene for each week, in turn. Add a name here after adding it to bloom_render.THEMES.
ROTATION = ["winter", "desert"]


def now_central() -> datetime:
    return datetime.now(timezone.utc).astimezone(CENTRAL)


def new_garden(week: int = 1) -> dict:
    today = now_central().date()
    monday = today - timedelta(days=today.weekday())
    return {"week": week, "start": monday.isoformat(), "day_offset": 0, "flowers": [],
            "waters": {}, "sparks_used": [], "solo": False, "closed": False,
            "log": [], "names": {}, "featured": [], "note_date": None,
            "final_posted": False, "paused": False, "history": [],
            "theme": ROTATION[(week - 1) % len(ROTATION)]}


def day_index(g: dict) -> int:
    """0 = Monday. day_offset lets an admin skip ahead while testing."""
    start = datetime.fromisoformat(g["start"]).date()
    return max(0, min(6, (now_central().date() - start).days + g["day_offset"]))


def flower(g: dict, no: int) -> dict | None:
    return next((f for f in g["flowers"] if f["no"] == no), None)


def my_flower(g: dict, user: str) -> dict | None:
    return next((f for f in g["flowers"] if f["owner"] == user), None)


# ── Surprise blooms ──────────────────────────────────────────────────────────
# A flower grows a closed bud. The first two Spark types it receives decide what
# it opens into; pairs without a recipe open into the petal flower ("classic").
# A bud that Sparks haven't opened becomes a Frost Lily with five waterers.
# A form never changes once set.

FORMS = {"saguaro": "Sunset Saguaro", "firework": "Firework Bloom", "lantern": "Lantern Vine",
         "crystal": "Crystal Cluster", "bubble": "Bubble Blossom", "totem": "Glitch Totem",
         "glowcap": "Glowcap Ring", "frost": "Frost Lily"}
RECIPES = {("moss", "scorch"): "saguaro", ("scorch", "zolt"): "firework", ("jinx", "scorch"): "lantern",
           ("null", "zolt"): "crystal", ("glitch", "null"): "bubble", ("glitch", "zolt"): "totem",
           ("jinx", "moss"): "glowcap"}
FROST_WATERERS = 5


def is_bud(f: dict) -> bool:
    return not f.get("form") and (f["water"] >= 2 or bool(f["tends"]))


def check_form(g: dict, f: dict, announce: bool = True) -> str | None:
    """Open the bud if it has earned it. Returns the new form's key, or None
    (also None for a plain petal flower, which isn't a surprise to announce)."""
    if f.get("form"):
        return None
    if len(f["tends"]) >= 2:
        f["form"] = RECIPES.get(tuple(sorted(list(f["tends"])[:2])), "classic")
    elif len(set(f["waterers"].values())) >= FROST_WATERERS:
        f["form"] = "frost"
    if f.get("form") not in FORMS:
        return None
    if announce:
        _log(g, f["owner"], f["no"], "open", f["form"])
    return f["form"]


def settle(g: dict):
    """Give flowers saved before surprise blooms existed their form, quietly."""
    for f in g["flowers"]:
        check_form(g, f, announce=False)


def types_on(f: dict) -> list[str]:
    return [t for t in SPARK_TYPES if t in f["tends"]]


def bloom_name(f: dict) -> str:
    n = len(f["tends"])
    if f.get("form") in FORMS:
        return ("Giant " if n >= 6 else "") + FORMS[f["form"]]
    if is_bud(f):
        return "Closed bud"
    if n >= 6:
        return "Giant bloom"
    if n >= 3:
        return "Rare bloom"
    if n:
        return "Tended bloom"
    return ["Seed", "Sprout"][f["water"]] if f["water"] < 2 else "Simple bloom"


# ── Plant ────────────────────────────────────────────────────────────────────

def plant(g: dict, user: str, name: str) -> tuple[dict | None, str]:
    if g["closed"]:
        return None, "This garden has bloomed. A new one is coming."
    mine = my_flower(g, user)
    if mine:
        return None, f"You already have #{mine['no']} this week."
    if len(g["flowers"]) >= PLOTS:
        return None, "Every bed is full this week. You can still water and tend."
    f = {"no": len(g["flowers"]) + 1, "owner": user, "name": name[:20], "water": 0,
         "waterers": {}, "tends": {}, "boosts": {}, "seed": random.randrange(1, 10**6),
         "day": day_index(g)}
    g["flowers"].append(f)
    set_name(g, user, name)
    return f, ""


def set_name(g: dict, user: str, name: str):
    """Remember display names so notes and keepsakes can thank people."""
    g.setdefault("names", {})[user] = name[:20]


def name_of(g: dict, user: str) -> str:
    return g.get("names", {}).get(user) or "A friend"


def _log(g: dict, user: str, no: int, kind: str, spark: str | None = None):
    g.setdefault("log", []).append(
        {"day": day_index(g), "u": user, "no": no, "kind": kind, "type": spark})


# ── Water ────────────────────────────────────────────────────────────────────

def _today(g: dict) -> str:
    return str(day_index(g))


def waters_left(g: dict, user: str) -> int:
    return WATERS_PER_DAY - g["waters"].get(user, {}).get(_today(g), 0)


def thirsty(g: dict) -> list[dict]:
    day = _today(g)
    return [f for f in g["flowers"] if day not in f["waterers"]]


def waterable(g: dict, user: str) -> list[dict]:
    """Flowers this person can water right now, longest-waiting first."""
    out = [f for f in thirsty(g) if g["solo"] or f["owner"] != user]
    return sorted(out, key=lambda f: (max(map(int, f["waterers"]), default=-1), f["no"]))


def water(g: dict, user: str, no: int) -> str:
    """Returns "" on success, else why not."""
    if g["closed"]:
        return "This garden has bloomed."
    f = flower(g, no)
    if not f or f not in waterable(g, user):
        return "That flower can't use your water right now."
    if not g["solo"] and waters_left(g, user) <= 0:
        return "You've used today's three waters. Come back tomorrow."
    f["water"] += 1
    f["waterers"][_today(g)] = user
    mine = g["waters"].setdefault(user, {})
    mine[_today(g)] = mine.get(_today(g), 0) + 1
    _log(g, user, no, "water")
    check_form(g, f)
    return ""


# ── Tend ─────────────────────────────────────────────────────────────────────
# On each friend's flower a person can add ONE new type (raises the bloom level)
# and ONE boost (a type already there gets stronger, up to MAX_LEVEL). So big
# collections stay useful, and a Giant still takes six different people.

def level(f: dict, kind: str) -> int:
    return 1 + len(f.get("boosts", {}).get(kind, [])) if kind in f["tends"] else 0


def tendable(g: dict, user: str, f: dict) -> bool:
    if g["closed"] or f["water"] < 1:
        return False
    return g["solo"] or f["owner"] != user


def available_sparks(g: dict, sparks: list[dict]) -> list[dict]:
    """Unused Sparks, the most duplicated types first so rare ones are kept."""
    used = set(g["sparks_used"])
    free = [s for s in sparks if s["asset_id"] not in used
            and str(s.get("spark_type", "")).lower() in SPARK_TYPES]
    count = {}
    for s in free:
        kind = s["spark_type"].lower()
        count[kind] = count.get(kind, 0) + 1
    return sorted(free, key=lambda s: -count[s["spark_type"].lower()])


def new_for(g: dict, user: str, f: dict, sparks: list[dict]) -> dict | None:
    if not tendable(g, user, f) or (not g["solo"] and user in f["tends"].values()):
        return None
    return next((s for s in available_sparks(g, sparks)
                 if s["spark_type"].lower() not in f["tends"]), None)


def boost_for(g: dict, user: str, f: dict, sparks: list[dict]) -> dict | None:
    boosters = [u for users in f.get("boosts", {}).values() for u in users]
    if not tendable(g, user, f) or (not g["solo"] and user in boosters):
        return None
    return next((s for s in available_sparks(g, sparks)
                 if 0 < level(f, s["spark_type"].lower()) < MAX_LEVEL), None)


def spark_for(g: dict, user: str, f: dict, sparks: list[dict]) -> tuple[dict, bool] | None:
    """(spark, is_boost) this person would send here, or None. New types first."""
    s = new_for(g, user, f, sparks)
    if s:
        return s, False
    s = boost_for(g, user, f, sparks)
    return (s, True) if s else None


def tend(g: dict, user: str, no: int, sparks: list[dict]) -> tuple[str, bool] | None:
    """Send one fitting Spark to a flower. Returns (type, is_boost), or None."""
    f = flower(g, no)
    found = spark_for(g, user, f, sparks) if f else None
    if not found:
        return None
    s, boost = found
    kind = s["spark_type"].lower()
    if boost:
        f.setdefault("boosts", {}).setdefault(kind, []).append(user)
    else:
        f["tends"][kind] = user
    g["sparks_used"].append(s["asset_id"])
    _log(g, user, no, "boost" if boost else "spark", kind)
    check_form(g, f)
    return kind, boost


def closeness(f: dict):
    """Sort key: flowers nearest their next bloom level first."""
    n = len(f["tends"])
    return ((3 - n) if n < 3 else (6 - n), -n, f["no"])


def tend_all(g: dict, user: str, sparks: list[dict]) -> list[tuple[int, str, bool]]:
    """Spread everything: new types everywhere first, then boosts."""
    done = []
    for boosting in (False, True):
        for f in sorted(g["flowers"], key=closeness):
            found = spark_for(g, user, f, sparks)
            if found and found[1] == boosting:
                kind, boost = tend(g, user, f["no"], sparks)
                done.append((f["no"], kind, boost))
    return done


# ── Helpers and the morning note ─────────────────────────────────────────────

def helpers(f: dict) -> list[tuple[str, int, list[str]]]:
    """Everyone who grew a flower: (user, waterings, Spark types sent)."""
    out: dict[str, list] = {}
    for user in f["waterers"].values():
        out.setdefault(user, [0, []])[0] += 1
    for kind, user in f["tends"].items():
        out.setdefault(user, [0, []])[1].append(kind)
    for kind, users in f.get("boosts", {}).items():
        for user in users:
            out.setdefault(user, [0, []])[1].append(kind)
    return [(user, water, kinds) for user, (water, kinds) in out.items()]


SPARK_LINES = {
    "zolt": "{who}'s Zolt sent sparks dancing around {what}.",
    "scorch": "{who}'s Scorch kept {what} warm.",
    "jinx": "A firefly from {who}'s Jinx settled beside {what}.",
    "moss": "{who}'s Moss sent a vine creeping up {what}.",
    "glitch": "{who}'s Glitch remixed a petal on {what}.",
    "null": "{who}'s Null left quiet stars over {what}.",
}


def morning_note(g: dict, clean=lambda s: s) -> str:
    """What happened yesterday. One post for everyone, so it takes turns:
    flowers left out of the last note are mentioned first."""
    def who(user):
        return clean(name_of(g, user))

    def what(no):
        return f"{who(flower(g, no)['owner'])}'s #{no}"

    today = day_index(g)
    events = [x for x in g.get("log", []) if x["day"] == today - 1 and flower(g, x["no"])]
    lines = ["\U0001F33C **Yesterday in the garden**"]
    if not events:
        lines.append("The garden slept soundly. Nothing wilted.")
    else:
        last, seen = set(g.get("featured", [])), []

        def pick(pool, count, say):
            random.shuffle(pool)
            pool.sort(key=lambda x: x["no"] in last)
            for x in pool:
                if count and x["no"] not in seen:
                    seen.append(x["no"])
                    lines.append(say(x))
                    count -= 1

        opened = [x for x in events if x["kind"] == "open"]
        for x in opened[:3]:
            owner = who(flower(g, x["no"])["owner"])
            lines.append(f"\U0001F381 {owner}'s #{x['no']} bud opened into a **{FORMS[x['type']]}**.")
        events = [x for x in events if x["kind"] != "open"]
        sparks = [x for x in events if x["kind"] != "water"]
        waters = [x for x in events if x["kind"] == "water"]
        pick(list(sparks), 2, lambda x: SPARK_LINES[x["type"]].format(who=who(x["u"]), what=what(x["no"])))
        pick(list(waters), 2, lambda x: f"{who(x['u'])} watered {what(x['no'])}.")
        g["featured"] = seen
        people = list(dict.fromkeys(who(x["u"]) for x in events))
        shown = ", ".join(people[:20]) + (f" and {len(people) - 20} more" if len(people) > 20 else "")
        w, s = len(waters), len(sparks)
        lines.append(f"{w} watering{'s' if w != 1 else ''} and {s} Spark visit{'s' if s != 1 else ''}. "
                     f"Thank you, {shown}.")
    if today == 3:
        lines.append("Halfway through the week. A little water goes a long way.")
    lines.append(f"**{goal_line(g)}.**")
    return "\n".join(lines)


def week_stats(g: dict) -> dict:
    """The experiment's one number: how many people came back on a third day."""
    days: dict[str, set] = {}
    for f in g["flowers"]:
        days.setdefault(f["owner"], set()).add(f["day"])
    for x in g.get("log", []):
        if x["kind"] == "open":
            continue
        days.setdefault(x["u"], set()).add(x["day"])
    real = [d for user, d in days.items() if not user.startswith("test-")]
    return {"week": g["week"], "people": len(real), "three_days": sum(len(d) >= 3 for d in real)}


def stats_line(s: dict) -> str:
    return f"Week {s['week']}: {s['people']} joined, {s['three_days']} came on 3 or more days."


# ── Weekly schedule (Central time) ───────────────────────────────────────────

OPEN_HOUR, NOTE_UNTIL, BLOOM_HOUR = 9, 12, 18


def due(g: dict, now: datetime) -> list[str]:
    """What the schedule owes right now: "bloom", "open", "note".
    Monday 9am opens, 9am Tue-Sun a note, Sunday 6pm the bloom."""
    if g.get("paused"):
        return []
    today = now.date()
    monday = today - timedelta(days=today.weekday())
    unposted = bool(g["flowers"]) and not g.get("final_posted")
    if datetime.fromisoformat(g["start"]).date() < monday:      # last week's garden
        out = ["bloom"] if unposted else []
        if now.weekday() > 0 or now.hour >= OPEN_HOUR:
            out.append("open")
        return out
    if now.weekday() == 6 and now.hour >= BLOOM_HOUR:
        return ["bloom"] if unposted else []
    if (now.weekday() > 0 and OPEN_HOUR <= now.hour < NOTE_UNTIL and not g["closed"]
            and g["flowers"] and g.get("note_date") != today.isoformat()):
        return ["note"]
    return []


# ── Shared goal ──────────────────────────────────────────────────────────────

def progress(g: dict) -> dict:
    possible = sum(7 - f["day"] for f in g["flowers"])
    done = sum(len(f["waterers"]) for f in g["flowers"])
    marks = [{"key": k, "label": label, "share": s,
              "need": max(1, math.ceil(possible * s))} for s, k, label in MILESTONES]
    for m in marks:
        m["unlocked"] = possible > 0 and done >= m["need"]
    upcoming = next((m for m in marks if not m["unlocked"]), None)
    return {"done": done, "possible": possible, "marks": marks, "next": upcoming}


def goal_line(g: dict) -> str:
    p = progress(g)
    if not p["possible"]:
        return "Plant the first seed"
    if not p["next"]:
        return "Everything is unlocked. Look what you grew!"
    n = p["next"]["need"] - p["done"]
    what = {"grass": "grows the grass", "butterflies": "brings the butterflies",
            "visitor": "calls a rare visitor"}[p["next"]["key"]]
    return f"{n} more {'watering' if n == 1 else 'waterings'} {what}"
