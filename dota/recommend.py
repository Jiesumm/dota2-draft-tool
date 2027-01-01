"""Rank items for one hero in one draft.

Three things are kept apart: the measured win effect, how much more often pros buy the
item into this draft, and hand-written counter reasons. Only the order inside a stage
mixes the first two.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from functools import cache

from . import gamedata, net, patches, ranked, stats, stratz, talent_effects

TITLES = {"early": "Early game", "mid": "Mid game", "late": "Late game"}
PER_STAGE = 12

# The order inside a stage is win effect in points + DRAFT_WEIGHT * log(draft lift).
# Measured on held-out matches: the win effect separates good buys from bad ones and the
# draft lift does not, but weights up to 1 cost nothing. So 1 is a judgement: the largest
# weight that is free, because a pick should react to the enemy draft.
DRAFT_WEIGHT = 1.0
ALLY_SHARE = 0.5               # measured: ally lifts predict purchases about half as well
ONE_HERO_CAP = math.log(2)     # judgement: no single hero may dominate the draft lift
MIN_DRAFT_RATE = 0.05          # measured: 5% did as well as 10% and shows more options
MIN_BUYS = 10
ENOUGH_BUYS, COMMON_RATE = 30, 0.10  # judgement: with fewer buys the item must be common
MIN_ROLE_GAMES = 30


class NotReady(Exception):
    """There is no model yet."""


# --- Score ----------------------------------------------------------------

@dataclass(slots=True)
class Pick:
    key: str
    row: stats.Row
    effect: float          # win effect as a share, not in points
    error: float           # its standard error
    draft_rate: float
    pull: float            # log of the draft lift, each hero capped
    score: float = field(init=False)

    def __post_init__(self):
        self.score = 100 * self.effect + DRAFT_WEIGHT * self.pull


def _lift(model: dict, side: str, key: str, hero: int) -> tuple[float, int, float] | None:
    """How much more often pros buy the item with this hero in the game: (ratio, seen, expected)."""
    cell = model["lifts"][side].get(key, {}).get(str(hero))
    if not cell:
        return None
    seen, expected = cell
    return (seen + stats.LIFT_PRIOR) / (expected + stats.LIFT_PRIOR), seen, expected


def rank(model: dict, hero: int, role: str, allies: list[int], enemies: list[int]) -> list[Pick]:
    """Every item with purchases on this hero in this role, best first."""
    entry = model["heroes"].get(str(hero))
    if not entry:
        return []
    picks = []
    for key, values in entry["rows"][role].items():
        row = stats.Row(*values)
        logs = [share * math.log(found[0])
                for side, others, share in (("enemy", enemies, 1), ("ally", allies, ALLY_SHARE))
                for other in others if (found := _lift(model, side, key, other))]
        draft_rate = stats.sigmoid(stats.logit(row.rate) + sum(logs))
        effect, error = entry["effects"][key]
        pull = sum(max(-ONE_HERO_CAP, min(ONE_HERO_CAP, value)) for value in logs)
        picks.append(Pick(key, row, effect, error, draft_rate, pull))
    return sorted(picks, key=lambda pick: -pick.score)


def shown(model: dict, hero: int, picks: list[Pick]) -> list[Pick]:
    """Drop components, wards and dust, and items too rare on this hero to judge by data."""
    steps = set(model["heroes"].get(str(hero), {}).get("steps", ()))
    return [pick for pick in picks
            if pick.key not in steps and pick.draft_rate >= MIN_DRAFT_RATE
            and pick.row.buys >= (MIN_BUYS if pick.row.rate >= COMMON_RATE else ENOUGH_BUYS)
            and _counters().get(pick.key, {}).get("category") != "consumable"]


def _components_first(model: dict, picks: list[Pick]) -> list[Pick]:
    """Put a listed component (Blink Dagger) ahead of what it turns into (Swift Blink)."""
    waiting = {pick.key: pick for pick in picks}
    ordered = []

    def place(key: str) -> None:
        pick = waiting.pop(key, None)
        if pick:
            for part in model["items"][key]["parts"]:
                place(part)
            ordered.append(pick)

    for pick in picks:
        place(pick.key)
    return ordered


# --- Six items to build ---------------------------------------------------

BUILD_SIZE = 6
# Measured on matches the build had not seen: the best-ranked items that at least 10% of pros
# buy did 0.7 points better per item than their gold lead predicted, with 25% it was 0.3, and
# what pros buy most did 0.1. Rarer items did 0.8, but they only fit some games.
BUILD_RATE = 0.10
MAX_EARLY = 2                  # judgement: more early items would not stay in six slots
NO_SLOT = {"aghanims_shard", "moon_shard", "infused_raindrop"}  # they are used up


def _made_of(model: dict, key: str) -> set[str]:
    return {key}.union(*(_made_of(model, part) for part in model["items"][key]["parts"]))


def _build(model: dict, listed: dict[str, list[Pick]]) -> list[dict]:
    """Six listed items that fit together, in the order pros buy them."""
    made_of = {pick.key: _made_of(model, pick.key) for picks in listed.values() for pick in picks}
    early = {pick.key for pick in listed["early"]}
    boots = {key for key, parts in made_of.items()
             if any(_counters().get(part, {}).get("category") == "boots" for part in parts)}
    pool = sorted((pick for picks in listed.values() for pick in picks if pick.key not in NO_SLOT),
                  key=lambda pick: -pick.score)
    common = _components_first(model, [pick for pick in pool if pick.draft_rate >= BUILD_RATE])
    rare = sorted((pick for pick in pool if pick.draft_rate < BUILD_RATE), key=lambda pick: -pick.draft_rate)
    chosen = []

    def add(pick: Pick, any_time: bool = False) -> None:
        keys = {other.key for other in chosen}
        if (len(chosen) < BUILD_SIZE and not (pick.key in boots and keys & boots)
                and not any(pick.key in made_of[key] or key in made_of[pick.key] for key in keys)
                and (any_time or pick.key not in early or len(keys & early) < MAX_EARLY)):
            chosen.append(pick)

    for pick in [pick for pick in common + rare if pick.key in boots][:1]:
        add(pick, any_time=True)
    for pick in common + rare:
        add(pick)
    for pick in common + rare:
        add(pick, any_time=True)
    return [{"id": gamedata.item_by_key(pick.key)["id"],
             "upgrades": [gamedata.item_by_key(other.key)["id"] for other in common
                          if other is not pick and pick.key in made_of[other.key]]}
            for pick in sorted(chosen, key=lambda pick: pick.row.minute)]


# --- Counter reasons ------------------------------------------------------

REASONS_PATCH = "7.42"  # raise it after checking hero_traits.json and item_counters.json by hand
# Their worth differs per hero and the traits file only has generic entries for them.
NO_REASONS = {"ultimate_scepter", "aghanims_shard"}
# Wording for traits that come from hero stats and not from one ability.
TRAIT_WORDS = {"high_armor": "high armor", "high_hp_tank": "large health pool",
               "squishy": "low durability"}
STRONG = 3
SUPPORT_BUDGET = 5000  # supports rarely afford more, unless pros show otherwise in the main list
MAX_SITUATIONAL = 6
MIN_SITUATIONAL_RATE = 0.005  # judgement: pros who buy it less often than this avoid it here


@cache
def _counters() -> dict:
    return stats.load_data("item_counters.json")


@cache
def _traits() -> dict:
    return stats.load_data("hero_traits.json")


@cache
def _rarity() -> dict[str, float]:
    """Rare traits weigh more: half of all heroes have magic burst, few turn invisible."""
    heroes_with = {}
    for hero in _traits().values():
        for tag in {trait["tag"] for trait in hero["tags"]}:
            heroes_with[tag] = heroes_with.get(tag, 0) + 1
    return {tag: math.log(len(_traits()) / count) for tag, count in heroes_with.items()}


def _strong_traits(hero: int) -> list[dict]:
    """Traits that matter without Aghanim's upgrades."""
    return [trait for trait in _traits().get(str(hero), {}).get("tags", [])
            if trait["strength"] >= 2 and trait["confidence"] != "low" and not trait.get("requires")]


