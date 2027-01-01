"""Offline tests for dota.stats: parsing, bias correction, build and failure handling."""

import json
import math
import random
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

from dota import net, stats
from dota.stats import Item, Match, Player

FIXTURES = Path(__file__).parent / "fixtures" / "stats"
PATCHES = {
    "current": "9.02a", "current_major": "9.02", "active": ["9.02", "9.02a"],
    "patches": [{"version": "9.02a", "date": "2026-11-24", "major": "9.02", "is_letter": True},
                {"version": "9.02", "date": "2026-11-18", "major": "9.02", "is_letter": False},
                {"version": "9.01", "date": "2026-03-24", "major": "9.01", "is_letter": False}],
}
RELEASE = stats._timestamp("2026-11-18")


def fixture(name):
    return json.loads((FIXTURES / name).read_text("utf-8"))


def catalog(**changes):
    items = {key: Item(key, cost, parts, True) for key, cost, parts in (
        ("manta", 4550, ["yasha"]), ("yasha", 2000, []), ("skadi", 5900, []),
        ("butterfly", 5000, []), ("satanic", 5050, []), ("bfury", 3900, []))}
    for key, values in changes.items():
        for name, value in values.items():
            setattr(items[key], name, value)
    return items


def simulate(count, current=True, first_id=1, seed=1, edge=None):
    """Games with known truth: Manta wins games, Skadi is only bought by teams that are ahead.

    edge: added log-odds of winning per item bought.
    """
    rng = random.Random(seed)
    edge = {"manta": 0.8} if edge is None else edge
    matches = []
    for number in range(count):
        lead, gold = [0], 0.0
        for _ in range(40):
            gold += rng.gauss(0, 900)
            lead.append(round(gold))
        players, log_odds = [], 0.25 * lead[-1] / 1000
        heroes = rng.sample(range(1, 21), 10)
        for place, hero in enumerate(heroes):
            radiant = place < 5
            side = 1 if radiant else -1
            ahead = side * lead[30] > 2000
            buys = [("bfury", 840)]
            if rng.random() < 0.3:
                buys += [("yasha", 1700), ("manta", 1800)]
                log_odds += side * edge.get("manta", 0)
            if rng.random() < (0.8 if ahead else 0.05):
                buys.append(("skadi", 1810))
            for key in ("butterfly", "satanic"):
                if rng.random() < 0.3:
                    buys.append((key, 1820))
                    log_odds += side * edge.get(key, 0)
            players.append(Player(hero, radiant, place % 5 < 3, buys))
        won = rng.random() < stats.sigmoid(log_odds)
        start = RELEASE + 10 * net.DAY if current else RELEASE - 90 * net.DAY
        matches.append(Match(first_id + number, start, current, won, lead, players))
    return matches


def as_rows(matches):
    """The same matches in the shape OpenDota returns."""
    return [{"m": match.id, "h": player.hero, "r": int(player.radiant), "w": int(match.radiant_win),
             "s": match.start, "n": 20000 if player.core else 9000,
             "b": ",".join(f"{key}:{second}" for key, second in player.buys),
             "a": ",".join(map(str, match.lead)) if place == 0 else None}
            for match in matches for place, player in enumerate(match.players)]


class ParseTest(unittest.TestCase):
    def test_real_page(self):
        matches = stats._parse_matches(fixture("purchases_page.json")["rows"], current=True)
        self.assertEqual(len(matches), 2)
        match = matches[0]
        self.assertEqual((match.id, match.radiant_win, match.lead[:3]), (9096552614, True, [0, 84, 100]))
        self.assertEqual(len(match.players), 10)
        self.assertEqual(sum(p.core for p in match.players if p.radiant), 3)
        self.assertEqual(match.players[0].buys[0], ("bottle", 88))

    def test_incomplete_matches_are_skipped(self):
        rows = fixture("purchases_page.json")["rows"]
        self.assertEqual(len(stats._parse_matches(rows[1:], True)), 1)   # one player missing
        no_curve = [{**row, "a": None} for row in rows]
        self.assertEqual(stats._parse_matches(no_curve, True), [])

    def test_player_without_purchases(self):
        rows = [{**row, "b": None} for row in fixture("purchases_page.json")["rows"]]
        self.assertEqual(stats._parse_matches(rows, True)[0].players[3].buys, [])

    def test_patch_name_is_checked_before_it_reaches_the_query(self):
        with self.assertRaises(stats.BuildError):
            stats._purchases_sql("9.02'; --", 0)


