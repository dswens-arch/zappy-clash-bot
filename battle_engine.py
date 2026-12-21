"""
battle_engine.py
----------------
Resolves a Zappy Clash battle between two Zappies.
Returns a full play-by-play log with Discord-ready flavor text.

Three rounds. Both Zappies attack each round.
First to 0 HP loses. Ties go to the higher VLT Zappy.
"""

import random
from dataclasses import dataclass, field
from typing import Optional

# ─────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────
STARTING_HP     = 100
CRIT_MULTIPLIER = 2.0    # Default crit = 2x damage
ROUNDS          = 3


@dataclass
class Fighter:
    """Represents one Zappy in a battle."""
    asset_id:    int
    name:        str
    unit_name:   str
    VLT:         int
    INS:         int
    SPK:         int
    image_url:   str            = ""
    abilities:   list           = field(default_factory=list)  # 0, 1, or 2 ability dicts — a Zappy can have both a companion-head ability and a rare-skin ability
    combo:       Optional[str]  = None
    is_hero:     bool           = False
    is_collab:   bool           = False
    hero_type:   Optional[str]  = None
    collab_type: Optional[str]  = None

    # Spark companion
    spark_type:        Optional[str]   = None   # zolt / scorch / jinx / moss / glitch / null
    spark_tier:        int             = 0      # 0 = no spark equipped
    spark_asset_id:    Optional[int]   = None   # ASA ID of the equipped Spark

    # Battle state
    hp:              int   = field(default=STARTING_HP, init=False)
    crit_multiplier: float = field(default=CRIT_MULTIPLIER, init=False)
    ability_used:    dict  = field(default_factory=dict, init=False)  # keyed by ability name -> bool, since a fighter can have 2 abilities now
    survived_zero:   bool  = field(default=False, init=False)   # Nine Lives tracker
    nine_lives_blocked: bool = field(default=False, init=False)  # Tree Hero Cat Up a Tree: Nine Lives / Mini Nine Lives can't save this fighter
    primal_rage_bonus:  int  = field(default=0,     init=False)  # Gorilla Hero Primal Rage: VLT added to the attack just calculated, for the battle log
    iron_shell_used:    bool  = field(default=False, init=False)   # Iron Shell one-time shield tracker
    skip_next_attack:   bool  = field(default=False, init=False)   # Royal Decree weakened-attack flag
    shield_active:      bool  = field(default=False, init=False)   # Divine Shield block flag
    rot_poisoned:       bool  = field(default=False, init=False)   # Rot Touch poison flag
    venom_poisoned:     bool  = field(default=False, init=False)   # Venom Bite poison flag
    bat_first_strike:   bool  = field(default=False, init=False)   # Echolocation: resolved this round, attacker goes first
    sweet_spot_active:  bool  = field(default=False, init=False)   # Pastel Sweet Spot heal-on-crit flag
    pure_signal_ready:  bool  = field(default=False, init=False)   # Clean Zappy no-variance first strike
    patience_guard:     bool  = field(default=False, init=False)   # Frog Patience: round 1 fired, awaiting round 2 payoff
    guaranteed_crit_next: bool = field(default=False, init=False)  # Frog Patience: round 2 guaranteed crit
    pack_hunt_stacks:   int   = field(default=0,     init=False)   # Wolf Pack Hunt: cumulative VLT stack count
    no_attack_this_round: bool = field(default=False, init=False)  # Frog Patience: fully sits out round 1's attack
    abduction_fire_round: Optional[int] = field(default=None, init=False)  # Alien Abduction: pre-rolled round (1 or 2), resolved once
    chance_once_fire_round: dict = field(default_factory=dict, init=False)  # keyed by ability name -> resolved round (or None if it missed), for one-time chance-based companion abilities
    dodge_active:          bool  = field(default=False, init=False)  # Third Eye: negates next incoming hit entirely
    opponent_attack_fails: bool  = field(default=False, init=False)  # Slip Up: set on the OPPONENT, zeroes their next attack
    damage_reduction_pct:  float = field(default=0.0,   init=False)  # Mini Beardown: reduces next incoming hit by this %
    temp_vlt_bonus:        int   = field(default=0,     init=False)  # Overcharge: flat VLT bonus for the current round only
    crit_multiplier_override: Optional[float] = field(default=None, init=False)  # Mini Lucky Foot: if a crit lands this round, use this multiplier instead of the default
    foresight_target:         Optional[str] = field(default=None, init=False)  # Foresight: which opponent stat was reduced, for restoration after round 1
    foresight_restore_value:  float         = field(default=0.0,  init=False)  # Foresight: original value to restore
    locked_stat:          Optional[str] = field(default=None, init=False)  # Alien Abduction: which stat is zeroed this round
    locked_stat_value:    int           = field(default=0,    init=False)  # Alien Abduction: original value to restore after the round
    ability_blocked_this_round: dict = field(default_factory=dict, init=False)  # keyed by ability name -> bool. Null cancelled this specific ability this round — gates passive side-effects (e.g. Pack Hunt) that live outside apply_ability()

    # Spark battle state
    spark_triggered:    bool  = field(default=False, init=False)   # Spark ability fired this battle
    spark_vlt_debuff:   int   = field(default=0,     init=False)   # Scorch: VLT reduction applied to opponent
    glitch_roll_range:  Optional[tuple] = field(default=None, init=False)  # Glitch: widened variance range

    @property
    def display_name(self) -> str:
        return self.name or self.unit_name

    @property
    def crit_chance(self) -> float:
        """SPK / 5 = crit % per round roll (SPK 100 = 20% chance)."""
        return self.SPK / 500.0


def build_fighter(zappy_data: dict) -> Fighter:
    """Build a Fighter from the output of algorand_lookup.get_zappy_for_battle()"""
    stats = zappy_data.get("stats", {})
    return Fighter(
        asset_id   = zappy_data["asset_id"],
        name       = zappy_data.get("name", ""),
        image_url  = zappy_data.get("image_url", ""),
        unit_name  = zappy_data.get("unit_name", ""),
        VLT        = stats.get("VLT", 50),
        INS        = stats.get("INS", 50),
        SPK        = stats.get("SPK", 50),
        abilities  = stats.get("abilities", []),
        combo      = stats.get("combo"),
        is_hero    = zappy_data.get("is_hero", False),
        is_collab  = zappy_data.get("is_collab", False),
        hero_type  = zappy_data.get("hero_type"),
        collab_type= zappy_data.get("collab_type"),
    )


def calculate_damage(attacker: Fighter, defender: Fighter, round_num: int) -> tuple[int, bool, str]:
    """
    Calculate damage dealt by attacker to defender.
    Returns: (damage, is_crit, flavor_note)
    """
    # Base damage: VLT * roll modifier (0.8 - 1.2) - defender INS reduction
    # Pure Signal: no roll variance on first attack
    if getattr(attacker, 'pure_signal_ready', False) and round_num == 1:
        roll = 1.0
        attacker.pure_signal_ready = False
    elif attacker.glitch_roll_range:
        roll = random.uniform(*attacker.glitch_roll_range)
    else:
        roll = random.uniform(0.8, 1.2)
    # Primal Rage (Gorilla): +1 VLT for every HP lost so far (up to +40), read at the
    # moment it swings, so a hit taken earlier in the same round already counts.
    # A Null companion can cancel it for a round that Gorilla starts hurt,
    # and it adds nothing while Abduction has beamed the VLT away.
    attacker.primal_rage_bonus = 0
    if (any(isinstance(a, dict) and a.get("name") == "Primal Rage" for a in attacker.abilities)
            and not attacker.ability_blocked_this_round.get("Primal Rage", False)
            and attacker.locked_stat != "VLT"):
        attacker.primal_rage_bonus = _primal_rage_amount(attacker)
    raw_damage = (attacker.VLT + attacker.primal_rage_bonus) * roll
    ins_reduction = defender.INS * 0.3   # INS reduces ~30% of damage
    damage = max(1, raw_damage - ins_reduction)

    # Stampede — flat bonus damage every round, no conditions, no RNG
    # (unless Null cancelled it this round — see apply_ability's Stampede branch)
    if (any(isinstance(a, dict) and a.get("name") == "Stampede" for a in attacker.abilities)
            and not attacker.ability_blocked_this_round.get("Stampede", False)):
        damage += 20

    # Crit check — Patience guarantees a crit in round 2
    if getattr(attacker, 'guaranteed_crit_next', False):
        is_crit = True
        attacker.guaranteed_crit_next = False
    else:
        is_crit = random.random() < attacker.crit_chance
    flavor_note = ""

    if is_crit:
        damage *= attacker.crit_multiplier
        flavor_note = "CRITICAL SURGE"

    return int(damage), is_crit, flavor_note