@dataclass(slots=True)
class Match:
    """One item property that meets one trait of a hero."""
    value: float
    hero: int
    trait: dict
    reason: str

    def sentence(self, opening: str) -> str:
        source = self.trait["ability_name"] or TRAIT_WORDS.get(
            self.trait["tag"], self.trait["tag"].replace("_", " "))
        return f"{opening} {_hero_name(self.hero)}'s {source}: {self.reason}"


def _matches(properties: list[dict], heroes: list[int]) -> list[Match]:
    """The best match per hero, strongest first."""
    best = {}
    for hero in heroes:
        for trait in _strong_traits(hero):
            for entry in properties:
                if entry["tag"] != trait["tag"] or entry["weight"] < 2:
                    continue
                value = entry["weight"] * trait["strength"] * _rarity()[trait["tag"]]
                if hero not in best or value > best[hero].value:
                    best[hero] = Match(value, hero, trait, entry["reason"])
    return sorted(best.values(), key=lambda match: -match.value)


def _reasons(model: dict, key: str, hero: int, allies: list[int], enemies: list[int]) -> list[dict]:
    def reason(match: Match, kind: str, opening: str) -> dict:
        return {"text": match.sentence(opening), "kind": kind, "hero_id": match.hero,
                "hero_name": _hero_name(match.hero), "ability": match.trait["ability_name"]}

    found = []
    entry = _counters().get(key)
    if entry and key not in NO_REASONS:
        found += [reason(match, "counter", "Against") for match in _matches(entry["answers"], enemies)[:3]]
        for targets, heroes, opening in (("self", [hero], "Suits"), ("ally", allies, "Helps")):
            fitting = [s for s in entry["synergy"] if s["applies_to"] in (targets, "either")]
            found += [reason(match, "synergy", opening) for match in _matches(fitting, heroes)[:1]]
    for ally in allies:
        lift = _lift(model, "ally", key, ally)
        if lift and lift[0] >= 1.25:
            found.append({"text": f"Pros buy it {lift[0]:.1f} times as often with {_hero_name(ally)} "
                                  "on the team.", "kind": "synergy", "hero_id": ally,
                          "hero_name": _hero_name(ally), "ability": None})
    return found