class CatalogTest(unittest.TestCase):
    def catalog(self, items, *notes):
        listing = [{"id": n, "key": key, "name": key, "cost": 1000, "neutral_tier": None, "is_recipe": False}
                   for n, key in enumerate(items)]
        listing.append({"id": 99, "key": "trinket", "name": "", "cost": 0, "neutral_tier": 1, "is_recipe": False})
        by_version = {f"v{n}": {"date": date, "items": [{"key": k, "status": s} for k, s in found.items()]}
                      for n, (date, found) in enumerate(notes)}
        data = net.Fetched(fixture("itemlist.json"), time.time())
        with mock.patch.object(stats.gamedata, "items", return_value=listing), \
                mock.patch.object(stats.patches, "patch", side_effect=by_version.get, create=True), \
                mock.patch.object(net, "fetch_json", return_value=data):
            return stats._catalog(list(by_version))

    def test_parts_levels_and_neutral_items(self):
        items = self.catalog(["manta", "yasha", "dagon", "dagon_2", "travel_boots", "travel_boots_2"])
        self.assertIn("yasha", items["manta"].parts)
        self.assertEqual(items["dagon_2"].base, "dagon")
        self.assertEqual(items["travel_boots_2"].base, "travel_boots_2")  # a goal of its own
        self.assertNotIn("trinket", items)

    def test_status_comes_from_the_newest_active_patch(self):
        items = self.catalog(["manta", "yasha"], ("2026-11-18", {"manta": "removed", "yasha": "reworked"}),
                             ("2026-11-24", {"manta": "returning"}))
        self.assertFalse(items["manta"].removed)
        self.assertEqual(items["manta"].since, stats._timestamp("2026-11-24"))
        self.assertEqual(items["yasha"].since, stats._timestamp("2026-11-18"))

    def test_removed_or_vanished_items_are_no_goals(self):
        old, new = simulate(200, current=False), simulate(100, first_id=1000)
        for match in new:
            for player in match.players:
                player.buys = [buy for buy in player.buys if buy[0] != "satanic"]
        goals = stats._goal_items(catalog(butterfly={"removed": True}), old + new)
        self.assertEqual(goals, {"manta", "yasha", "skadi", "bfury"})
        # Without current matches there is no evidence that something vanished.
        self.assertIn("satanic", stats._goal_items(catalog(), old))

    def test_unknown_item_from_a_new_patch_becomes_a_goal(self):
        items = catalog(skadi={"known": False, "parts": ["orb"], "since": RELEASE},
                        butterfly={"known": False})
        goals = stats._goal_items(items, simulate(60))
        self.assertIn("skadi", goals)
        self.assertNotIn("butterfly", goals)


