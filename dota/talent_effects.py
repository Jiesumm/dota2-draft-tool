"""What each talent does, and which heroes that is good against or good with.

Match data alone cannot answer this. On 7.41 and 7.42 pros took nearly the same talents whatever
the draft was, and what single heroes seemed to change did not carry over to the next patch. So
these rules are written by hand from what talents and abilities do, like the counter reasons of
the items. They read the talent's text, so talents of a new patch are covered as well.

Checked on 235,000 pro choices, with the month taken out: pros lean the way the rules against
enemies say (z = 4.4 before any rule was removed), but only slightly. The rules about allies have
no such support and count half. Winning is another matter: a talent in a draft that suits it won
as often as in other drafts (-0.02 points per 10 points of fit, +-0.18). Rules that pros leaned against were removed: a basic dispel
against slows, silence against burst, more range against initiators, saves for fragile allies.
"""

from __future__ import annotations

import re

# effect: {"answers": {enemy trait: (weight 1-3, reason)}, "helps": {ally trait: (weight, reason)}}
# The traits are those of hero_traits.json. "it" in a reason is the ability named before it.
EFFECTS = {
    "health": {"answers": {
        "magic_burst": (2, "More health to survive it."), "pure_damage": (3, "Nothing blocks it, but more health absorbs it.")}},
    "magic_resist": {"answers": {
        "magic_burst": (3, "You take less damage from it."), "magic_sustained": (3, "You take less damage from it.")}},
    "armor": {"answers": {
        "physical_dps": (3, "Armor lowers the damage."), "multi_attack": (3, "Armor lowers the damage of every hit."),
        "armor_reduction": (2, "Makes up for the lost armor.")}},
    "evasion": {"answers": {
        "physical_dps": (3, "Makes attacks miss."), "multi_attack": (3, "Makes attacks miss.")}},
    "weaken": {"answers": {
        "physical_dps": (3, "Lowers the attack damage."), "multi_attack": (3, "Lowers the damage of every hit.")}},
    "tough": {"answers": {
        "magic_burst": (2, "Absorbs part of the damage."), "physical_dps": (2, "Absorbs part of the damage."),
        "pure_damage": (2, "Absorbs part of the damage.")}},
    "sustain": {"answers": {"magic_sustained": (3, "Heals back damage that comes in slowly.")}},
    "heal_cut": {"answers": {"heavy_healing": (3, "Cuts the healing."), "save_ally": (2, "Makes saves heal less.")}},
    "strong_dispel": {"answers": {
        "hard_disable": (3, "Can remove it."), "single_target_disable": (3, "Can remove it."), "silence": (3, "Can remove it."),
        "root": (3, "Can remove it."), "dispellable_debuffs": (3, "Can remove it."), "slow": (2, "Can remove it.")}},
    "dispel": {"answers": {
        "silence": (3, "Can remove it."), "root": (3, "Can remove it."), "dispellable_debuffs": (3, "Can remove it.")}},
    "slow_resist": {"answers": {"slow": (3, "You are slowed less.")}},
    "status_resist": {"answers": {
        "hard_disable": (3, "It holds you for less time."), "root": (3, "It holds you for less time."),
        "slow": (2, "You are slowed less."), "silence": (2, "It silences you for less time.")}},
    "disable": {"answers": {
        "high_mobility": (3, "Holds the hero before it can get away."), "channeled_ability": (3, "Interrupts it.")},
        "helps": {"aoe_ultimate": (2, "Holds enemies in place for it.")}},
    "silence": {"answers": {
        "high_mobility": (3, "A silenced hero cannot use it to get away."), "mana_dependent": (3, "Stops the spells this hero lives on."),
        "channeled_ability": (3, "Interrupts it.")}},
    "slow": {"answers": {"high_mobility": (2, "Makes it harder to get away.")},
             "helps": {"magic_sustained": (2, "Keeps enemies inside it longer."), "aoe_ultimate": (2, "Keeps enemies inside it longer.")}},
    "area": {"answers": {"illusions": (3, "Hits all the illusions at once."), "summons": (3, "Hits all the summoned units at once.")}},
    "magic_damage": {"answers": {
        "evasion": (3, "Spells do not miss."), "high_armor": (2, "Armor does not stop magic damage.")}},
    "pure_damage": {"answers": {
        "evasion": (3, "Spells do not miss."), "high_armor": (3, "Armor does not stop pure damage."),
        "high_hp_tank": (2, "Nothing blocks pure damage."), "squishy": (2, "More damage finishes this hero sooner.")}},
    "attack": {"answers": {"squishy": (2, "More damage finishes this hero sooner.")}},
    "percent_damage": {"answers": {"high_hp_tank": (3, "Takes a share of all that health.")}},
    "armor_reduction": {"answers": {"high_armor": (3, "Strips the armor."), "high_hp_tank": (2, "Makes this hero easier to bring down.")},
                        "helps": {"physical_dps": (3, "Attacks hit harder."), "multi_attack": (3, "Every hit does more damage.")}},
    "magic_amp": {"answers": {"high_hp_tank": (2, "Makes this hero easier to bring down.")},
                  "helps": {"magic_burst": (3, "It hits harder."), "magic_sustained": (3, "It hits harder.")}},
    "mana": {"answers": {"mana_burn": (3, "Leaves you mana to cast with.")}},
    "mana_drain": {"answers": {"mana_dependent": (3, "Takes the mana this hero lives on.")}},
    "true_sight": {"answers": {"invisibility": (3, "Reveals the hero.")}},
    "true_strike": {"answers": {"evasion": (3, "Attacks cannot miss.")}},
    "pierce": {"answers": {"physical_dps": (2, "Works through Black King Bar.")}},
    "speed": {"answers": {"slow": (2, "Makes up for the slow."), "long_range_initiation": (2, "Makes it easier to dodge.")}},
    "escape": {"answers": {"aoe_ultimate": (2, "Gets you out of it."), "long_range_initiation": (2, "Gets you away from it.")}},
    "save": {"answers": {"single_target_ultimate": (3, "Protects the target."), "single_target_disable": (2, "Protects whoever is caught.")},
             "helps": {"physical_dps": (2, "Keeps this damage dealer alive.")}},
    "units": {"answers": {"single_target_disable": (2, "It stops only one of many."), "single_target_ultimate": (2, "It hits only one of many.")}},
    "team_attack": {"helps": {"physical_dps": (3, "Makes the attacks stronger."), "multi_attack": (3, "Makes the attacks stronger.")}},
}