# --- Situational items ----------------------------------------------------

def _main_roles(model: dict, hero: int, role: str) -> set[str]:
    """Which buyer types fit: the chosen role, or what pros play the hero as."""
    if role != "any":
        return {role}
    games = model["heroes"].get(str(hero), {}).get("games")
    if not games or not games["any"][0]:
        listed = _traits().get(str(hero), {}).get("roles", [])
        return {"support"} if "Support" in listed else {"core"}
    share = games["core"][0] / games["any"][0]
    return {"core"} if share >= 0.7 else {"support"} if share <= 0.3 else {"core", "support"}


def _suits(entry: dict, hero: dict, roles: set[str]) -> bool:
    buyers = entry["buyers"]
    attack = hero["attack"] or _traits().get(str(hero["id"]), {}).get("attack_type")
    if roles == {"support"} and entry["cost"] >= SUPPORT_BUDGET:
        return False
    return (roles & set(buyers["roles"]) != set()
            and buyers["attack"] in ("any", attack)
            and ("any" in buyers["attributes"] or hero["attr"] in buyers["attributes"])
            and hero["id"] not in entry["excluded_hero_ids"])


def _situational(model: dict, hero: dict, role: str, data_role: str, enemies: list[int],
                 ranked: set[str], picks: dict[str, Pick]) -> list[str]:
    """Strong answers to the enemies' standout traits that this hero rarely buys."""
    entry = model["heroes"].get(str(hero["id"]), {"games": {data_role: [0, 0]}, "steps": []})
    roles = _main_roles(model, hero["id"], role)
    games, recent = entry["games"][data_role]

    def suits(key: str) -> bool:
        return (key in model["items"] and key not in ranked and key not in entry["steps"]
                and key not in NO_REASONS and _suits(_counters()[key], hero, roles))

    def tried(key: str) -> bool:
        chances = recent if model["items"][key]["since"] else games
        return chances < 100 or key in picks and picks[key].row.buys >= MIN_SITUATIONAL_RATE * chances

    must_have, scores = [], {}
    for enemy in enemies:
        for trait in _strong_traits(enemy):
            answers = {key: answer["weight"] for key, counter in _counters().items()
                       for answer in counter["answers"]
                       if answer["tag"] == trait["tag"] and answer["weight"] >= STRONG}
            if trait["tag"] == "invisibility":
                must_have += [key for key in ("dust", "ward_sentry", "gem") if key in answers
                              and suits(key) and (key != "gem" or key in picks
                                                  and picks[key].draft_rate >= MIN_DRAFT_RATE)]
                continue
            if ranked & set(answers):
                continue  # the main list already has an answer
            options = []
            for key in answers:
                lift = _lift(model, "enemy", key, enemy)
                # Pros with enough chances who do not buy it more often here disagree.
                if suits(key) and tried(key) and not (lift and lift[2] >= 20 and lift[0] < 1.1):
                    options.append((lift[0] if lift else 1.0, key))
            if options:
                key = max(options)[1]
                value = trait["strength"] * _rarity()[trait["tag"]]
                scores[key] = max(scores.get(key, 0), value)
    others = sorted(scores, key=lambda key: -scores[key])
    return list(dict.fromkeys(must_have + others))[:MAX_SITUATIONAL]