def _try_scorch_retaliation(attacker: Fighter, defender: Fighter, round_msg: list) -> None:
    """
    Scorch punishes an opponent's successful ability activation with a VLT
    (and, at T3, SPK) debuff. The main ability-trigger loop already calls this
    for abilities that fire through apply_ability()'s effect branches — but
    several abilities (Pack Hunt, Feeding Frenzy, Stampede, Echolocation) are
    implemented as standalone checks directly in the attack blocks instead,
    so they never set ability_triggered and were invisible to Scorch. Each of
    those call sites calls this helper directly right after their effect
    applies, so Scorch punishes them too.
    """
    if defender.spark_type != "scorch" or defender.spark_tier <= 0 or defender.spark_triggered:
        return
    t = defender.spark_tier
    debuff = {1: 10, 2: 15, 3: 20}[t]
    spk_debuff = 10 if t == 3 else 0
    attacker.VLT = max(10, attacker.VLT - debuff)
    if spk_debuff:
        attacker.SPK = max(10, attacker.SPK - spk_debuff)
    defender.spark_triggered = True
    msg = f"🔥 **SCORCH** retaliates — {attacker.display_name} paid a price for that ability. VLT -{debuff}"
    if spk_debuff:
        msg += f", SPK -{spk_debuff}"
    round_msg.append(msg + " for the rest of the battle.")


def _resolve_abduction_round(fighter: Fighter) -> int:
    """
    Alien's Abduction: 30% chance to fire round 1, 70% chance to fire round 2.
    Resolved once and cached so repeated checks (e.g. Null interception,
    then the real apply_ability call) agree on the same chosen round.
    """
    if fighter.abduction_fire_round is None:
        fighter.abduction_fire_round = 1 if random.random() < 0.30 else 2
    return fighter.abduction_fire_round


def _resolve_chance_once(fighter: Fighter, ability_name: str, chance: float) -> int:
    """
    Generic one-time-chance resolver for companion abilities like the mini-hero
    heads: rolled exactly once per battle, cached by ability name so repeated
    checks (Null interception, then the real apply_ability call) agree. Returns
    the round it fires on (1-3) if the roll succeeds, or -1 if it never fires.
    """
    if ability_name not in fighter.chance_once_fire_round:
        if random.random() < chance:
            fighter.chance_once_fire_round[ability_name] = random.randint(1, ROUNDS)
        else:
            fighter.chance_once_fire_round[ability_name] = -1
    return fighter.chance_once_fire_round[ability_name]


# Triggers that stay eligible every round they apply to, instead of being
# spent the first time they fire (and that Null only cancels for that round).
REPEATING_TRIGGERS = ("every", "rounds_2_3", "when_hurt")

# Tree Hero: Cat Up a Tree's chance to stop Nine Lives / Mini Nine Lives.
CAT_UP_A_TREE_CHANCE = 0.50
# Tree Hero: Spring Growth heal at the start of each round.
SPRING_GROWTH_HEAL = {2: 35, 3: 60}
# Gorilla Hero: Primal Rage gives +1 VLT for every this many HP lost, up to the cap.
PRIMAL_RAGE_HP_PER_VLT = 1
PRIMAL_RAGE_CAP = 40