class ModelTest(unittest.TestCase):
    """A synthetic world where the right answer is known."""

    @classmethod
    def setUpClass(cls):
        cls.matches = simulate(900, current=False) + simulate(300, first_id=5000, seed=2)
        cls.model = stats.fit(cls.matches, catalog())

    def effect(self, model, key):
        """Average over heroes, in percentage points."""
        found = [hero["effects"][key][0] for hero in model["heroes"].values()]
        return 100 * sum(found) / len(found)

    def raw(self, model, key):
        rows = [stats.Row(*hero["rows"]["any"][key]) for hero in model["heroes"].values()]
        return sum(row.wins for row in rows) / sum(row.buys for row in rows)

    def test_planted_effect_beats_the_rich_team_item(self):
        self.assertGreater(self.raw(self.model, "skadi"), self.raw(self.model, "manta") + 0.03)
        manta, skadi, butterfly = (self.effect(self.model, k) for k in ("manta", "skadi", "butterfly"))
        self.assertGreater(manta, 3)
        self.assertGreater(manta, skadi + 4)
        # Effects are relative to other buys of that stage, so items without one share a level.
        self.assertAlmostEqual(skadi, butterfly, delta=1.5)

    def test_win_curve_is_fitted_from_the_data(self):
        curve = stats.fit_win_curve(self.matches)
        self.assertEqual(len(curve), stats.LAST_MINUTE + 1)
        self.assertAlmostEqual(curve[38][1], 0.22, delta=0.06)

    def test_hero_strength_is_recovered(self):
        rng = random.Random(4)
        matches = simulate(600, edge={})
        for match in matches:
            side = next((1 if p.radiant else -1 for p in match.players if p.hero == 7), 0)
            match.radiant_win = rng.random() < stats.sigmoid(1.5 * side)
            match.lead = [0] * 30
        strength = stats._hero_strengths(matches, [(0.0, 0.0)] * (stats.LAST_MINUTE + 1))
        self.assertEqual(max(strength, key=strength.get), 7)
        self.assertGreater(strength[7], 0.5)

    def test_components_are_marked_as_steps(self):
        for hero in self.model["heroes"].values():
            self.assertIn("yasha", hero["steps"])
            self.assertNotIn("manta", hero["steps"])

    def test_reworked_item_ignores_old_samples(self):
        old = simulate(900, current=False, seed=5, edge={"butterfly": 1.0})
        new = simulate(300, first_id=5000, seed=6, edge={})
        kept = stats.fit(old + new, catalog())
        reworked = stats.fit(old + new, catalog(butterfly={"since": RELEASE}))
        self.assertGreater(self.effect(kept, "butterfly"), 3)
        self.assertLess(abs(self.effect(reworked, "butterfly")), 2)
        self.assertEqual(reworked["items"]["butterfly"]["buys"],
                         reworked["items"]["butterfly"]["buys_current"])
        row = stats.Row(*reworked["heroes"][3]["rows"]["any"]["butterfly"])
        self.assertEqual(row.games, row.games_current)

    def test_buy_rate_follows_the_current_patch(self):
        old, new = simulate(400, current=False), simulate(200, first_id=5000, seed=3)
        for match in new:
            for player in match.players:
                player.buys = [buy for buy in player.buys if buy[0] != "manta" or player.hero == 4]
        row = stats.Row(*stats.fit(old + new, catalog())["heroes"][3]["rows"]["any"]["manta"])
        self.assertGreater(row.buys, 30)
        self.assertLess(row.rate, 0.08)

    def test_lift_finds_the_enemy_that_changes_purchases(self):
        rng, matches = random.Random(9), simulate(700)
        for match in matches:
            for player in match.players:
                against = any(o.hero == 11 and o.radiant != player.radiant for o in match.players)
                if against and rng.random() < 0.6:
                    player.buys = [b for b in player.buys if b[0] != "satanic"] + [("satanic", 1820)]
        lifts = stats.fit(matches, catalog())["lifts"]["enemy"]["satanic"]
        ratio = {hero: (seen + 60) / (expected + 60) for hero, (seen, expected) in lifts.items()}
        self.assertEqual(max(ratio, key=ratio.get), 11)
        self.assertGreater(ratio[11], 1.3)

    def test_what_both_teams_do_is_not_a_reaction_to_the_hero(self):
        rng, matches = random.Random(9), simulate(900)
        for match in matches:  # short games with hero 11: nobody gets to a Satanic
            if any(p.hero == 11 for p in match.players):
                for player in match.players:
                    player.buys = [b for b in player.buys if b[0] != "satanic" or rng.random() < 0.3]
        lifts = stats.fit(matches, catalog())["lifts"]
        for side in ("enemy", "ally"):
            seen, expected = lifts[side]["satanic"][11]
            self.assertAlmostEqual((seen + 60) / (expected + 60), 1, delta=0.12)

    def test_only_the_shared_part_of_a_lift_is_removed(self):
        def lift(cell, other):
            return (cell[0] + 60) / (stats._expected_one_sided(cell, other) + 60)
        self.assertAlmostEqual(lift([240, 540], [240, 540]), 1)          # the same on both sides
        self.assertAlmostEqual(lift([240, 40], [60, 60]), 3)             # only one side reacts
        self.assertAlmostEqual(lift([240, 40], [30, 60]), 3)             # the sides react oppositely
        self.assertAlmostEqual(lift([240, 40], [120, 60]), 2)            # half of it is shared
        self.assertAlmostEqual(lift([240, 40], None), 3)
        self.assertGreaterEqual(stats._expected_one_sided([0, 5], [0, 900]), 0)

    def test_role_rows_split_the_games(self):
        games = self.model["heroes"][5]["games"]
        self.assertEqual(games["any"][0], games["core"][0] + games["support"][0])