# --- Neutral items --------------------------------------------------------

def _neutrals(model: dict, hero: dict, role: str) -> dict | None:
    """What pros take on this hero, best first. Not every artifact is offered, so all are listed."""
    data = model["neutrals"]
    found = data and data["heroes"].get(str(hero["id"]), {}).get(role)
    if not found:
        return None

    def ranked_list(keys: list[str], shares: list[int]) -> list[dict]:
        rows = [(share, gamedata.item_by_key(key)) for key, share in zip(keys, shares)]
        return [{"item": {name: item[name] for name in ("id", "key", "name", "icon")}, "pct": share}
                for share, item in sorted(rows, key=lambda row: -row[0]) if item]

    return {"games": found["games"], "patch": model["patches"][0], "offered": data["offered"], "tiers": [{
        "tier": tier["tier"], "from": tier["from"],
        "artifacts": ranked_list(tier["artifacts"], found["artifacts"][place]),
        "enchantments": ranked_list(tier["enchantments"][hero["attr"] or "all"], found["enchantments"][place])}
        for place, tier in enumerate(data["tiers"])]}


# --- Talents --------------------------------------------------------------

# Judgement: how much better a talent must fit to be picked against what pros usually take. Players
# who did that for the draft did not win more, so the more pros disagree, the clearer it must be.
TALENT_CLEAR = 5.0
TALENT_DOUBT = 0.2     # more for each percent below half that pros take it
TALENT_RARE = 20       # a talent fewer pros take (in percent) is never picked
TALENT_ALLY = 0.5      # pros lean the way the rules about enemies say, but not those about allies
TALENT_REASONS = 3


@cache
def _usual_fit(effects: tuple[str, ...], side: str) -> float:
    """What the talent is worth against (or with) an average hero."""
    everyone = [int(hero) for hero in _traits()]
    return sum(match.value for match in _matches(talent_effects.properties(effects, side), everyone)) / len(everyone)