def _primal_rage_amount(fighter: "Fighter") -> int:
    """VLT that Primal Rage adds for the HP the fighter has lost so far."""
    lost = max(0, STARTING_HP - fighter.hp)
    return min(PRIMAL_RAGE_CAP, lost // PRIMAL_RAGE_HP_PER_VLT)


def _announce_primal_rage(attacker: "Fighter", defender: "Fighter", dmg: int, round_msg: list) -> None:
    """Log line for a hit that Primal Rage powered, then let Scorch answer it."""
    rage = attacker.primal_rage_bonus
    attacker.primal_rage_bonus = 0
    if rage <= 0 or dmg <= 0:
        return
    if rage >= PRIMAL_RAGE_CAP:
        round_msg.append(f"  🦍 **PRIMAL RAGE!** {attacker.display_name} is in a full fury — +{rage} VLT behind that hit!")
    else:
        round_msg.append(f"  🦍 **PRIMAL RAGE** — {attacker.display_name} is hurting and angrier for it — +{rage} VLT behind that hit.")
    _try_scorch_retaliation(attacker, defender, round_msg)


def _has_nine_lives(fighter: Fighter) -> bool:
    """True if fighter carries Nine Lives (Cat Hero) or Mini Nine Lives (Cat Hat companion)."""
    return any(isinstance(a, dict) and a.get("name") in ("Nine Lives", "Mini Nine Lives")
               for a in fighter.abilities)


def apply_ability(fighter: Fighter, opponent: Fighter, round_num: int, ability: dict) -> tuple[bool, str]:
    """
    Try to trigger ONE specific ability belonging to fighter (fighter may have
    up to 2 abilities; the round loop calls this once per ability).
    Returns (triggered, message)
    """
    if not ability:
        return False, ""

    # Guard against legacy string format
    if isinstance(ability, str):
        return False, ""

    ability_name = ability.get("name", "")
    if fighter.ability_used.get(ability_name, False):
        return False, ""

    trigger = ability.get("trigger_round")
    chance = ability.get("chance", 0)

    # Determine if this round triggers the ability
    should_trigger = False
    if trigger == round_num:
        should_trigger = True
    elif trigger == "random" and random.random() < 0.40:   # 40% chance per round
        should_trigger = True
    elif trigger == "weighted_1_2" and round_num == _resolve_abduction_round(fighter):
        should_trigger = True
    elif trigger == "every":
        should_trigger = True   # Fires every round — ability_used gate below is bypassed for these (see note)
    elif trigger == "passive":
        should_trigger = True   # Passive abilities always active, handled elsewhere
    elif trigger == "random_per_round" and random.random() < chance:
        should_trigger = True   # Independent roll every round (Eyes, Cables, Banana Peel, Rubber Ducky)
    elif trigger == "chance_once" and round_num == _resolve_chance_once(fighter, ability_name, chance):
        should_trigger = True   # Resolved once at battle start, fires on that one round if the roll hit (mini-hero heads)
    elif trigger == "vs_nine_lives" and round_num == 1 and _has_nine_lives(opponent):
        should_trigger = True   # Round 1, only against a Cat (Nine Lives or Mini Nine Lives)
    elif trigger == "rounds_2_3" and round_num in (2, 3):
        should_trigger = True   # Start of rounds 2 and 3 (Spring Growth)
    elif trigger == "when_hurt" and _primal_rage_amount(fighter) > 0:
        should_trigger = True   # Any round that starts with HP already lost (Primal Rage; its bonus is applied in calculate_damage)

    if not should_trigger:
        return False, ""

    if trigger not in REPEATING_TRIGGERS:
        fighter.ability_used[ability_name] = True   # repeating abilities must remain eligible to fire every round they apply to
    name = ability["name"]
    desc = ability["desc"]

    # Apply ability effects
    if name == "Inferno Surge":
        fighter.VLT = min(100, fighter.VLT * 2)
        return True, f"🔥 **INFERNO SURGE!** {fighter.display_name}'s VLT doubles this round!"

    elif name == "Divine Shield":
        fighter.shield_active = True
        return True, f"😇 **DIVINE SHIELD!** {fighter.display_name} blocks all incoming damage this round!"

    elif name == "Soul Deal":
        steal = 10
        opponent.INS = max(10, opponent.INS - steal)
        fighter.INS = min(100, fighter.INS + steal)
        return True, f"😈 **SOUL DEAL!** {fighter.display_name} steals {steal} INS from {opponent.display_name}!"

    elif name == "Nine Lives":
        fighter.survived_zero = True
        return True, f"😼 **NINE LIVES** locked in — {fighter.display_name} will survive one KO!"

    elif name == "Beardown":
        fighter.INS = min(100, fighter.INS + 30)
        return True, f"🐻 **BEARDOWN!** {fighter.display_name}'s INS surges — absorbs all damage this round!"

    elif name == "Death Roll":
        opponent.SPK = max(10, opponent.SPK - 50)
        return True, f"🐊 **DEATH ROLL!** {opponent.display_name} is locked — no crits possible this round!"

    elif name == "Lucky Foot":
        fighter.crit_multiplier = 3.0
        return True, f"🐇 **LUCKY FOOT!** {fighter.display_name}'s crits now deal 3x damage this battle!"

    elif name == "Chaos Mode":
        # Triple a random stat temporarily
        stat = random.choice(["VLT", "INS", "SPK"])
        if stat == "VLT":
            fighter.VLT = min(100, fighter.VLT * 3)
        elif stat == "INS":
            fighter.INS = min(100, fighter.INS * 3)
        else:
            fighter.SPK = min(100, fighter.SPK * 3)
        return True, f"🐱 **CHAOS MODE!** The Shitty Kitty goes feral — {stat} tripled! Nobody expected that."

    elif name == "Chroma Shift":
        stats = {"VLT": fighter.VLT, "INS": fighter.INS, "SPK": fighter.SPK}
        highest = max(stats, key=stats.get)
        lowest  = min(stats, key=stats.get)
        stats[highest], stats[lowest] = stats[lowest], stats[highest]
        fighter.VLT, fighter.INS, fighter.SPK = stats["VLT"], stats["INS"], stats["SPK"]
        return True, f"🌈 **CHROMA SHIFT!** {fighter.display_name} swaps {highest} and {lowest} — stats scrambled!"

    elif name == "Holy Ground":
        # Block opponent crits by reducing their SPK to near 0 this round
        original_spk = opponent.SPK
        opponent.SPK = 5
        return True, f"😇 **HOLY GROUND!** {opponent.display_name}'s crits are blocked. {fighter.display_name}'s Spark fires guaranteed!"

    elif name == "Abduction":
        opponent.locked_stat = "VLT"
        opponent.locked_stat_value = opponent.VLT
        opponent.VLT = 0
        return True, f"👽 **ABDUCTION!** {fighter.display_name} beams away {opponent.display_name}'s VLT — gone for the round!"

    elif name == "Antler Clash":
        debuff = 15
        opponent.VLT = max(10, opponent.VLT - debuff)
        return True, f"🦌 **ANTLER CLASH!** {fighter.display_name} locks antlers — {opponent.display_name}'s VLT drops by {debuff} for the rest of the battle!"

    elif name == "Royal Decree":
        opponent.skip_next_attack = True
        return True, f"👑 **ROYAL DECREE!** {fighter.display_name} raises a hand. {opponent.display_name}'s next attack is weakened — 60% damage reduction!"

    elif name == "Foresight":
        highest_stat = max(("VLT", "INS", "SPK"), key=lambda s: getattr(opponent, s))
        original_val = getattr(opponent, highest_stat)
        reduced_val = original_val * 0.85
        setattr(opponent, highest_stat, reduced_val)
        opponent.foresight_target = highest_stat            # tracked on the OPPONENT — their stat needs restoring, not the caster's
        opponent.foresight_restore_value = original_val
        return True, f"🧠 **FORESIGHT!** {fighter.display_name} read {opponent.display_name}'s {highest_stat} coming — cut by 15% for round 1."

    elif name == "Third Eye":
        fighter.dodge_active = True
        return True, f"👀 **THIRD EYE!** {fighter.display_name} sees it coming — the next hit won't land."

    elif name == "Overcharge":
        fighter.temp_vlt_bonus = 15
        return True, f"🔌 **OVERCHARGE!** {fighter.display_name} surges — VLT +15 this round."

    elif name == "Slip Up":
        opponent.opponent_attack_fails = True
        return True, f"🍌 **SLIP UP!** {opponent.display_name} loses their footing — their attack fails completely this round."

    elif name == "Squeak of Destiny":
        fighter.guaranteed_crit_next = True
        return True, f"🦆 **SQUEAK OF DESTINY!** The duck has spoken — guaranteed crit this round."

    elif name == "Mini Beardown":
        fighter.damage_reduction_pct = 0.5
        return True, f"🐻 **MINI BEARDOWN!** {fighter.display_name} braces — next hit taken is halved."

    elif name == "Mini Death Roll":
        opponent.SPK = max(10, opponent.SPK - 20)
        return True, f"🐊 **MINI DEATH ROLL!** {fighter.display_name} locks on — {opponent.display_name}'s SPK -20 this round."

    elif name == "Mini Lucky Foot":
        fighter.crit_multiplier_override = 2.5
        return True, f"🐰 **MINI LUCKY FOOT!** {fighter.display_name} feels lucky — any crit this round hits at 2.5x."

    elif name == "Mini Nine Lives":
        fighter.survived_zero = True
        return True, f"🐱 **MINI NINE LIVES!** {fighter.display_name} has one more life in reserve."

    elif name == "Cat Up a Tree":
        # Rolled once per battle (round 1 only, and only against a Cat). The
        # block itself is enforced in resolve_battle()'s Nine Lives check, so it
        # holds whether the Cat's ability fires before or after this one.
        if random.random() < CAT_UP_A_TREE_CHANCE:
            opponent.nine_lives_blocked = True
            return True, f"🌳 **CAT UP A TREE!** {opponent.display_name} climbed up and is stuck in the branches — no extra life this fight!"
        return True, f"🌳 **CAT UP A TREE** — {opponent.display_name} scrambles back down. Its extra life is still in play."

    elif name == "Spring Growth":
        heal = SPRING_GROWTH_HEAL.get(round_num, 0)
        before = fighter.hp
        fighter.hp = min(STARTING_HP, fighter.hp + heal)
        gained = fighter.hp - before
        if gained <= 0:
            return True, f"🌱 **SPRING GROWTH** — {fighter.display_name} is already in full bloom."
        return True, f"🌱 **SPRING GROWTH!** {fighter.display_name} grows back — +{gained} HP. (HP: {fighter.hp})"

    elif name == "Magic Burst":
        fighter.crit_multiplier = 3.0
        return True, f"🦄 **MAGIC BURST!** {fighter.display_name}'s horn crackles — next crit deals 3x!"

    elif name == "Bird Strike":
        # Force a crit next hit — we'll handle in damage calc
        return True, f"🐦 **BIRD STRIKE!** {fighter.display_name}'s bird swoops — guaranteed crit incoming!"

    elif name == "Siren Call":
        opponent.INS = max(10, opponent.INS // 2)
        return True, f"🎵 **SIREN CALL!** {opponent.display_name} is confused — INS halved this round!"

    elif name == "See-Through":
        # Passive: handled pre-battle in resolve_battle(), skip here
        return False, ""

    elif name == "Talon Strike":
        import random as _rand
        if _rand.random() < 0.5:
            bonus = int(opponent.hp * 0.8)
            opponent.hp -= bonus
            return True, f"🦅 **TALON STRIKE!** {fighter.display_name} dives — {bonus} bonus damage! {opponent.display_name} is reeling! (HP: {max(0, opponent.hp)})"
        else:
            return True, f"🦅 **TALON STRIKE MISSES!** {fighter.display_name} overcommits — no bonus damage this round."

    elif name == "Zappy Spirit":
        fighter.VLT += 5
        fighter.INS += 5
        fighter.SPK += 5
        return True, f"⚡ **ZAPPY SPIRIT** — Brand loyalty pays off. All stats +5."

    # ── New skin abilities ──────────────────────────────────────────────────

    elif name == "Echolocation":
        # Permanent SPK debuff, every round
        debuff = 20
        opponent.SPK = max(10, opponent.SPK - debuff)
        # 50% chance this round's attack order favors the Bat
        fighter.bat_first_strike = random.random() < 0.5
        msg = f"🦇 **ECHOLOCATION!** {fighter.display_name} pierces the dark — {opponent.display_name}'s SPK drops by {debuff} for the rest of the battle."
        if fighter.bat_first_strike:
            msg += f" {fighter.display_name} strikes first this round!"
        return True, msg

    elif name == "Stampede":
        # No stat effect here — the +20 flat damage is applied directly in
        # calculate_damage(), gated on ability_blocked_this_round["Stampede"]
        # so Null can cancel it like any other ability. This branch's only
        # job is to make Stampede participate in the trigger/Null loop.
        return True, f"🦬 **STAMPEDE!** {fighter.display_name} doesn't stop — bonus damage loaded into every hit this round."

    elif name == "Venom Bite":
        opponent.venom_poisoned = True
        return True, f"🐍 **VENOM BITE!** {fighter.display_name} sinks its fangs in — {opponent.display_name} is poisoned for the rest of the battle!"

    elif name == "Rot Touch":
        # Mark the opponent as poisoned — drain handled post-round in resolve_battle()
        opponent.rot_poisoned = True
        return True, f"🧟 **ROT TOUCH!** {fighter.display_name} infects {opponent.display_name} — 5 HP poison drain at end of rounds 2 and 3!"

    elif name == "Static Veil":
        debuff = int(opponent.VLT * 0.20)
        opponent.VLT = max(10, opponent.VLT - debuff)
        return True, f"☁️ **STATIC VEIL!** {opponent.display_name}'s signal scrambles — VLT drops by {debuff} this round!"

    elif name == "Viral Spread":
        steal = 15
        opponent.SPK = max(10, opponent.SPK - steal)
        fighter.SPK = min(100, fighter.SPK + steal)
        return True, f"🦠 **VIRAL SPREAD!** {fighter.display_name} absorbs {steal} SPK from {opponent.display_name}. The mutation spreads."

    elif name == "Battle Ink":
        fighter.VLT = min(100, fighter.VLT + 12)
        return True, f"🎨 **BATTLE INK!** {fighter.display_name}'s scars sharpen — VLT +12 for the rest of the battle!"

    elif name == "Sweet Spot":
        # Flag for post-crit heal — handled in resolve_battle() crit branch
        fighter.sweet_spot_active = True
        return True, f"🍬 **SWEET SPOT** locked in — next crit heals {fighter.display_name} for 5 HP!"

    elif name == "Ice Frame":
        debuff = 15
        opponent.SPK = max(10, opponent.SPK - debuff)
        return True, f"🔵 **ICE FRAME!** {fighter.display_name} freezes the window — {opponent.display_name}'s SPK drops by {debuff} this round!"

    elif name == "Pure Signal":
        # Handled in calculate_damage via fighter.pure_signal_ready flag
        fighter.pure_signal_ready = True
        return True, f"📡 **PURE SIGNAL** — {fighter.display_name} locks in. First strike hits at full VLT, no variance."

    elif name == "Patience":
        # Round 1 only inside the one-shot gate — sets up the turtle/guard.
        # The round 2 crit guarantee is handled separately below (outside this
        # gate) since ability_used would otherwise block it from firing twice.
        if round_num == 1:
            fighter.shield_active = True
            fighter.no_attack_this_round = True  # Frog sits fully out — not a weak swing, zero attack
            fighter.patience_guard = True        # marks round 1 complete, round 2 payoff pending
            return True, f"🐸 **PATIENCE** — {fighter.display_name} turtles up, watching. Guard raised — round 2 crit is locked in."
        return False, ""

    return False, ""


def apply_spark(fighter: Fighter, opponent: Fighter, is_crit: bool, dmg: int, round_num: int) -> tuple[int, str]:
    """
    Check and apply Spark companion ability if trigger condition is met.
    Called after damage is calculated each round.
    Returns (modified_dmg, message). One trigger per battle max.
    """
    if not fighter.spark_type or fighter.spark_tier == 0 or fighter.spark_triggered:
        return dmg, ""

    t = fighter.spark_tier

    # ── Zolt: crit → flat damage bonus ──────────────────────────────────────
    if fighter.spark_type == "zolt" and is_crit:
        bonus = {1: 15, 2: 25, 3: 35}[t]
        if t == 3:
            fighter.crit_multiplier = 2.5
        fighter.spark_triggered = True
        return dmg + bonus, (
            f"⚡ **ZOLT** crackles — {fighter.display_name}'s Spark surges on the crit! "
            f"+{bonus} damage added."
        )

    # ── Scorch: handled in round loop (ability interception) ───────────────────

    # ── Glitch: handled post-damage in round loop so HP check is accurate ─

    # ── Moss: passive — applied pre-battle in resolve_battle(), nothing here ─
    # ── Jinx: sudden death only — handled in tiebreaker block ────────────────
        # ── Null: handled in round loop (ability interception before apply_ability) ─
    return dmg, ""


# ─────────────────────────────────────────────
# Flavor text generators
# ─────────────────────────────────────────────

ROUND_OPENERS = [
    "The arena crackles with static.",
    "Electricity fills the air.",
    "The crowd goes silent.",
    "Both Zappies square up.",
    "The voltage is palpable.",
]

NORMAL_HIT = [
    "lands a clean hit",
    "connects with a solid strike",
    "finds the gap in the defense",
    "sparks fly on contact",
    "gets through the armor",
]

WEAK_HIT = [
    "barely scratches",
    "grazes",
    "taps",
    "the hit glances off",
]

CRIT_LINES = [
    "⚡ CRITICAL SURGE",
    "⚡ VOLTAGE SPIKE",
    "⚡ FULL POWER",
    "⚡ MAXIMUM CHARGE",
]

WIN_LINES = [
    "The crowd erupts! ⚡",
    "Victory! The arena shakes.",
    "Dominant performance.",
    "That's how it's done.",
    "Lightning strikes twice.",
]

UPSET_LINES = [
    "Nobody saw that coming! 🔥",
    "The underdog rises!",
    "Stats don't tell the whole story.",
    "Pure Spark energy!",
]


def resolve_battle(fighter_a: Fighter, fighter_b: Fighter) -> dict:
    """
    Main battle resolution function.
    Returns full battle log with Discord-formatted messages.
    """
    log = []
    round_logs = []

    # ── Pre-battle stat display ──
    log.append(f"⚡ **BRACKET MATCH**")
    log.append(f"**{fighter_a.display_name}** — VLT {fighter_a.VLT} · INS {fighter_a.INS} · SPK {fighter_a.SPK}")
    if fighter_a.combo:
        log.append(f"  ↳ {fighter_a.combo}")
    if fighter_a.spark_type and fighter_a.spark_tier > 0:
        log.append(f"  🌟 Spark: **{fighter_a.spark_type.capitalize()}** T{fighter_a.spark_tier}")
    log.append(f"vs. **{fighter_b.display_name}** — VLT {fighter_b.VLT} · INS {fighter_b.INS} · SPK {fighter_b.SPK}")
    if fighter_b.combo:
        log.append(f"  ↳ {fighter_b.combo}")
    if fighter_b.spark_type and fighter_b.spark_tier > 0:
        log.append(f"  🌟 Spark: **{fighter_b.spark_type.capitalize()}** T{fighter_b.spark_tier}")
    log.append("")

    # ── Moss passive: INS boost before round 1 ──
    for fighter in [fighter_a, fighter_b]:
        if fighter.spark_type == "moss" and fighter.spark_tier > 0:
            ins_bonus = {1: 8, 2: 14, 3: 20}[fighter.spark_tier]
            vlt_bonus = 8 if fighter.spark_tier == 3 else 0
            fighter.INS = min(100, fighter.INS + ins_bonus)
            if vlt_bonus:
                fighter.VLT = min(100, fighter.VLT + vlt_bonus)
            msg = f"🌿 **MOSS** stirs — {fighter.display_name}'s companion settles in. INS +{ins_bonus} before battle."
            if vlt_bonus:
                msg += f" VLT +{vlt_bonus}."
            log.append(msg)
            fighter.spark_triggered = True  # Moss is passive, mark as used
    # ── See-Through passive: pre-battle counter-read ──
    for fighter, opponent in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
        ability = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "See-Through"), None)
        if ability:
            opp_stats = {"VLT": opponent.VLT, "INS": opponent.INS, "SPK": opponent.SPK}
            dominant = max(opp_stats, key=opp_stats.get)
            dominant_val = opp_stats[dominant]

            # Counter map: VLT → +INS, INS → +VLT, SPK → +VLT (aggression)
            BONUS_PCT = 0.18  # 18% of opponent's dominant stat
            bonus = int(dominant_val * BONUS_PCT)

            if dominant == "VLT":
                counter_stat = "INS"
                fighter.INS = min(100, fighter.INS + bonus)
                counter_label = "braces for the assault"
            elif dominant == "INS":
                counter_stat = "VLT"
                fighter.VLT = min(100, fighter.VLT + bonus)
                counter_label = "targets the soft spots"
            else:  # SPK
                counter_stat = "VLT"
                fighter.VLT = min(100, fighter.VLT + bonus)
                counter_label = "stays aggressive"

            log.append(
                f"🩻 **SEE-THROUGH** — {fighter.display_name} reads {opponent.display_name}'s dominant stat "
                f"(**{dominant} {dominant_val}**) and {counter_label}. "
                f"+{bonus} {counter_stat} applied before the battle begins."
            )
            fighter.ability_used["See-Through"] = True

    # ── Zebra passive: randomize opponent's crit multiplier ──
    for fighter, opponent in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
        ability = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "Pattern Break"), None)
        if ability:
            new_mult = round(random.uniform(1.5, 3.0), 1)
            opponent.crit_multiplier = new_mult
            log.append(
                f"🦓 **PATTERN BREAK** — {fighter.display_name}'s chaos bleeds into {opponent.display_name}. "
                f"Their crit multiplier is now {new_mult}x — they don't know if that's good or bad."
            )
            fighter.ability_used["Pattern Break"] = True

    # ── Vitiligo passive: balance finder ──
    for fighter, opponent in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
        ability = next((a for a in fighter.abilities if isinstance(a, dict) and a.get("name") == "Split Focus"), None)
        if ability:
            f_stats  = {"VLT": fighter.VLT, "INS": fighter.INS, "SPK": fighter.SPK}
            o_stats  = {"VLT": opponent.VLT, "INS": opponent.INS, "SPK": opponent.SPK}
            opp_sorted = sorted(o_stats, key=o_stats.get)
            low1, low2 = opp_sorted[0], opp_sorted[1]
            gap = abs(o_stats[low1] - o_stats[low2])
            bonus = max(1, gap // 2)
            weakest_self = min(f_stats, key=f_stats.get)
            if weakest_self == "VLT":
                fighter.VLT = min(100, fighter.VLT + bonus)
            elif weakest_self == "INS":
                fighter.INS = min(100, fighter.INS + bonus)
            else:
                fighter.SPK = min(100, fighter.SPK + bonus)
            log.append(
                f"🌸 **SPLIT FOCUS** — {fighter.display_name} reads the gaps. "
                f"+{bonus} {weakest_self} applied before battle starts."
            )
            fighter.ability_used["Split Focus"] = True

    log.append("---PLAY_BY_PLAY_START---")

    # Track if it's an upset (lower total stats wins)
    a_total = fighter_a.VLT + fighter_a.INS + fighter_a.SPK
    b_total = fighter_b.VLT + fighter_b.INS + fighter_b.SPK
    a_is_underdog = a_total < b_total

    # ── Three rounds ──
    for round_num in range(1, ROUNDS + 1):
        round_msg = []
        round_msg.append(f"🥊 **Round {round_num}** — {random.choice(ROUND_OPENERS)}")

        # Reset per-round interception flags before abilities are evaluated
        fighter_a.ability_blocked_this_round = {}
        fighter_b.ability_blocked_this_round = {}

        # Try to trigger abilities (both fighters) — a fighter may have up to 2
        # abilities now, so each is checked and resolved independently: Null gets
        # a separate roll against each one, and Scorch can retaliate per-ability.
        for attacker, defender in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
            for ability in list(attacker.abilities):
                if not ability or not isinstance(ability, dict):
                    continue
                ability_name = ability.get("name", "")

                # ── Null: intercept BEFORE ability applies ──
                null_cancelled = False
                if not attacker.ability_used.get(ability_name, False):
                    trigger = ability.get("trigger_round")
                    chance = ability.get("chance", 0)
                    # Check if ability would fire this round
                    would_fire = (
                        trigger == round_num or
                        (trigger == "random" and not attacker.ability_used.get(ability_name, False)) or
                        (trigger == "weighted_1_2" and round_num == _resolve_abduction_round(attacker)) or
                        (trigger == "every" and not attacker.ability_blocked_this_round.get(ability_name, False)) or
                        (trigger == "passive" and not attacker.ability_used.get(ability_name, False)) or
                        (trigger == "random_per_round" and random.random() < chance) or
                        (trigger == "chance_once" and round_num == _resolve_chance_once(attacker, ability_name, chance)) or
                        (trigger == "vs_nine_lives" and round_num == 1 and _has_nine_lives(defender)) or
                        (trigger == "rounds_2_3" and round_num in (2, 3)) or
                        (trigger == "when_hurt" and _primal_rage_amount(attacker) > 0)
                    )
                    if would_fire and defender.spark_type == "null" and defender.spark_tier > 0 and not defender.spark_triggered:
                        cancel_chance = {1: 0.50, 2: 0.75, 3: 1.0}[defender.spark_tier]
                        if random.random() < cancel_chance:
                            spk_bonus = 15 if defender.spark_tier == 3 else 0
                            if spk_bonus:
                                defender.SPK = min(100, defender.SPK + spk_bonus)
                            defender.spark_triggered = True
                            if trigger not in REPEATING_TRIGGERS:
                                attacker.ability_used[ability_name] = True  # Mark used but don't apply effect (repeating abilities stay eligible for future rounds)
                            attacker.ability_blocked_this_round[ability_name] = True  # Also gate passive side-effects handled outside apply_ability() (e.g. Pack Hunt)
                            msg = f"\U0001f311 **NULL** intercepts! {defender.display_name}'s companion cancels {attacker.display_name}'s ability before it fires!"
                            if spk_bonus:
                                msg += f" {defender.display_name} absorbs the energy. SPK +{spk_bonus}."
                            round_msg.append(msg)
                            null_cancelled = True

                if not null_cancelled:
                    ability_triggered, ability_msg = apply_ability(attacker, defender, round_num, ability)
                    if ability_triggered and ability_msg:
                        round_msg.append(ability_msg)

                    # ── Scorch: fires after opponent ability confirmed used ──
                    if ability_triggered and defender.spark_type == "scorch" and defender.spark_tier > 0 and not defender.spark_triggered:
                        t = defender.spark_tier
                        debuff = {1: 10, 2: 15, 3: 20}[t]
                        spk_debuff = 10 if t == 3 else 0
                        attacker.VLT = max(10, attacker.VLT - debuff)
                        if spk_debuff:
                            attacker.SPK = max(10, attacker.SPK - spk_debuff)
                        defender.spark_triggered = True
                        msg = f"\U0001f525 **SCORCH** retaliates \u2014 {attacker.display_name} paid a price for that ability. VLT -{debuff}"
                        if spk_debuff:
                            msg += f", SPK -{spk_debuff}"
                        round_msg.append(msg + " for the rest of the battle.")

        # ── Echolocation pre-strike: if fighter_b is Bat and won this round's
        # first-strike roll, resolve its hit now so a KO can skip fighter_a's turn. ──
        bat_pre_strike_dmg = 0
        if (any(isinstance(a, dict) and a.get("name") == "Echolocation" for a in fighter_b.abilities)
                and fighter_b.bat_first_strike and fighter_a.hp > 0):
            bat_pre_strike_dmg, bat_pre_crit, _ = calculate_damage(fighter_b, fighter_a, round_num)
            fighter_a.hp -= bat_pre_strike_dmg
            crit_note = " — critical!" if bat_pre_crit else ""
            round_msg.append(f"  🦇 **{fighter_b.display_name}** strikes first out of the dark — {bat_pre_strike_dmg} damage{crit_note}!")
            fighter_b.bat_first_strike = False  # consumed for this round

        # Track whether fighter_a was already dead BEFORE its own attack this round
        # (i.e. specifically from Bat's pre-strike above) — this is the only case
        # where fighter_a's attack line should be suppressed. If fighter_a instead
        # dies from fighter_b's hit later in this same round, that's normal combat
        # and fighter_a's own attack (already resolved) still gets its message.
        fighter_a_denied_attack = fighter_a.hp <= 0

        # ── Fighter A attacks Fighter B ──
        # Shield checked first — it should always fully block, no matter what
        # state the attacker is in (skip_next_attack shouldn't let a hit sneak
        # through underneath it).
        if fighter_a_denied_attack:
            dmg_a, crit_a = 0, False   # Fighter A was knocked out by Bat's first strike — no counterattack
        elif fighter_a.no_attack_this_round:
            fighter_a.no_attack_this_round = False
            dmg_a, crit_a = 0, False
        elif fighter_a.opponent_attack_fails:
            fighter_a.opponent_attack_fails = False
            round_msg.append(f"  🍌 **SLIP UP!** {fighter_a.display_name}'s attack fails completely — 0 damage.")
            dmg_a, crit_a = 0, False
        elif fighter_b.shield_active:
            fighter_b.shield_active = False
            if fighter_a.skip_next_attack:
                fighter_a.skip_next_attack = False  # still consumed — the attempt happened, just got blocked
            round_msg.append(f"  😇 **{fighter_b.display_name}**'s Divine Shield absorbs the hit — 0 damage!")
            dmg_a, crit_a = 0, False
        elif fighter_b.dodge_active:
            fighter_b.dodge_active = False
            round_msg.append(f"  👀 **{fighter_b.display_name}**'s Third Eye sees it coming — dodges completely!")
            dmg_a, crit_a = 0, False
        elif fighter_a.skip_next_attack:
            fighter_a.skip_next_attack = False
            dmg_a, crit_a, _ = calculate_damage(fighter_a, fighter_b, round_num)
            dmg_a = int(dmg_a * 0.40)
            round_msg.append(f"  👑 **{fighter_a.display_name}** swings weakly under the decree — {dmg_a} damage.")
            crit_a = False
        else:
            if fighter_a.temp_vlt_bonus:
                fighter_a.VLT += fighter_a.temp_vlt_bonus
            if fighter_a.crit_multiplier_override is not None:
                original_mult = fighter_a.crit_multiplier
                fighter_a.crit_multiplier = fighter_a.crit_multiplier_override
            dmg_a, crit_a, _ = calculate_damage(fighter_a, fighter_b, round_num)
            if fighter_a.temp_vlt_bonus:
                fighter_a.VLT -= fighter_a.temp_vlt_bonus
                fighter_a.temp_vlt_bonus = 0
            if fighter_a.crit_multiplier_override is not None:
                fighter_a.crit_multiplier = original_mult
                fighter_a.crit_multiplier_override = None
            if fighter_b.damage_reduction_pct:
                dmg_a = int(dmg_a * (1 - fighter_b.damage_reduction_pct))
                round_msg.append(f"  🐻 **{fighter_b.display_name}**'s Mini Beardown halves the blow!")
                fighter_b.damage_reduction_pct = 0.0
            dmg_a, spark_msg_a = apply_spark(fighter_a, fighter_b, crit_a, dmg_a, round_num)
            if spark_msg_a:
                round_msg.append(spark_msg_a)

        # Iron Shell: one-time full absorb, only if fighter_b has the combo
        if fighter_a_denied_attack:
            pass   # Fighter A was knocked out by Bat's pre-strike BEFORE its own attack this round — no attack happened, no message needed
        elif fighter_b.combo == "Iron Shell" and not fighter_b.iron_shell_used and fighter_b.hp <= dmg_a:
            dmg_a = 0
            fighter_b.iron_shell_used = True
            round_msg.append(f"  🛡️ {fighter_b.display_name}'s Iron Shell absorbs everything — survives on 1 HP!")
            fighter_b.hp = 1
        else:
            if crit_a:
                round_msg.append(f"  {random.choice(CRIT_LINES)}! **{fighter_a.display_name}** — {dmg_a} damage!")
                # Sweet Spot: heal on crit
                if getattr(fighter_a, 'sweet_spot_active', False):
                    fighter_a.hp = min(STARTING_HP, fighter_a.hp + 5)
                    fighter_a.sweet_spot_active = False
                    round_msg.append(f"  🍬 **SWEET SPOT** — {fighter_a.display_name} heals 5 HP from the crit!")
            elif dmg_a > fighter_a.VLT * 0.8:
                round_msg.append(f"  **{fighter_a.display_name}** {random.choice(NORMAL_HIT)} — {dmg_a} damage.")
            else:
                round_msg.append(f"  **{fighter_a.display_name}** {random.choice(WEAK_HIT)} — {dmg_a} damage.")
            fighter_b.hp -= dmg_a
            _announce_primal_rage(fighter_a, fighter_b, dmg_a, round_msg)

            # Feeding Frenzy — bonus scales with how much HP fighter_b has already lost
            if any(isinstance(a, dict) and a.get("name") == "Feeding Frenzy" for a in fighter_a.abilities) and fighter_b.hp > 0 and not fighter_a.ability_blocked_this_round.get("Feeding Frenzy", False):
                missing_pct = 1 - (fighter_b.hp / STARTING_HP)
                frenzy_bonus = int(dmg_a * missing_pct)
                if frenzy_bonus > 0:
                    fighter_b.hp = max(0, fighter_b.hp - frenzy_bonus)
                    round_msg.append(f"  🦈 **FEEDING FRENZY!** {fighter_a.display_name} smells blood — {frenzy_bonus} bonus damage!")
                    _try_scorch_retaliation(fighter_a, fighter_b, round_msg)

            # Pack Hunt — VLT rises every round the fight continues (unless Null cancelled it this round)
            if any(isinstance(a, dict) and a.get("name") == "Pack Hunt" for a in fighter_a.abilities) and fighter_b.hp > 0 and not fighter_a.ability_blocked_this_round.get("Pack Hunt", False):
                fighter_a.pack_hunt_stacks += 1
                gain = 10
                fighter_a.VLT = min(100, fighter_a.VLT + gain)
                round_msg.append(f"  🐺 **PACK HUNT** — {fighter_a.display_name}'s VLT rises by {gain}. The longer this goes, the worse it gets.")
                _try_scorch_retaliation(fighter_a, fighter_b, round_msg)

            # Patience — round 2 payoff, guaranteed crit (set up in round 1, fires here)
            if fighter_a.patience_guard and not fighter_a.guaranteed_crit_next:
                fighter_a.guaranteed_crit_next = True
                fighter_a.patience_guard = False
                round_msg.append(f"  🐸 **PATIENCE pays off!** {fighter_a.display_name}'s crit is guaranteed this round.")

        # ── Fighter B attacks Fighter A ──
        # If fighter_a is Bat and won this round's first-strike roll, and fighter_b
        # was already dropped to 0 by fighter_a's attack above, fighter_b doesn't
        # get a counterattack — Bat's speed denied it entirely.
        fighter_a_has_echolocation = any(isinstance(a, dict) and a.get("name") == "Echolocation" for a in fighter_a.abilities)
        bat_a_denied_b = (
            fighter_a_has_echolocation
            and fighter_a.bat_first_strike and fighter_b.hp <= 0
        )
        if fighter_a.bat_first_strike and fighter_a_has_echolocation:
            fighter_a.bat_first_strike = False  # consumed for this round regardless of outcome

        if bat_a_denied_b:
            dmg_b, crit_b = 0, False
            round_msg.append(f"  🦇 **{fighter_a.display_name}** was too fast — {fighter_b.display_name} never got the chance to swing back!")
        elif fighter_b.no_attack_this_round:
            fighter_b.no_attack_this_round = False
            dmg_b, crit_b = 0, False
        elif fighter_b.opponent_attack_fails:
            fighter_b.opponent_attack_fails = False
            round_msg.append(f"  🍌 **SLIP UP!** {fighter_b.display_name}'s attack fails completely — 0 damage.")
            dmg_b, crit_b = 0, False
        elif fighter_a.shield_active:
            fighter_a.shield_active = False
            if fighter_b.skip_next_attack:
                fighter_b.skip_next_attack = False  # still consumed — the attempt happened, just got blocked
            round_msg.append(f"  😇 **{fighter_a.display_name}**'s Divine Shield absorbs the hit — 0 damage!")
            dmg_b, crit_b = 0, False
        elif fighter_a.dodge_active:
            fighter_a.dodge_active = False
            round_msg.append(f"  👀 **{fighter_a.display_name}**'s Third Eye sees it coming — dodges completely!")
            dmg_b, crit_b = 0, False
        elif fighter_b.skip_next_attack:
            fighter_b.skip_next_attack = False
            dmg_b, crit_b, _ = calculate_damage(fighter_b, fighter_a, round_num)
            dmg_b = int(dmg_b * 0.40)
            round_msg.append(f"  👑 **{fighter_b.display_name}** swings weakly under the decree — {dmg_b} damage.")
            crit_b = False
        else:
            if fighter_b.temp_vlt_bonus:
                fighter_b.VLT += fighter_b.temp_vlt_bonus
            if fighter_b.crit_multiplier_override is not None:
                original_mult_b = fighter_b.crit_multiplier
                fighter_b.crit_multiplier = fighter_b.crit_multiplier_override
            dmg_b, crit_b, _ = calculate_damage(fighter_b, fighter_a, round_num)
            if fighter_b.temp_vlt_bonus:
                fighter_b.VLT -= fighter_b.temp_vlt_bonus
                fighter_b.temp_vlt_bonus = 0
            if fighter_b.crit_multiplier_override is not None:
                fighter_b.crit_multiplier = original_mult_b
                fighter_b.crit_multiplier_override = None
            if fighter_a.damage_reduction_pct:
                dmg_b = int(dmg_b * (1 - fighter_a.damage_reduction_pct))
                round_msg.append(f"  🐻 **{fighter_a.display_name}**'s Mini Beardown halves the blow!")
                fighter_a.damage_reduction_pct = 0.0
            dmg_b, spark_msg_b = apply_spark(fighter_b, fighter_a, crit_b, dmg_b, round_num)
            if spark_msg_b:
                round_msg.append(spark_msg_b)

        # Iron Shell: one-time full absorb, only if fighter_a has the combo
        if bat_a_denied_b:
            pass   # Fighter B was denied its attack by Bat's pre-strike/speed this round — no attack happened, no message needed
        elif fighter_a.combo == "Iron Shell" and not fighter_a.iron_shell_used and fighter_a.hp <= dmg_b:
            dmg_b = 0
            fighter_a.iron_shell_used = True
            round_msg.append(f"  🛡️ {fighter_a.display_name}'s Iron Shell absorbs everything — survives on 1 HP!")
            fighter_a.hp = 1
        else:
            if crit_b:
                round_msg.append(f"  {random.choice(CRIT_LINES)}! **{fighter_b.display_name}** — {dmg_b} damage!")
                # Sweet Spot: heal on crit
                if getattr(fighter_b, 'sweet_spot_active', False):
                    fighter_b.hp = min(STARTING_HP, fighter_b.hp + 5)
                    fighter_b.sweet_spot_active = False
                    round_msg.append(f"  🍬 **SWEET SPOT** — {fighter_b.display_name} heals 5 HP from the crit!")
            elif dmg_b > fighter_b.VLT * 0.8:
                round_msg.append(f"  **{fighter_b.display_name}** {random.choice(NORMAL_HIT)} — {dmg_b} damage.")
            else:
                round_msg.append(f"  **{fighter_b.display_name}** {random.choice(WEAK_HIT)} — {dmg_b} damage.")
            fighter_a.hp -= dmg_b
            _announce_primal_rage(fighter_b, fighter_a, dmg_b, round_msg)

            # Feeding Frenzy — bonus scales with how much HP fighter_a has already lost
            if any(isinstance(a, dict) and a.get("name") == "Feeding Frenzy" for a in fighter_b.abilities) and fighter_a.hp > 0 and not fighter_b.ability_blocked_this_round.get("Feeding Frenzy", False):
                missing_pct = 1 - (fighter_a.hp / STARTING_HP)
                frenzy_bonus = int(dmg_b * missing_pct)
                if frenzy_bonus > 0:
                    fighter_a.hp = max(0, fighter_a.hp - frenzy_bonus)
                    round_msg.append(f"  🦈 **FEEDING FRENZY!** {fighter_b.display_name} smells blood — {frenzy_bonus} bonus damage!")
                    _try_scorch_retaliation(fighter_b, fighter_a, round_msg)

            # Pack Hunt — VLT rises every round the fight continues (unless Null cancelled it this round)
            if any(isinstance(a, dict) and a.get("name") == "Pack Hunt" for a in fighter_b.abilities) and fighter_a.hp > 0 and not fighter_b.ability_blocked_this_round.get("Pack Hunt", False):
                fighter_b.pack_hunt_stacks += 1
                gain = 10
                fighter_b.VLT = min(100, fighter_b.VLT + gain)
                round_msg.append(f"  🐺 **PACK HUNT** — {fighter_b.display_name}'s VLT rises by {gain}. The longer this goes, the worse it gets.")
                _try_scorch_retaliation(fighter_b, fighter_a, round_msg)

            # Patience — round 2 payoff, guaranteed crit (set up in round 1, fires here)
            if fighter_b.patience_guard and not fighter_b.guaranteed_crit_next:
                fighter_b.guaranteed_crit_next = True
                fighter_b.patience_guard = False
                round_msg.append(f"  🐸 **PATIENCE pays off!** {fighter_b.display_name}'s crit is guaranteed this round.")

        # Nine Lives check
        for f in [fighter_a, fighter_b]:
            if f.hp <= 0 and f.survived_zero == True and not hasattr(f, '_nine_lives_used'):
                f._nine_lives_used = True
                if f.nine_lives_blocked:
                    round_msg.append(f"  🌳 **STILL UP THE TREE!** {f.display_name} can't reach its extra life — no save this time!")
                else:
                    f.hp = 1
                    round_msg.append(f"  😼 **NINE LIVES activates!** {f.display_name} survives on 1 HP!")

        # Rot Touch poison drain (rounds 2 and 3 only)
        if round_num >= 2:
            for poisoned, attacker_name in [(fighter_a, fighter_b.display_name), (fighter_b, fighter_a.display_name)]:
                if getattr(poisoned, 'rot_poisoned', False):
                    poisoned.hp = max(0, poisoned.hp - 5)
                    round_msg.append(f"  🧟 **ROT TOUCH** — {poisoned.display_name} takes 5 poison damage!")

        # Venom Bite poison drain (every round, starting round 1)
        for poisoned in [fighter_a, fighter_b]:
            if getattr(poisoned, 'venom_poisoned', False):
                poisoned.hp = max(0, poisoned.hp - 25)
                round_msg.append(f"  🐍 **VENOM BITE** — {poisoned.display_name} takes 25 poison damage!")
            # Also check Nothing Left to Lose combo — double drain
            for poisoned, src in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
                if getattr(poisoned, 'rot_poisoned', False) and src.combo == "💀 Nothing Left to Lose":
                    poisoned.hp = max(0, poisoned.hp - 5)
                    round_msg.append(f"  💀 **NOTHING LEFT TO LOSE** — extra 5 poison from {src.display_name}!")

        # Clamp HP
        fighter_a.hp = max(0, fighter_a.hp)
        fighter_b.hp = max(0, fighter_b.hp)

        # ── Glitch: check HP after damage lands ──
        for glitch_fighter, glitch_opp in [(fighter_a, fighter_b), (fighter_b, fighter_a)]:
            if glitch_fighter.spark_type == "glitch" and glitch_fighter.spark_tier > 0 and not glitch_fighter.spark_triggered:
                t = glitch_fighter.spark_tier
                threshold = {1: 25, 2: 35, 3: 40}[t]
                if glitch_fighter.hp <= threshold or glitch_opp.hp <= threshold:
                    low, high = {1: (0.5, 2.0), 2: (0.4, 2.2), 3: (0.3, 2.5)}[t]
                    glitch_fighter.glitch_roll_range = (low, high)
                    glitch_opp.glitch_roll_range     = (low, high)
                    glitch_fighter.spark_triggered   = True
                    round_msg.append(
                        f"💀 **GLITCH** corrupts the field — {glitch_fighter.display_name}'s companion short-circuits. "
                        f"Damage rolls go wild for remaining rounds!"
                    )

        # HP status
        round_msg.append(f"  HP: **{fighter_a.display_name}** {fighter_a.hp} · **{fighter_b.display_name}** {fighter_b.hp}")

        # Abduction: restore the locked stat now that the round is fully resolved
        for f in (fighter_a, fighter_b):
            if f.locked_stat is not None:
                setattr(f, f.locked_stat, f.locked_stat_value)
                f.locked_stat = None
                f.locked_stat_value = 0

        # Foresight: restore the reduced stat now that round 1 is fully resolved (round-1-only effect)
        for f in (fighter_a, fighter_b):
            if f.foresight_target is not None:
                setattr(f, f.foresight_target, f.foresight_restore_value)
                f.foresight_target = None
                f.foresight_restore_value = 0.0

        round_logs.append("\n".join(round_msg))
        log.extend(round_msg)
        log.append("")

        # Early KO check
        if fighter_a.hp <= 0 or fighter_b.hp <= 0:
            break

    # ── Determine winner ──
    if fighter_a.hp > fighter_b.hp:
        winner, loser = fighter_a, fighter_b
    elif fighter_b.hp > fighter_a.hp:
        winner, loser = fighter_b, fighter_a
    else:
        # Tie — weighted random roll based on total stats
        total_a = fighter_a.VLT + fighter_a.INS + fighter_a.SPK
        total_b = fighter_b.VLT + fighter_b.INS + fighter_b.SPK

        # Jinx: cap opponent's roll pool. Two independent `if`s (not if/elif) —
        # when BOTH fighters have Jinx equipped, each should still shrink the
        # other's pool. They mutate different variables (total_a vs total_b),
        # so there's no conflict in letting both fire in the same tiebreaker.
        if fighter_a.spark_type == "jinx" and fighter_a.spark_tier > 0 and not fighter_a.spark_triggered:
            cap = {1: 0.75, 2: 0.50, 3: 0.30}[fighter_a.spark_tier]
            total_b = max(1, int(total_b * cap))
            fighter_a.spark_triggered = True
            log.append(f"🎲 **JINX** — {fighter_a.display_name}'s companion grins. {fighter_b.display_name}'s roll pool shrinks to {total_b}!")
        if fighter_b.spark_type == "jinx" and fighter_b.spark_tier > 0 and not fighter_b.spark_triggered:
            cap = {1: 0.75, 2: 0.50, 3: 0.30}[fighter_b.spark_tier]
            total_a = max(1, int(total_a * cap))
            fighter_b.spark_triggered = True
            log.append(f"🎲 **JINX** — {fighter_b.display_name}'s companion grins. {fighter_a.display_name}'s roll pool shrinks to {total_a}!")

        roll_a  = random.randint(1, total_a)
        roll_b  = random.randint(1, total_b)
        log.append(
            f"⚡ **TIE — Fate decides!**\n"
            f"  🎲 **{fighter_a.display_name}** rolls **{roll_a}** (out of {total_a})\n"
            f"  🎲 **{fighter_b.display_name}** rolls **{roll_b}** (out of {total_b})"
        )
        if roll_a >= roll_b:
            winner, loser = fighter_a, fighter_b
        else:
            winner, loser = fighter_b, fighter_a

    # ── Result message ──
    is_upset = (winner == fighter_a and a_is_underdog) or (winner == fighter_b and not a_is_underdog)
    log.append(f"🏆 **{winner.display_name} wins!** {random.choice(UPSET_LINES if is_upset else WIN_LINES)}")

    return {
        "winner": winner,
        "loser":  loser,
        "is_upset": is_upset,
        "log": log,
        "log_text": "\n".join(log),
        "fighter_a_final_hp": fighter_a.hp,
        "fighter_b_final_hp": fighter_b.hp,
        "spark_a_triggered": fighter_a.spark_triggered,
        "spark_b_triggered": fighter_b.spark_triggered,
        "spark_a_asset_id":  fighter_a.spark_asset_id,
        "spark_b_asset_id":  fighter_b.spark_asset_id,
    }


# ─────────────────────────────────────────────
# Quick test
# ─────────────────────────────────────────────
if __name__ == "__main__":
    # Simulate a battle with two test fighters
    a = Fighter(asset_id=340, name="Zappy #340", unit_name="ZAPP0340",
                VLT=55, INS=48, SPK=62,
                ability={"name": "See-Through", "desc": "Reads opponent dominant stat", "trigger_round": "passive"})
    b = Fighter(asset_id=1002, name="Zappy #241", unit_name="ZAPP0241",
                VLT=72, INS=65, SPK=45,
                combo="⚡ Storm Caller")

    result = resolve_battle(a, b)
    print(result["log_text"])
    print(f"\nWinner: {result['winner'].display_name}")
    print(f"Upset: {result['is_upset']}")
