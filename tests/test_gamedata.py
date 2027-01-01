"""Offline tests for dota.gamedata, on trimmed copies of the real lists."""

import json
import re
import unittest
from pathlib import Path
from unittest import mock

from dota import gamedata, net

FIXTURES = Path(__file__).parent / "fixtures" / "patches"
FETCHED_AT = 1_798_000_000.0


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeFeed:
    """Stands in for net.fetch_json: answers from fixtures and records each call."""

    def __init__(self, **replies):
        self.replies = replies  # file stem to data, or to None for a failing source
        self.ttls = {}
        self.stale = False

    def name_of(self, url: str) -> str:
        if version := re.search(r"/patchnotes\?version=([^&]+)", url):
            return f"patchnotes_{version[1]}"
        stem = re.search(r"/(\w+)(\.json|\?)", url)[1]
        return f"constants_{stem}" if "dotaconstants" in url else stem

    def __call__(self, url, ttl, *, validate=None, **options):
        name = self.name_of(url)
        self.ttls[name] = ttl
        data = self.replies[name] if name in self.replies else None
        if name not in self.replies and (FIXTURES / f"{name}.json").exists():
            data = fixture(f"{name}.json")
        try:
            if data is None:
                raise ValueError("source is down")
            if validate:
                validate(data)
        except ValueError as exc:
            raise net.FetchError(str(exc)) from exc
        return net.Fetched(data, FETCHED_AT, self.stale, "timed out" if self.stale else None)


def install(test: unittest.TestCase, **replies) -> FakeFeed:
    """Replace the network for one test, with empty in-memory tables."""
    feed = FakeFeed(**replies)
    for patcher in (mock.patch.object(net, "fetch_json", feed),
                    mock.patch.object(gamedata, "_tables", {})):
        patcher.start()
        test.addCleanup(patcher.stop)
    return feed


class Heroes(unittest.TestCase):
    def test_hero_fields(self):
        install(self)
        hero = gamedata.hero(1)
        self.assertEqual((hero["key"], hero["name"], hero["attr"], hero["attack"]),
                         ("antimage", "Anti-Mage", "agi", "melee"))
        self.assertTrue(hero["icon"].endswith("/heroes/antimage.png"))
        self.assertTrue(hero["icon_small"].endswith("/heroes/icons/antimage.png"))
        self.assertIn("Carry", hero["roles"])

    def test_spirit_bear_resolves_but_is_not_listed(self):
        install(self)
        self.assertEqual(gamedata.hero(1961)["name"], "Spirit Bear")
        self.assertNotIn(1961, [h["id"] for h in gamedata.heroes()])

    def test_list_is_sorted_by_name(self):
        install(self)
        names = [h["name"].lower() for h in gamedata.heroes()]
        self.assertEqual(names, sorted(names))
        self.assertIn("bex & bogg", names)

    def test_unknown_id(self):
        install(self)
        self.assertIsNone(gamedata.hero(9999))


class Items(unittest.TestCase):
    def test_item_fields(self):
        install(self)
        blink = gamedata.item(1)
        self.assertEqual((blink["key"], blink["name"], blink["cost"], blink["neutral_tier"], blink["is_recipe"]),
                         ("blink", "Blink Dagger", 2250, None, False))
        self.assertTrue(blink["icon"].endswith("/items/blink.png"))

    def test_neutral_tier_counts_from_one(self):
        install(self)
        self.assertEqual(gamedata.item_by_key("chipped_vest")["neutral_tier"], 1)

    def test_recipe_gets_a_name_and_the_shared_icon(self):
        install(self)
        recipe = gamedata.item_by_key("item_recipe_bloodslinger")
        self.assertEqual((recipe["name"], recipe["is_recipe"]), ("Bloodslinger Recipe", True))
        self.assertTrue(recipe["icon"].endswith("/items/recipe.png"))

    def test_free_item_costs_zero_and_unknown_cost_is_none(self):
        install(self)
        self.assertEqual(gamedata.item_by_key("ward_observer")["cost"], 0)
        self.assertIsNone(gamedata.item_by_key("recipe_dagon_2")["cost"])

    def test_unknown_item(self):
        install(self)
        self.assertIsNone(gamedata.item(1234567))
        self.assertIsNone(gamedata.item_by_key("nope"))