def _talent_fit(effects: list[str], allies: list[int], enemies: list[int]) -> tuple[float, list[dict]]:
    """How much better a talent fits this draft than an average one, and why."""
    total, found = 0.0, []
    for side, others, share, kind, opening in (("answers", enemies, 1, "counter", "Against"),
                                               ("helps", allies, TALENT_ALLY, "synergy", "Helps")):
        matches = _matches(talent_effects.properties(effects, side), others)
        total += share * (sum(match.value for match in matches) - len(others) * _usual_fit(tuple(effects), side))
        found += [(share * match.value, {"text": match.sentence(opening), "kind": kind, "hero_id": match.hero,
                                         "hero_name": _hero_name(match.hero), "ability": match.trait["ability_name"]})
                  for match in matches]
    return total, [reason for _, reason in sorted(found, key=lambda entry: -entry[0])[:TALENT_REASONS]]


def _talents(model: dict, hero: dict, role: str, allies: list[int], enemies: list[int]) -> dict | None:
    """The talent of each level for this draft: the usual one, unless the other clearly fits better.

    "by" is "draft" when the picked talent works against or with heroes in this draft.
    """
    found = model["talents"].get(str(hero["id"]))
    if not found:
        return None
    levels = []
    for n, ((left, right), effects) in enumerate(zip(found["names"], found["effects"])):
        usual = found["roles"][role]["left"][n]
        (fit_left, why_left), (fit_right, why_right) = (_talent_fit(side, allies, enemies) for side in effects)
        better = fit_left - fit_right
        share, why = (usual, why_left) if better > 0 else (100 - usual, why_right)
        clear = (abs(better) >= TALENT_CLEAR + TALENT_DOUBT * max(0, 50 - share)
                 and share >= TALENT_RARE and bool(why))
        lean = better if clear or usual == 50 and why else usual - 50
        reasons = why_left if lean > 0 else why_right if lean < 0 else []
        levels.append({
            "level": 10 + 5 * n, "choices": found["choices"][n],
            "left": {"name": left, "pct": usual}, "right": {"name": right, "pct": 100 - usual},
            "pick": "left" if lean > 0 else "right" if lean < 0 else None,
            "by": "draft" if reasons else "usual", "reasons": reasons})
    return {"games": found["roles"][role]["games"], "patch": model["patches"][0], "previous": model["patches"][1],
            "levels": levels}


# --- Output ---------------------------------------------------------------

_verdicts_kept: tuple[float, dict[int, list[dict]]] = (0.0, {})


def _verdicts() -> dict[int, list[dict]]:
    """What the active patches did to each item, newest first. Kept for ten minutes."""
    global _verdicts_kept
    until, found = _verdicts_kept
    if time.time() >= until:
        found = {}
        for version in reversed(patches.patch_list()["active"]):
            for entity in patches.patch(version)["items"]:
                if entity["kind"] == "item":
                    found.setdefault(entity["id"], []).append(
                        {"version": version, "verdict": entity["verdict"]})
        _verdicts_kept = (time.time() + 10 * net.MINUTE, found)
    return found


def _hero_name(hero: int) -> str:
    found = gamedata.hero(hero)
    return found["name"] if found else f"hero {hero}"


def _confidence(model: dict, pick: Pick | None, hero: dict) -> tuple[str, str]:
    current = model["patches"][0]
    if pick is None:
        return "low", f"Pros have almost never bought it on {hero['name']}, so there is no data to rank it by."
    row, low, high = pick.row, pick.effect - 1.96 * pick.error, pick.effect + 1.96 * pick.error
    clear = low > 0 or high < 0
    notes = [f"Bought in {row.buys:,} {hero['name']} games, {row.buys_current:,} of them on {current}."]
    if model["items"][pick.key]["since"]:
        notes.append(f"New or reworked in {current}, so older games do not count.")
    if clear:
        notes.append(f"Teams won {'more' if low > 0 else 'less'} often than their gold lead predicted, "
                     "and the interval excludes zero.")
    else:
        notes.append("The interval includes zero, so this could be no better than average.")
    if row.buys < 50 or row.buys_current < 5:
        return "low", " ".join(notes)
    if clear and row.buys >= 200 and row.buys_current >= 20:
        return "high", " ".join(notes)
    return "medium", " ".join(notes)