class NeutralItemTest(unittest.TestCase):
    """Players with known tastes choose from one random artifact per pool."""

    POOLS = {1: [["a1", "a2", "a3"], ["b1", "b2", "b3"]], 2: [["c1", "c2", "c3"], ["d1", "d2", "d3"]]}
    HEROES = [{"id": n, "attr": "str" if n <= 10 else "agi"} for n in range(1, 22)]   # nobody plays hero 21

    def setUp(self):
        items = [{"key": key, "name": key.upper(), "neutral_tier": tier} for tier, pools in self.POOLS.items() for pool in pools for key in pool]
        items.append({"key": "manta", "name": "Manta", "neutral_tier": None})
        for name, value in (("items", items), ("heroes", self.HEROES)):
            patcher = mock.patch.object(stats.gamedata, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def games(self, count=500, leftover=True):
        rng, matches = random.Random(8), simulate(count)
        for match in matches:
            for player in match.players:
                offer = [rng.choice(pool) for pool in self.POOLS[1]]
                # Hero 3 always wants b2, everyone else prefers pool a.
                first = "b2" if player.hero == 3 and "b2" in offer else offer[0]
                second = "d1" if player.core else "c1"
                player.neutrals = [(first, "tough" if player.hero <= 10 else "alert", 300), ("a3", "brawny", 400),
                                   (second + "_broken", "quickened", 1000), ("unknown_thing", "", 1100)]
        if leftover:
            matches[0].players[0].neutrals[0] = ("a1", "from_another_tier", 300)
        return matches

    def share(self, model, hero, role, tier, key):
        place = [t["tier"] for t in model["tiers"]].index(tier)
        return model["heroes"][hero][role]["artifacts"][place][model["tiers"][place]["artifacts"].index(key)]

    def test_share_when_offered(self):
        model = stats.fit_neutrals(self.games(), {"pools": self.POOLS, "from": {1: "0:00"}})
        self.assertEqual((model["offered"], [(t["tier"], t["from"]) for t in model["tiers"]]), (3, [(1, "0:00"), (2, None)]))
        self.assertGreater(self.share(model, 3, "any", 1, "b2"), 65)       # its own games count, blended with similar heroes
        self.assertLess(self.share(model, 4, "any", 1, "b2"), 15)
        self.assertGreater(self.share(model, 4, "any", 1, "a1"), 80)
        self.assertEqual(self.share(model, 4, "core", 2, "d1"), 100)       # more often than a third: capped
        self.assertLess(self.share(model, 4, "support", 2, "d1"), 5)
        self.assertEqual(model["tiers"][0]["enchantments"]["str"], ["tough"])   # the first choice, without leftovers
        self.assertEqual(model["heroes"][21]["any"]["games"], 0)
        self.assertGreater(self.share(model, 21, "any", 1, "a1"), 60)      # similar heroes stand in
        json.dumps(model, allow_nan=False)

    def test_without_pools_it_is_the_plain_share(self):
        model = stats.fit_neutrals(self.games(), {"pools": {}, "from": {}})
        self.assertIsNone(model["offered"])
        self.assertLess(self.share(model, 4, "any", 1, "a1"), 45)
        self.assertIsNone(stats.fit_neutrals(simulate(20), {"pools": {}, "from": {}}))

    def test_rules_come_from_the_newest_notes_that_have_them(self):
        def change(text, *children):
            return {"text": text, "children": [{"text": child} for child in children]}
        def header(name, *changes):
            return {"kind": "header", "name": name, "groups": [{"changes": list(changes)}]}
        notes = {"9.02a": [], "9.02": [header("Global Changes", change("Fewer tiers", "Tier 1 - 0:00", "Tier 2 - 15:00")),
                                       header("Artifact Pools", change("Each tier has pools"), change("Tier 1", "A1, A2s, A3", "B1, B2, B3"))],
                 "9.01": [header("Artifact Pools", change("Tier 1", "A3, B3"))]}
        with mock.patch.object(stats.patches, "patch_list", return_value=PATCHES, create=True), \
                mock.patch.object(stats.patches, "patch", side_effect=lambda v: {"neutral_items": notes[v]}, create=True):
            self.assertEqual(stats.neutral_rules(), {"pools": {1: [["a1", "a2", "a3"], ["b1", "b2", "b3"]]}, "from": {1: "0:00", 2: "15:00"}})

    def test_choices_are_read_from_the_download(self):
        rows = [{**row, "c": None} for row in fixture("purchases_page.json")["rows"]]
        rows[0]["c"] = "kobold_cup:enhancement_alert:900,chipped_vest::200"
        players = stats._parse_matches(rows, True)[0].players
        self.assertEqual(players[0].neutrals, [("chipped_vest", "", 200), ("kobold_cup", "enhancement_alert", 900)])
        self.assertEqual(players[1].neutrals, [])
        self.assertIn("neutral_item_history", stats._purchases_sql("9.02", 0, neutrals=True))
        self.assertNotIn("neutral_item_history", stats._purchases_sql("9.01", 0))


class TalentTest(unittest.TestCase):
    """Two heroes with talents 1-8 and 11-18; the even one of a pair is on the left."""

    TREE = {hero: [[{"id": base + n + 1, "name": f"L{n}", "ability": None, "damage": 0},
                    {"id": base + n, "name": f"R{n}", "ability": "spear", "damage": 2}] for n in (1, 3, 5, 7)]
            for hero, base in ((1, 0), (2, 10))}

    def rows(self, hero, *counts):
        return [{"h": hero, "c": core, "t": talents, "n": n} for core, talents, n in counts]

    def test_shares(self):
        new = self.rows(1, (1, "2,3,6", 90), (1, "1,4", 10), (0, "1", 50), (1, "2,1,4,3", 1), (1, "99", 5))
        found = stats.fit_talents(new, [], self.TREE, set())
        hero = found[1]
        self.assertEqual(hero["names"][0], ["L1", "R1"])
        self.assertEqual(hero["effects"], [[[], []]] * 4)
        self.assertEqual(hero["choices"], [151, 101, 90, 0])      # the second talent of a pair is no choice
        self.assertEqual({role: hero["roles"][role]["games"] for role in stats.ROLES}, {"any": 151, "core": 101, "support": 50})
        self.assertEqual(hero["roles"]["any"]["left"], [60, 14, 95, 50])
        self.assertGreater(hero["roles"]["core"]["left"][0], 85)
        self.assertLess(hero["roles"]["support"]["left"][0], 15)
        self.assertEqual(found[2]["roles"]["any"], {"games": 0, "left": [50, 50, 50, 50]})
        json.dumps(found, allow_nan=False)

    def test_older_games_count_only_for_talents_that_stayed(self):
        old = self.rows(1, (1, "2,4,6", 300), (1, "1,3", 100))
        new = self.rows(1, (1, "1,3,5", 5))
        found = stats.fit_talents(new, old, self.TREE, {(1, 1)})[1]
        self.assertEqual(found["choices"], [405, 5, 5, 0])        # level 20: nobody took talent 5 before, so it is new
        self.assertEqual(found["roles"]["any"]["left"], [50, 33, 33, 50])

    def test_effects_use_what_the_ability_does(self):
        traits = {"1": {"tags": [{"ability": "spear", "tag": "hard_disable"}, {"ability": "other", "tag": "silence"}]}}
        tree = {1: [[{"id": n + 1, "name": "+200 Health", "ability": None, "damage": 0},
                     {"id": n, "name": "-2s Spear Cooldown", "ability": "spear", "damage": 2}] for n in (1, 3, 5, 7)]}
        with mock.patch.object(stats, "load_data", return_value=traits):
            self.assertEqual(stats.fit_talents([], [], tree, set())[1]["effects"][0], [["health"], ["disable"]])

    def test_changed_talents_come_from_all_notes_of_the_patch(self):
        def hero(id, kind, *changes):
            return {"id": id, "groups": [{"kind": kind, "changes": [{"text": text, "children": [{"text": c} for c in children]} for text, *children in changes]}]}
        notes = {"9.02": [hero(1, "talent", ("Level 10 Talent +5 Armor replaced with +6 Armor",), ("Level 25 Talent +2 Spears",)), hero(2, "ability", ("Level 10 damage increased",))],
                 "9.02a": [hero(2, "talent", ("Talents changed", "Level 15 Talent is now better")), hero(3, "talent", ("Talents reworked",))],
                 "9.01": [hero(4, "talent", ("Level 10 Talent changed",))]}
        listing = {"patches": [{"version": v, "major": v[:4]} for v in notes]}
        with mock.patch.object(stats.patches, "patch", side_effect=lambda v: {"heroes": notes[v]}, create=True):
            self.assertEqual(stats.changed_talents(listing, "9.02"), {(1, 0), (1, 3), (2, 1), (3, 0), (3, 1), (3, 2), (3, 3)})


class ExplorerTest(unittest.TestCase):
    def setUp(self):
        self.now, self.slept = 1000.0, []
        for patcher in (
                mock.patch.object(stats, "_slots", deque(maxlen=stats.EXPLORER_CALLS)),
                mock.patch.object(stats, "_is_cached", return_value=False),
                mock.patch.object(stats.time, "monotonic", side_effect=lambda: self.now),
                mock.patch.object(stats.time, "sleep", side_effect=self.sleep)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def answers(self, *answers):
        patcher = mock.patch.object(net, "fetch_json", side_effect=list(answers))
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_a_few_calls_run_at_once_but_never_too_many_a_minute(self):
        self.answers(*[net.Fetched({"rows": []}, 0.0)] * 10)
        times = []
        for _ in range(10):
            stats.explorer("SELECT 1", 60)
            times.append(self.now)
        self.assertEqual(times[0], times[stats.EXPLORER_CALLS - 1])
        for first, later in zip(times, times[stats.EXPLORER_CALLS:]):
            self.assertGreaterEqual(later - first, 60)

    def test_backs_off_and_tries_again(self):
        good = net.Fetched({"rows": [1]}, 0.0)
        fetch = self.answers(net.FetchError("HTTP Error 429: Too Many Requests"),
                             net.Fetched({}, 0.0, stale=True, error="HTTP Error 503"), good)
        self.assertIs(stats.explorer("SELECT 1", 60), good)
        self.assertEqual(fetch.call_count, 3)
        self.assertIn(20, self.slept)
        self.assertIn(40, self.slept)

    def test_a_broken_query_is_not_repeated(self):
        fetch = self.answers(net.FetchError("ValueError: syntax error"))
        with self.assertRaises(net.FetchError):
            stats.explorer("SELEC 1", 60)
        self.assertEqual(fetch.call_count, 1)

    def test_error_bodies_are_rejected(self):
        for body in ({"err": "canceling statement"}, {"rows": None}, None):
            with self.assertRaises(ValueError):
                stats._check_rows(body)


class BuildTest(unittest.TestCase):
    """The whole build with a stand-in for OpenDota."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pages, self.down = {}, False
        self.pages["9.02"] = as_rows(simulate(260, first_id=9000, seed=2))
        self.pages["9.01"] = as_rows(simulate(500, current=False))
        for patcher in (
                mock.patch.object(net, "CACHE_DIR", Path(folder.name)),
                mock.patch.object(stats.patches, "patch_list", return_value=PATCHES, create=True),
                mock.patch.object(stats, "_catalog", side_effect=lambda active: catalog()),
                mock.patch.object(stats, "neutral_rules", return_value={"pools": {}, "from": {}}),
                mock.patch.object(stats.gamedata, "items", return_value=[]), mock.patch.object(stats.gamedata, "heroes", return_value=[]),
                mock.patch.object(stats.gamedata, "talents", return_value=TalentTest.TREE),
                mock.patch.object(stats, "changed_talents", return_value=set()),
                mock.patch.object(stats, "explorer", side_effect=self.explorer),
                mock.patch.object(stats, "PAGE", 300),
                mock.patch.multiple(stats, _model=None, _model_checked=False, _building=False,
                                    _progress=None, _error=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def explorer(self, sql, ttl, attempts=4):
        if self.down:
            raise net.FetchError("api.opendota.com: HTTP Error 503")
        patch = sql.split("mp.patch='")[1].split("'")[0]
        if "ability_upgrades_arr" in sql:
            return net.Fetched({"rows": [{"h": 1, "c": 1, "t": "2,3", "n": 30 if patch == "9.02" else 70}]}, time.time())
        after = int(sql.split("m.match_id > ")[1].split()[0])
        ids = sorted({row["m"] for row in self.pages[patch] if row["m"] > after})[:stats.PAGE]
        return net.Fetched({"rows": [row for row in self.pages[patch] if row["m"] in ids]}, time.time())

    def refresh(self):
        stats.refresh()
        for _ in range(600):
            if stats.status()["state"] != "building":
                return stats.status()
            time.sleep(0.05)
        self.fail("the build did not finish")

    def test_build_save_and_restart(self):
        self.assertEqual(stats.status()["state"], "missing")
        self.assertIsNone(stats.model())
        status = self.refresh()
        self.assertEqual((status["state"], status["error"], status["stale"]), ("ready", None, False))
        self.assertEqual(status["patches"], ["9.02", "9.01"])
        self.assertEqual(status["matches"], {"9.02": 260, "9.01": 500})  # 9.01 needs two pages
        self.assertEqual(status["through"], "2026-11-28")
        self.assertEqual(stats.model()["talents"]["1"]["choices"], [30, 30, 0, 0])
        with mock.patch.multiple(stats, _model=None, _model_checked=False):
            self.assertEqual(stats.status()["matches"], status["matches"])
        self.assertEqual([p.name for p in net.CACHE_DIR.iterdir()], [stats.MODEL_NAME])

    def test_failed_refresh_keeps_the_old_model(self):
        self.refresh()
        before, saved = stats.model(), (net.CACHE_DIR / stats.MODEL_NAME).read_bytes()
        self.down = True
        status = self.refresh()
        self.assertEqual(status["state"], "ready")
        self.assertIn("503", status["error"])
        self.assertIs(stats.model(), before)
        self.assertEqual((net.CACHE_DIR / stats.MODEL_NAME).read_bytes(), saved)
        self.down = False
        self.assertIsNone(self.refresh()["error"])

    def test_first_build_fails(self):
        self.down = True
        status = self.refresh()
        self.assertEqual((status["state"], status["stale"]), ("error", True))
        self.assertIn("503", status["error"])

    def test_too_few_matches(self):
        self.pages["9.01"] = []
        self.assertIn("too few", self.refresh()["error"])

    def test_damaged_or_old_model_file_counts_as_missing(self):
        path = net.CACHE_DIR / stats.MODEL_NAME
        for text in ("{oops", '{"format": 0}', "[]"):
            path.write_text(text, encoding="utf-8")
            with mock.patch.multiple(stats, _model=None, _model_checked=False):
                self.assertEqual(stats.status()["state"], "missing")

    def test_new_patch_or_old_age_makes_the_model_stale(self):
        self.refresh()
        newer = PATCHES | {"active": ["9.02", "9.02a", "9.02b"]}
        with mock.patch.object(stats.patches, "patch_list", return_value=newer, create=True):
            self.assertTrue(stats.status()["stale"])
        with mock.patch.dict(stats.model(), built_at=time.time() - 2 * net.DAY):
            self.assertTrue(stats.status()["stale"])

    def test_pages_no_longer_needed_are_deleted(self):
        self.refresh()
        unused = net.cache_path("https://api.opendota.com/old-page")
        unused.parent.mkdir(parents=True)
        unused.write_text("{}", encoding="utf-8")
        path = net.CACHE_DIR / stats.MODEL_NAME
        saved = json.loads(path.read_text("utf-8"))
        saved["pages"].append("https://api.opendota.com/old-page")
        path.write_text(json.dumps(saved), encoding="utf-8")
        self.refresh()
        self.assertFalse(unused.exists())


class NumbersTest(unittest.TestCase):
    def test_logistic_line_recovers_known_values(self):
        rng = random.Random(8)
        points = []
        for _ in range(4000):
            x, offset = rng.gauss(0, 2), rng.gauss(0, 0.5)
            points.append((offset, x, int(rng.random() < stats.sigmoid(offset + 0.4 + 0.7 * x))))
        c, b = stats._fit_line(points)
        self.assertAlmostEqual(c, 0.4, delta=0.12)
        self.assertAlmostEqual(b, 0.7, delta=0.1)

    def test_one_sided_results_do_not_overflow(self):
        c, _ = stats._fit_line([(0.0, 0.0, 1)] * 50)
        self.assertTrue(math.isfinite(c))
        self.assertEqual(stats.sigmoid(1e9), stats.sigmoid(30))

    def test_stage_borders(self):
        self.assertEqual([stats.stage_of(m) for m in (-1, 14.9, 15, 27.9, 28, 90)],
                         ["early", "early", "mid", "mid", "late", "late"])


if __name__ == "__main__":
    unittest.main()