class Abilities(unittest.TestCase):
    def test_ability_and_talent(self):
        install(self)
        self.assertEqual(gamedata.ability(5003)["name"], "Mana Break")
        self.assertTrue(gamedata.ability(5003)["icon"].endswith("/abilities/antimage_mana_break.png"))
        self.assertEqual(gamedata.ability(303)["name"], "-?s Dual Breath Cooldown")
        self.assertTrue(gamedata.ability(303)["icon"].endswith("/icons/talents.svg"))


class Talents(unittest.TestCase):
    def reply(self, count=8):
        def talent(n, text, values=()):
            return {"id": n, "name": f"special_bonus_{n}", "name_loc": text, "special_values": list(values)}
        talents = [talent(1, "+{s:bonus_Damage}% Spear Damage"), talent(2, "+{s:value} Mana Regen", [{"name": "value", "values_float": [1.5]}]),
                   talent(3, "-{s:bonus_cooldown}s Cooldown"), talent(4, "+{s:bonus_lost} Speed")] + [talent(n, f"Talent {n}") for n in (5, 6, 7, 8)]
        spear = {"special_values": [{"name": "damage", "bonuses": [{"name": "special_bonus_1", "value": 100}]},
                                    {"name": "cooldown", "bonuses": [{"name": "special_bonus_3", "value": -2.0}]},
                                    {"name": "range"}]}
        return {"result": {"data": {"heroes": [{"talents": talents[:count], "abilities": [spear]}]}}}

    def test_numbers_are_filled_in_and_left_comes_first(self):
        install(self, herodata=self.reply(), constants_abilities={"special_bonus_4": {"dname": "+25 Speed"}})
        found = gamedata.talents()
        self.assertEqual(set(found), {hero["id"] for hero in gamedata.heroes()})
        self.assertEqual([[talent["name"] for talent in pair] for pair in found[1]], [
            ["+1.5 Mana Regen", "+100% Spear Damage"], ["+25 Speed", "-2s Cooldown"], ["Talent 6", "Talent 5"], ["Talent 8", "Talent 7"]])
        self.assertEqual(found[1][0][0]["id"], 2)

    def test_an_unknown_number_stays_visible_and_odd_trees_are_left_out(self):
        install(self, herodata=self.reply(), constants_abilities=None)
        self.assertEqual(gamedata.talents()[1][1][0]["name"], "+? Speed")
        install(self, herodata=self.reply(7))
        self.assertEqual(gamedata.talents(), {})
        install(self, herodata=None)
        self.assertEqual(gamedata.talents(), {})


class FailingSources(unittest.TestCase):
    def test_lookups_work_without_the_second_source(self):
        install(self, constants_items=None, constants_heroes=None)
        self.assertEqual(gamedata.item(1)["name"], "Blink Dagger")
        self.assertIsNone(gamedata.item(1)["cost"])
        self.assertEqual(gamedata.hero(1)["attr"], "agi")
        self.assertIsNone(gamedata.hero(1)["attack"])
        self.assertIsNone(gamedata.hero(1)["roles"])

    def test_empty_list_is_rejected(self):
        install(self, herolist={"result": {"data": {"heroes": []}, "status": 1}})
        with self.assertRaises(net.FetchError):
            gamedata.hero(1)

    def test_null_body_is_rejected(self):
        install(self, itemlist={"result": None})
        with self.assertRaises(net.FetchError):
            gamedata.items()

    def test_failure_is_remembered_for_a_while(self):
        feed = install(self, abilitylist=None)
        for _ in range(2):
            with self.assertRaises(net.FetchError):
                gamedata.ability(5003)
            self.assertEqual("abilitylist" in feed.ttls, _ == 0)
            feed.ttls.clear()


if __name__ == "__main__":
    unittest.main()