def _rec(model: dict, key: str, place: int, pick: Pick | None, hero: dict, allies: list[int],
         enemies: list[int], verdicts: dict) -> dict:
    item = gamedata.item_by_key(key)
    totals = model["items"][key]
    drivers = [(lift, enemy) for enemy in enemies if (lift := _lift(model, "enemy", key, enemy))
               and lift[0] >= 1.15 and lift[1] - lift[2] >= 2 * math.sqrt(lift[2])]
    confidence, note = _confidence(model, pick, hero)
    return {
        "item": {name: item[name] for name in ("id", "key", "name", "icon", "cost")},
        "rank": place,
        "effect": pick and {
            "pts": round(100 * pick.effect, 1),
            "lo": round(100 * (pick.effect - 1.96 * pick.error), 1),
            "hi": round(100 * (pick.effect + 1.96 * pick.error), 1),
            "games": totals["buys"], "games_current": totals["buys_current"],
            "hero_games": pick.row.buys},
        "raw_win_pct": (round(100 * pick.row.wins / pick.row.buys, 1)
                        if pick and pick.row.buys >= MIN_BUYS else None),
        "buy": pick and {
            "hero_pct": round(100 * pick.row.rate, 1), "draft_pct": round(100 * pick.draft_rate, 1),
            "lift": round(pick.draft_rate / pick.row.rate, 2) if pick.row.rate else 1.0},
        "median_minute": pick and max(0, pick.row.minute),
        "drivers": [{"hero_id": enemy, "hero_name": _hero_name(enemy), "lift": round(lift[0], 2),
                     "games": lift[1]} for lift, enemy in sorted(drivers, reverse=True)],
        "reasons": _reasons(model, key, hero["id"], allies, enemies),
        "patch_changes": verdicts.get(item["id"], []),
        "confidence": confidence, "confidence_note": note,
    }


def _check_draft(hero: int, allies: list[int], enemies: list[int]) -> None:
    known = {h["id"] for h in gamedata.heroes()}
    drafted = [hero, *allies, *enemies]
    for id in drafted:
        if id not in known:
            raise ValueError(f"There is no hero with id {id}.")
    if len(allies) > 4:
        raise ValueError("A team has at most 4 allies besides your hero.")
    if len(enemies) > 5:
        raise ValueError("There are at most 5 enemies.")
    if len(set(drafted)) != len(drafted):
        twice = next(id for id in drafted if drafted.count(id) > 1)
        raise ValueError(f"{_hero_name(twice)} is in the draft twice.")


