"""Hero, item and ability lookups by id.

Valve's lists give ids, names, attributes and neutral tiers. Costs, attack types
and roles are not in them and come from odota/dotaconstants; when that source is
down those fields are None and everything else still works.
"""

from __future__ import annotations

import re
import threading
import time

from . import net

VALVE = "https://www.dota2.com/datafeed/{}?language=english"
CONSTANTS = "https://raw.githubusercontent.com/odota/dotaconstants/master/build/{}.json"
IMAGES = "https://cdn.cloudflare.steamstatic.com/apps/dota2/images/dota_react"

ATTRIBUTES = {0: "str", 1: "agi", 2: "int", 3: "all"}
SPIRIT_BEAR_ID = 1961
# The bear has its own entry in patch notes but is missing from Valve's hero list.
SPIRIT_BEAR = {
    "id": SPIRIT_BEAR_ID, "key": "spirit_bear", "name": "Spirit Bear",
    "icon": f"{IMAGES}/heroes/spirit_bear.png",
    "icon_small": f"{IMAGES}/abilities/lone_druid_spirit_bear.png",
    "attr": "all", "attack": "melee", "roles": None,
}

# Parsed tables are kept in memory so a lookup does not reread the disk cache.
KEEP = 10 * net.MINUTE
KEEP_FAILURE = net.MINUTE
_tables: dict[str, tuple[float, dict | net.FetchError]] = {}
_build_lock = threading.RLock()


def _table(name: str, build) -> dict:
    with _build_lock:
        until, table = _tables.get(name, (0.0, None))
        if time.time() >= until:
            try:
                table, keep = build(), KEEP
            except net.FetchError as exc:
                table, keep = exc, KEEP_FAILURE  # do not retry for every single lookup
            _tables[name] = (time.time() + keep, table)
    if isinstance(table, net.FetchError):
        raise table
    return table


def _valve_rows(endpoint: str, field: str) -> list[dict]:
    def rows(data):
        try:
            found = data["result"]["data"][field]
        except (KeyError, TypeError):
            found = None
        if not found:
            raise ValueError(f"no {field} in the response")
        return found

    return rows(net.fetch_json(VALVE.format(endpoint), net.DAY, validate=rows).data)


def _constants(name: str) -> dict:
    def check(data):
        if not isinstance(data, dict) or not data:
            raise ValueError("not an object")

    try:
        return net.fetch_json(CONSTANTS.format(name), net.DAY, timeout=10, retries=0,
                              validate=check).data
    except net.FetchError:
        return {}


def _title(key: str) -> str:
    return key.replace("_", " ").strip().title()


def _build_heroes() -> dict[int, dict]:
    extra = _constants("heroes")
    heroes = {SPIRIT_BEAR_ID: SPIRIT_BEAR}
    for row in _valve_rows("herolist", "heroes"):
        key = row["name"].removeprefix("npc_dota_hero_")
        more = extra.get(str(row["id"]), {})
        heroes[row["id"]] = {
            "id": row["id"],
            "key": key,
            "name": row.get("name_loc") or _title(key),
            "icon": f"{IMAGES}/heroes/{key}.png",
            "icon_small": f"{IMAGES}/heroes/icons/{key}.png",
            "attr": ATTRIBUTES.get(row.get("primary_attr")),
            "attack": (more.get("attack_type") or "").lower() or None,
            "roles": more.get("roles"),
        }
    return heroes


def _build_items() -> dict[int, dict]:
    extra = _constants("items")
    rows = _valve_rows("itemlist", "itemabilities")
    names = {row["name"].removeprefix("item_"): row.get("name_loc") for row in rows}
    items = {}
    for row in rows:
        key = row["name"].removeprefix("item_")
        is_recipe = key.startswith("recipe_")
        name = names[key]
        if not name and is_recipe:
            made = key.removeprefix("recipe_")
            name = f"{names.get(made) or _title(made)} Recipe"
        tier = row.get("neutral_item_tier", -1)
        items[row["id"]] = {
            "id": row["id"],
            "key": key,
            "name": name or _title(key),
            "icon": f"{IMAGES}/items/{'recipe' if is_recipe else key}.png",
            "cost": extra.get(key, {}).get("cost"),
            "neutral_tier": tier + 1 if tier >= 0 else None,
            "is_recipe": is_recipe,
        }
    return items


def _build_abilities() -> dict[int, dict]:
    abilities = {}
    for row in _valve_rows("abilitylist", "itemabilities"):
        key = row["name"]
        talent = key.startswith("special_bonus_")
        # Talent names carry unfilled values such as "+{s:value} Gold".
        name = re.sub(r"\{s:[^}]*\}", "?", row.get("name_loc") or "")
        abilities[row["id"]] = {
            "id": row["id"],
            "key": key,
            "name": name or _title(key),
            "icon": f"{IMAGES}/icons/talents.svg" if talent else f"{IMAGES}/abilities/{key}.png",
        }
    return abilities


def hero(id: int) -> dict | None:
    return _table("heroes", _build_heroes).get(id)


def heroes() -> list[dict]:
    """Every real hero, by name. The Spirit Bear is left out."""
    table = _table("heroes", _build_heroes)
    return sorted((h for h in table.values() if h["id"] != SPIRIT_BEAR_ID),
                  key=lambda h: h["name"].lower())


def item(id: int) -> dict | None:
    return _table("items", _build_items).get(id)


def items() -> list[dict]:
    return sorted(_table("items", _build_items).values(), key=lambda i: i["name"].lower())


def item_by_key(key: str) -> dict | None:
    def build():
        return {i["key"]: i for i in _table("items", _build_items).values()}

    return _table("item_keys", build).get(key.removeprefix("item_"))


def ability(id: int) -> dict | None:
    return _table("abilities", _build_abilities).get(id)