DISABLES = {"hard_disable", "root", "silence", "single_target_disable", "bkb_piercing_disable"}
UNITS = (r"Illusion|Mirror Image|Conjure Image|Familiar|Wolves|Treant|Eidolon|Skeleton|Spiderling|Zombie|Golem|Brewling|Serpent Ward"
         r"|Ward Attack|Plague Ward|Creeps|Tombstone|revenants|Horror|his summons|her units|Nature's Call|Zealot")
MORE_USE = r"Cooldown|\bRange\b|Distance|\bCD\b|Charges?|Duration|Cast Range|Radius|AoE|\bArea\b|Recharge|Restore Time|Replenish|Required|Rearm"


def _found(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


def effects_of(text: str, traits: set[str], damage: int) -> list[str]:
    """The effects of one talent. traits and damage (1 physical, 2 magic, 4 pure) are those of its ability."""
    found = set()
    own_penalty = _found(r"^-\d.*Reduction$", text)    # "-8% Focus Fire Damage Reduction" adds damage
    more_use = _found(MORE_USE, text)

    if _found(r"Strong Dispel|Debuff Immunity", text):
        found.add("strong_dispel")
    elif _found(r"\bDispels?\b|Self-Dispel", text):
        found.add("dispel")
    if _found(r"Status Resistance", text):
        found.add("status_resist")
    elif _found(r"Slow Resistance|Unslowable", text):
        found.add("slow_resist")

    if _found(r"Magic Resistance Reduction|Increased Magic Damage|Resist Reduction|^-.*Magic Resist\b", text):
        found.add("magic_amp")
    elif _found(r"Magic Resistance", text):
        found.add("magic_resist")
    if _found(r"Armor Reduction|Armor Corruption|Ignores \d+% Armor|^-\d+ .*Armor$|Armor/Resist Reduction|Damage And Armor", text):
        found.add("armor_reduction")
    elif _found(r"\bArmor\b", text) and not _found(r"Living Armor", text):
        found.add("armor")
    if _found(r"Evasion|\bMiss\b|and Blind|Magnetic Field Cooldown", text):
        found.add("evasion")
    if _found(r"(Anchor Smash|Fade Bolt|Attack) Damage Reduction|Reduces Total Attack Damage|Weaponry Slow / Damage Reduction"
              r"|Static Link Damage Steal|Reduced Damage And Armor|Disarm|Attack Speed Slow|Attack/Movement Speed Slow|Attack Slow", text):
        found.add("weaken")
    elif not own_penalty and _found(r"Damage Reduction|Damage Taken in|Damage Resistance|[Bb]arrier|Damage Block|Backtrack Chance|Dispersion"
                                    r"|Damage Threshold|Refraction Instances|Shield Charges|Ghost Shroud Cooldown|Borrowed Time", text):
        found.add("tough")

    if _found(r"(Restoration|Regen|Regeneration) Reduction|Ice Blast Frostbitten", text):
        found.add("heal_cut")
    elif _found(r"\bHeals?\b|Healing|Health Regen|HP Regen|Lifesteal|Health Steal|Regeneration|Dance Regen|Blood Regen|Heal$|Health and Mana Restoration", text):
        found.add("sustain")
    if _found(r"^\+\d+ (Health|Strength|All Attributes)\b(?! Regen)|Bonus Health$", text):
        found.add("health")
    if _found(r"Mana Regen|^\+\d+ (Mana|Intelligence)$|Mana Cost|Manacost|Mana Gain|Mana Restor", text):
        found.add("mana")
    if _found(r"Mana Burn|Mana Drain|Mana Capacity Steal", text):
        found.add("mana_drain")
    if _found(r"True Sight", text):
        found.add("true_sight")
    if _found(r"True Strike", text):
        found.add("true_strike")
    if _found(r"Pierces? (Spell|Magic) Immunity", text):
        found.add("pierce")

    words = r"Stun|Ministun|\bRoots?\b|Leash|\bFear\b|\bHex\b|Silence|\bBash\b|Duel Duration|Break\b"
    if (traits & DISABLES and more_use) or (_found(words, text) and not _found(r"Damage$|DPS$|Root Damage|Bash Damage", text)):
        found.add("silence" if "silence" in traits or _found(r"Silence", text) else "disable")
    if _found(r"\b[Ss]lows?\b", text) and not found & {"slow_resist", "disable"}:
        found.add("slow")

    percent = _found(r"Max(imum)? (HP|Health) (As |Sun Ray |Health )?(Damage|DPS)|(Missing|Max) (HP|Health)( as Damage)?$|Missing Health|Health As Damage|Max Health Damage|Executes", text)
    if percent and not text.startswith("-"):
        found.add("percent_damage")
    hurts = own_penalty or _found(r"Damage|DPS|Explosions|Pulses|Instances|Meteors|Launched", text) and not found & {
        "tough", "weaken", "magic_amp", "armor_reduction", "sustain", "units"}
    attacks = _found(r"^\+?\d+ (Base )?Damage$|Attack Speed|^\+\d+ (Agility|All Attributes)$|Crit|\bBAT\b|Base Attack Time|Attack Damage|Cleave"
                     r"|Attacks?$|Strikes?$|Bonus Damage|Attack Multiplier|Arrow Per Wave|Multishot|(Strike|Marksmanship|Gunslinger|Multicast|grace) [Cc]hance|^-?\+?[\d.]+s Strafe", text)
    if attacks and not found & {"weaken", "slow"}:
        found.add("attack")
        if _found(r"Allies|Allied|Ally|Aura|Bloodlust", text):
            found.add("team_attack")
    elif hurts or (more_use and damage and not found & {"disable", "silence", "slow"}):
        if damage & 2:
            found.add("magic_damage")
        elif damage & 4:
            found.add("pure_damage")
        elif damage & 1 or hurts:
            found.add("magic_damage" if "Spell" in text else "attack")
    if _found(r"Radius|AoE|Area|Bounces?\b|Targets|Additional Target|Cleave|Split Shot|Glaive|Flak|cone|Radial|Multishot|Unlimited", text) and (damage or attacks):
        found.add("area")

    if _found(r"Move(ment)? ?[Ss]peed|Movespeed", text) and "slow" not in found:
        found.add("speed")
    if "high_mobility" in traits and more_use:
        found.add("escape")
    if "save_ally" in traits and more_use:
        found.add("save")
    if _found(UNITS, text):
        found -= {"attack", "health", "area", "magic_damage"}
        found.add("units")
    return sorted(found)


def properties(effects: list[str], side: str) -> list[dict]:
    """The effects in the shape of item properties: side is "answers" or "helps"."""
    return [{"tag": tag, "weight": weight, "reason": reason}
            for effect in effects for tag, (weight, reason) in EFFECTS[effect].get(side, {}).items()]