def recommend(hero: int, allies: list[int], enemies: list[int], role: str = "any") -> dict:
    if role not in stats.ROLES:
        raise ValueError("The role must be any, core or support.")
    _check_draft(hero, allies, enemies)
    model = stats.model()
    if model is None:
        raise NotReady("There is no match data yet.")
    me, status = gamedata.hero(hero), stats.status()
    current, notes = model["patches"][0], []
    games = model["heroes"].get(str(hero), {}).get("games", {name: [0, 0] for name in stats.ROLES})
    used_role = role
    if role != "any" and games[role][0] < MIN_ROLE_GAMES:
        used_role = "any"
        if games["any"][0]:
            notes.append(f"Pros played {me['name']} as {role} in only {games[role][0]} games, "
                         "so games in every role are used.")
    total, recent = games[used_role]
    if not total:
        notes.append(f"There are no professional games with {me['name']} in the data, "
                     "so items cannot be ranked.")
    elif recent < 50:
        notes.append(f"Only {recent} {me['name']} games are from {current}, "
                     "so most of the evidence is from the patch before.")
    notes.append("The win effect compares similar games and does not prove the item caused the wins. "
                 "Items bought under pressure, such as Black King Bar, can look worse than they are.")
    notes.append("Counter reasons are written by hand from ability and item texts. They are not measured."
                 + (f" They were written for {REASONS_PATCH}, so some may be wrong in {current}."
                    if current != REASONS_PATCH else ""))
    try:
        verdicts = _verdicts()
    except net.FetchError:
        verdicts = {}
        notes.append("Patch changes per item could not be loaded.")

    everything = rank(model, hero, used_role, allies, enemies)
    picks = {pick.key: pick for pick in everything}
    chosen = shown(model, hero, everything)
    stages, listed = [], {}
    for key, start, end in stats.STAGES:
        inside = [pick for pick in chosen if stats.stage_of(pick.row.minute) == key]
        inside = _components_first(model, inside)
        usual = max(inside, key=lambda pick: pick.draft_rate, default=None)
        places = [(place, pick) for place, pick in enumerate(inside, 1) if place <= PER_STAGE or pick is usual]
        listed[key] = [pick for _, pick in places]
        stages.append({"key": key, "title": TITLES[key], "from_min": start, "to_min": end, "items": [
            _rec(model, pick.key, place, pick, me, allies, enemies, verdicts) for place, pick in places],
            "most_bought": usual and gamedata.item_by_key(usual.key)["id"]})
    extra = _situational(model, me, role, used_role, enemies, {pick.key for pick in chosen}, picks)
    return {
        "hero": me, "allies": [gamedata.hero(id) for id in allies],
        "enemies": [gamedata.hero(id) for id in enemies], "role": role,
        "data": {"patches": model["patches"], "matches": model["matches"], "hero_games": total,
                 "hero_games_current": recent, "through": model["through"],
                 "stale": status["stale"], "notes": notes},
        "stages": stages, "build": _build(model, listed), "talents": _talents(model, me, used_role, allies, enemies),
        "neutrals": _neutrals(model, me, used_role),
        "situational": [_rec(model, key, place, picks.get(key), me, allies, enemies, verdicts)
                        for place, key in enumerate(extra, 1)],
    }


# --- Draft chance ---------------------------------------------------------

# Newest 1.5 million public matches, about a day; only ranked All Pick is used.
PUBLIC_SQL = """
WITH p AS (
 SELECT match_id, radiant_win, start_time, game_mode, lobby_type, radiant_team, dire_team
 FROM public_matches ORDER BY match_id DESC LIMIT 1500000
), me AS (
 SELECT p.*, ({hero} = ANY(radiant_team)) AS rad FROM p
 WHERE game_mode=22 AND lobby_type=7 AND ({hero} = ANY(radiant_team) OR {hero} = ANY(dire_team))
)
SELECT o.h AS other, o.side, count(*) AS g, sum((me.rad = me.radiant_win)::int) AS w,
 min(me.start_time) AS oldest, max(me.start_time) AS newest
FROM me CROSS JOIN LATERAL (
 SELECT unnest(CASE WHEN me.rad THEN me.dire_team ELSE me.radiant_team END) AS h, 'enemy' AS side
 UNION ALL
 SELECT unnest(CASE WHEN me.rad THEN me.radiant_team ELSE me.dire_team END), 'ally') AS o
GROUP BY 1,2 ORDER BY g DESC"""
MIN_PUBLIC_GAMES = 200


def _pair_shifts(cells: dict, base: float) -> tuple[dict, float]:
    """Shrunken log-odds shift and its variance for every other hero, plus the spread."""
    raw = {}
    for other, (games, wins) in cells.items():
        chance = (wins + 0.5) / (games + 1)
        raw[other] = (stats.logit(chance) - base, 1 / (games * chance * (1 - chance)))
    total = sum(1 / noise for _, noise in raw.values())
    spread = sum((shift ** 2 - noise) / noise for shift, noise in raw.values()) / total if raw else 0
    spread = max(spread, 0.0004)
    return {other: (shift * spread / (spread + noise), spread * noise / (spread + noise))
            for other, (shift, noise) in raw.items()}, spread


def _public_matchups(hero: int) -> dict:
    """The same shape as ranked.matchups(), from OpenDota: every rank, about one day."""
    fetched = stats.explorer(PUBLIC_SQL.format(hero=int(hero)), net.DAY, attempts=1)
    sides, rows = {"ally": {}, "enemy": {}}, fetched.data["rows"]
    for row in rows:
        if row["other"] and int(row["other"]) != hero and int(row["g"]):
            sides[row["side"]][int(row["other"])] = (int(row["g"]), int(row["w"]))
    games, wins = (round(sum(cell[i] for cell in sides["enemy"].values()) / 5) for i in (0, 1))
    days = [time.strftime("%Y-%m-%d", time.gmtime(pick(int(row[name]) for row in rows)))
            for pick, name in ((min, "oldest"), (max, "newest"))] if rows else []
    return {"games": games, "wins": wins, "sides": sides, "days": days, "mixed": False,
            "fetched_at": fetched.fetched_at, "stale": fetched.stale}


def draft_chance(hero: int, allies: list[int], enemies: list[int], rank: str = "all") -> dict:
    """The hero's ranked win rate with these allies against these enemies.

    STRATZ knows the rank and covers weeks, but needs a token. Without a usable answer from
    it, a day of OpenDota's public games at every rank has to do, and the note says so.
    """
    _check_draft(hero, allies, enemies)
    if rank not in ranked.RANKS:
        raise ValueError("Unknown rank.")
    rank_name, found, note = ranked.RANKS[rank][0], None, None
    if ranked.status()["ready"]:
        try:
            found, source = ranked.matchups(hero, rank), "STRATZ"
            if found["games"] < MIN_PUBLIC_GAMES:
                note = f"Only {found['games']} recent {rank_name} games were found, so this is for all ranks."
                found = None
        except (stratz.TokenError, net.FetchError) as exc:
            note = f"STRATZ gave no numbers, so this is for all ranks. {exc}"
    if found is None:
        rank_name, source = ranked.RANKS["all"][0], "OpenDota, public ranked All Pick"
        try:
            found = _public_matchups(hero)
        except net.FetchError as exc:
            return {"unavailable": f"Public win rates could not be loaded ({exc})."}
    if found["games"] < MIN_PUBLIC_GAMES:
        return {"unavailable": f"Only {found['games']} recent ranked games with {_hero_name(hero)} were found."}
    return _combine(allies, enemies, found) | {
        "rank_name": rank_name, "note": note,
        "source": f"{source}, {rank_name}, {found['days'][0]} to {found['days'][1]}",
        "fetched_at": found["fetched_at"], "stale": found["stale"]}


def _combine(allies: list[int], enemies: list[int], found: dict) -> dict:
    """Each pair shifts the hero's own win rate on the log-odds scale.

    Shifts are shrunk and added up, so the interval covers sampling error but not special
    three-hero combinations.
    """
    games, wins, sides = found["games"], found["wins"], found["sides"]
    base = stats.logit(wins / games)
    total, variance, pairs = base, 1 / (games * (wins / games) * (1 - wins / games)), []
    for side, others in (("ally", allies), ("enemy", enemies)):
        shifts, spread = _pair_shifts(sides[side], base)
        for other in others:
            shift, uncertain = shifts.get(other, (0.0, spread))
            total += shift
            variance += uncertain
            pairs.append({"hero_id": other, "side": side,
                          "win_pct": round(100 * stats.sigmoid(base + shift), 1),
                          "games": sides[side].get(other, (0, 0))[0]})
    margin = 1.96 * math.sqrt(variance)
    return {
        "win_pct": round(100 * stats.sigmoid(total), 1),
        "lo": round(100 * stats.sigmoid(total - margin), 1),
        "hi": round(100 * stats.sigmoid(total + margin), 1),
        "games": games, "pairs": pairs,
    }