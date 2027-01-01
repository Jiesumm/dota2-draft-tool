"""Offline tests for dota.recommend: ranking, reasons, situational items, input, draft chance."""

import json
import math
import time
import unittest
from pathlib import Path
from unittest import mock

from dota import net, recommend, stats, talent_effects
from tests import test_stats as synthetic

FIXTURES = Path(__file__).parent / "fixtures" / "stats"
COUNTERS = stats.load_data("item_counters.json")
TRAITS = stats.load_data("hero_traits.json")
ATTRIBUTES = {"strength": "str", "agility": "agi", "intelligence": "int", "universal": "all"}
HEROES = {int(id): {"id": int(id), "key": hero["internal_name"].removeprefix("npc_dota_hero_"),
                    "name": hero["name"], "icon": "", "icon_small": "",
                    "attr": ATTRIBUTES[hero["primary_attribute"]], "attack": hero["attack_type"]}
          for id, hero in TRAITS.items()}
ID = {hero["name"]: hero["id"] for hero in HEROES.values()}
AM, LINA, CM, RIKI, DOOM, AXE = (ID[name] for name in (
    "Anti-Mage", "Lina", "Crystal Maiden", "Riki", "Doom", "Axe"))
REC_KEYS = {"item", "rank", "effect", "raw_win_pct", "buy", "median_minute", "drivers", "reasons",
            "patch_changes", "confidence", "confidence_note"}


def item_by_key(key):
    entry = COUNTERS[key]
    return {"id": entry["id"], "key": key, "name": entry["name"], "icon": "", "cost": entry["cost"]}


def row(rate=0.5, minute=20, buys=400, recent=60, games=1000, wins=None):
    return [games, 100, buys, recent, buys // 2 if wins is None else wins, rate, minute]


def make_model(rows, effects=None, lifts=None, core=950, steps=(), since=(), hero=AM):
    """A small model for one hero. Items in no row still exist for the situational list."""
    effects = effects or {}
    return {
        "patches": ["9.02", "9.01"], "matches": {"9.02": 100, "9.01": 900}, "through": "2026-11-28",
        "items": {key: {"buys": 5000, "buys_current": 500, "since": 1 if key in since else None,
                        "parts": {"swift_blink": ["blink"]}.get(key, [])}
                  for key in COUNTERS if key != "bfury" or "bfury" in rows},
        "heroes": {str(hero): {
            "games": {"any": [1000, 100], "core": [core, 90], "support": [1000 - core, 10]},
            "rows": {"any": rows, "core": rows, "support": rows},
            "effects": {key: [effects.get(key, 0) / 100, 0.01] for key in rows},
            "steps": list(steps)}},
        "lifts": {"enemy": (lifts or {}).get("enemy", {}), "ally": (lifts or {}).get("ally", {})},
        "neutrals": None, "talents": {},
    }


class RecommendCase(unittest.TestCase):
    def setUp(self):
        self.model, self.verdicts = None, {}
        for patcher in (
                mock.patch.object(recommend.gamedata, "hero", side_effect=HEROES.get),
                mock.patch.object(recommend.gamedata, "heroes", side_effect=lambda: list(HEROES.values())),
                mock.patch.object(recommend.gamedata, "item_by_key", side_effect=item_by_key),
                mock.patch.object(recommend, "_verdicts", side_effect=lambda: self.verdicts),
                mock.patch.object(stats, "model", side_effect=lambda: self.model),
                mock.patch.object(stats, "status", return_value={"stale": False})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_draft(self, hero=AM, allies=(), enemies=(), role="any"):
        return recommend.recommend(hero, list(allies), list(enemies), role)

    def keys(self, result, stage):
        items = result["situational"] if stage == "situational" else next(
            s["items"] for s in result["stages"] if s["key"] == stage)
        return [rec["item"]["key"] for rec in items]


class InputTest(RecommendCase):
    def test_bad_input_gives_a_plain_sentence(self):
        self.model = make_model({})
        for hero, allies, enemies, word in (
                (9999, [], [], "no hero"), (AM, [9999], [], "no hero"), (AM, [AM], [], "twice"),
                (AM, [LINA], [LINA], "twice"), (AM, [1 + n for n in range(1, 6)], [], "4 allies"),
                (AM, [], [2, 3, 4, 5, 6, 7], "5 enemies")):
            with self.subTest(allies=allies, enemies=enemies):
                with self.assertRaisesRegex(ValueError, word):
                    self.run_draft(hero, allies, enemies)
                with self.assertRaisesRegex(ValueError, word):
                    recommend.draft_chance(hero, allies, enemies)
        with self.assertRaisesRegex(ValueError, "role"):
            self.run_draft(role="jungler")

    def test_no_model_yet(self):
        with self.assertRaises(recommend.NotReady):
            self.run_draft()

    def test_partial_drafts_and_shape(self):
        self.model = make_model({"manta": row(), "black_king_bar": row(minute=30)})
        for allies, enemies in (([], []), ([CM], []), ([], [RIKI]), ([CM, AXE, DOOM, LINA], [RIKI])):
            result = self.run_draft(allies=allies, enemies=enemies)
            json.dumps(result)
            self.assertEqual([s["key"] for s in result["stages"]], ["early", "mid", "late"])
            self.assertEqual((result["stages"][0]["from_min"], result["stages"][2]["to_min"]), (0, None))
            self.assertEqual([h["id"] for h in result["enemies"]], enemies)
            for stage in result["stages"]:
                for rec in stage["items"]:
                    self.assertEqual(set(rec), REC_KEYS)
        self.assertEqual(self.run_draft()["stages"][1]["items"][0]["buy"]["lift"], 1.0)

    def test_hero_without_games(self):
        self.model = make_model({"manta": row()})
        result = self.run_draft(hero=LINA, enemies=[RIKI])
        self.assertEqual([s["items"] for s in result["stages"]], [[], [], []])
        self.assertIn("no professional games", " ".join(result["data"]["notes"]))
        self.assertIn("dust", self.keys(result, "situational"))

    def test_rare_role_falls_back_to_all_games(self):
        self.model = make_model({"manta": row()}, core=990)
        result = self.run_draft(role="support")
        self.assertEqual(result["data"]["hero_games"], 1000)
        self.assertIn("only 10 games", " ".join(result["data"]["notes"]))


class RankingTest(RecommendCase):
    def test_order_is_by_win_effect_inside_a_stage(self):
        self.model = make_model(
            {"manta": row(rate=0.9), "blink": row(rate=0.2), "skadi": row(minute=35), "bfury": row(minute=13)},
            {"manta": 0.5, "blink": 1.5, "skadi": 3})
        result = self.run_draft()
        self.assertEqual(self.keys(result, "mid"), ["blink", "manta"])
        self.assertEqual(self.keys(result, "early"), ["bfury"])
        self.assertEqual(self.keys(result, "late"), ["skadi"])
        self.assertEqual([r["rank"] for r in result["stages"][1]["items"]], [1, 2])

    def test_most_bought_item_is_always_listed(self):
        rows = {"manta": row(), "black_king_bar": row(rate=0.9), "blink": row(rate=0.2)}
        self.model = make_model(rows, {"manta": 2, "blink": 1, "black_king_bar": -1})
        with mock.patch.object(recommend, "PER_STAGE", 1):
            early, mid, _ = self.run_draft()["stages"]
        self.assertEqual([(rec["item"]["key"], rec["rank"]) for rec in mid["items"]],
                         [("manta", 1), ("black_king_bar", 3)])
        self.assertEqual(mid["most_bought"], COUNTERS["black_king_bar"]["id"])
        self.assertIsNone(early["most_bought"])

    def test_planted_effect_ranks_above_the_rich_team_item(self):
        matches = synthetic.simulate(900, current=False) + synthetic.simulate(300, first_id=5000, seed=2)
        model = json.loads(json.dumps(stats.fit(matches, synthetic.catalog())))
        first = 0
        for hero in range(1, 21):
            ranked = [pick.key for pick in recommend.rank(model, hero, "any", [], [])]
            first += ranked.index("manta") < ranked.index("skadi")
        self.assertGreaterEqual(first, 19)

    def test_draft_lift_moves_items_but_one_hero_is_capped(self):
        rows = {"manta": row(), "sphere": row(rate=0.2)}
        lifts = {"enemy": {"sphere": {str(DOOM): [900, 100]}}}
        self.model = make_model(rows, {"manta": 0.4, "sphere": 0}, lifts)
        self.assertEqual(self.keys(self.run_draft(), "mid"), ["manta", "sphere"])
        result = self.run_draft(enemies=[DOOM])
        self.assertEqual(self.keys(result, "mid"), ["sphere", "manta"])
        rec = result["stages"][1]["items"][0]
        self.assertEqual((rec["drivers"][0]["hero_name"], rec["drivers"][0]["games"]), ("Doom", 900))
        self.assertGreater(rec["buy"]["lift"], 2)
        self.assertEqual(rec["effect"]["pts"], 0)  # the lift never leaks into the win effect
        self.model = make_model(rows, {"manta": 1.0, "sphere": 0}, lifts)
        self.assertEqual(self.keys(self.run_draft(enemies=[DOOM]), "mid"), ["manta", "sphere"])

    def test_components_rare_items_and_wards_stay_out(self):
        self.model = make_model(
            {"yasha": row(), "manta": row(), "ward_sentry": row(), "dust": row(), "skadi": row(rate=0.02),
             "rapier": row(rate=0.5, buys=9), "satanic": row(rate=0.07, buys=20)}, steps=["yasha"])
        self.assertEqual(self.keys(self.run_draft(), "mid"), ["manta"])

    def test_component_goes_before_its_upgrade(self):
        self.model = make_model({"blink": row(minute=30), "swift_blink": row(minute=40),
                                 "skadi": row(minute=33)}, {"swift_blink": 2, "skadi": 1})
        self.assertEqual(self.keys(self.run_draft(), "late"), ["blink", "swift_blink", "skadi"])

    def test_confidence_says_how_much_data_there_is(self):
        self.model = make_model({"manta": row(buys=412, recent=38), "blink": row(buys=412, recent=38),
                                 "bfury": row(buys=20, recent=2), "starforge": row(buys=30, recent=30)},
                                {"manta": 4}, since=["starforge"])
        found = {rec["item"]["key"]: rec for s in self.run_draft()["stages"] for rec in s["items"]}
        self.assertEqual({key: rec["confidence"] for key, rec in found.items()},
                         {"manta": "high", "blink": "medium", "bfury": "low", "starforge": "low"})
        self.assertIn("412 Anti-Mage games, 38 of them on 9.02", found["manta"]["confidence_note"])
        self.assertIn("includes zero", found["blink"]["confidence_note"])
        self.assertIn("older games do not count", found["starforge"]["confidence_note"])

    def test_patch_changes_are_attached(self):
        self.model = make_model({"manta": row()})
        self.verdicts = {COUNTERS["manta"]["id"]: [{"version": "9.02a", "verdict": "nerf"}]}
        self.assertEqual(self.run_draft()["stages"][1]["items"][0]["patch_changes"],
                         [{"version": "9.02a", "verdict": "nerf"}])

    def test_missing_patch_notes_do_not_break_the_answer(self):
        self.model = make_model({"manta": row()})
        with mock.patch.object(recommend, "_verdicts", side_effect=net.FetchError("down")):
            result = self.run_draft()
        self.assertEqual(self.keys(result, "mid"), ["manta"])
        self.assertIn("could not be loaded", " ".join(result["data"]["notes"]))


class ReasonTest(RecommendCase):
    def reasons(self, key, **draft):
        self.model = make_model({key: row()})
        return self.run_draft(**draft)["stages"][1]["items"][0]["reasons"]

    def test_counter_names_hero_and_ability(self):
        found = self.reasons("sphere", enemies=[DOOM])
        self.assertEqual((found[0]["kind"], found[0]["hero_id"], found[0]["ability"]), ("counter", DOOM, "Doom"))
        self.assertTrue(found[0]["text"].startswith("Against Doom's Doom: "))

    def test_every_reason_matches_a_trait_of_its_hero(self):
        for key in COUNTERS:
            if COUNTERS[key]["category"] == "consumable":
                continue
            for reason in self.reasons(key, allies=[CM, AXE], enemies=[RIKI, DOOM, LINA]):
                abilities = {t["ability_name"] for t in TRAITS[str(reason["hero_id"])]["tags"]}
                self.assertIn(reason["ability"], abilities)

    def test_reasons_from_an_older_patch_are_flagged(self):
        self.model = make_model({"manta": row()})
        self.assertIn("may be wrong in 9.02", " ".join(self.run_draft()["data"]["notes"]))
        with mock.patch.object(recommend, "REASONS_PATCH", "9.02"):
            self.assertNotIn("may be wrong", " ".join(self.run_draft()["data"]["notes"]))

    def test_aghanims_items_get_no_invented_reason(self):
        for key in ("ultimate_scepter", "aghanims_shard"):
            self.assertEqual(self.reasons(key, allies=[AXE], enemies=[RIKI, DOOM, LINA]), [])

    def test_ally_that_raises_the_buy_rate_is_named(self):
        self.model = make_model({"skadi": row()}, lifts={"ally": {"skadi": {str(CM): [300, 100]}}})
        rec = self.run_draft(allies=[CM])["stages"][1]["items"][0]
        self.assertIn("2.2 times as often with Crystal Maiden", rec["reasons"][-1]["text"])
        self.assertEqual(rec["drivers"], [])


class SituationalTest(RecommendCase):
    ROWS = {key: row(rate=0.01, buys=8, recent=1) for key in COUNTERS}

    def test_detection_comes_first_against_real_invisibility(self):
        self.model = make_model(self.ROWS)
        self.assertEqual(self.keys(self.run_draft(enemies=[DOOM, RIKI]), "situational")[0], "dust")
        self.assertNotIn("dust", self.keys(self.run_draft(enemies=[DOOM]), "situational"))
        support = make_model(self.ROWS, core=10, hero=CM)
        self.model = support
        self.assertEqual(self.keys(self.run_draft(hero=CM, enemies=[RIKI]), "situational")[:2],
                         ["dust", "ward_sentry"])

    def test_items_suit_the_buyer(self):
        everyone = list(HEROES)
        for hero, core in ((CM, 10), (LINA, 950), (AM, 1000), (AXE, 900)):
            self.model = make_model(self.ROWS, core=core, hero=hero)
            for start in range(0, len(everyone), 5):
                enemies = [id for id in everyone[start:start + 5] if id != hero]
                result = self.run_draft(hero=hero, enemies=enemies)
                self.assertLessEqual(len(result["situational"]), recommend.MAX_SITUATIONAL)
                for key in self.keys(result, "situational"):
                    buyers = COUNTERS[key]["buyers"]
                    self.assertIn(buyers["attack"], ("any", HEROES[hero]["attack"]))
                    self.assertIn("support" if core == 10 else "core", buyers["roles"])
                    self.assertNotIn(hero, COUNTERS[key]["excluded_hero_ids"])
                    if core == 10:
                        self.assertLess(COUNTERS[key]["cost"], recommend.SUPPORT_BUDGET)

    def test_items_pros_avoid_or_already_ranked_are_left_out(self):
        for rows in ({}, {key: row(rate=0.004, buys=4, recent=1) for key in COUNTERS}):
            self.model = make_model(rows | {"manta": row()})
            # Someone has to reveal Riki, whatever this hero usually buys.
            self.assertEqual(self.keys(self.run_draft(enemies=[DOOM, RIKI]), "situational"), ["dust"])
        self.model = make_model(self.ROWS | {"sphere": row(rate=0.4)})
        self.assertNotIn("sphere", self.keys(self.run_draft(enemies=[DOOM]), "situational"))

    def test_answer_that_pros_avoid_is_dropped(self):
        for seen, listed in ((300, True), (60, False)):
            lifts = {"enemy": {key: {str(RIKI): [100, 100]} for key in COUNTERS}}
            lifts["enemy"]["monkey_king_bar"] = {str(RIKI): [seen, 100]}
            self.model = make_model(self.ROWS, lifts=lifts)
            found = self.keys(self.run_draft(enemies=[RIKI]), "situational")
            self.assertEqual("monkey_king_bar" in found, listed)

    def test_raw_win_rate_needs_enough_games(self):
        self.model = make_model(self.ROWS)
        rec = self.run_draft(enemies=[RIKI])["situational"][0]
        self.assertIsNone(rec["raw_win_pct"])
        self.assertEqual(rec["confidence"], "low")


class BuildTest(RecommendCase):
    def build(self, **draft):
        by_id = {entry["id"]: key for key, entry in COUNTERS.items()}
        result = self.run_draft(**draft)
        listed = {rec["item"]["id"] for stage in result["stages"] for rec in stage["items"]}
        for item in result["build"]:
            self.assertLessEqual({item["id"], *item["upgrades"]}, listed)   # the page looks them up there
        return [(by_id[item["id"]], [by_id[id] for id in item["upgrades"]]) for item in result["build"]]

    def test_six_items_in_buying_order(self):
        self.model = make_model({
            "power_treads": row(minute=6), "phase_boots": row(minute=7), "magic_wand": row(minute=5), "soul_ring": row(minute=8),
            "manta": row(minute=20), "black_king_bar": row(minute=24), "butterfly": row(minute=32), "skadi": row(minute=36),
            "aghanims_shard": row(minute=18), "satanic": row(rate=0.06, minute=40), "abyssal_blade": row(minute=45)},
            {"power_treads": -2, "phase_boots": -3, "magic_wand": 1, "soul_ring": 2, "manta": 1, "black_king_bar": -1,
             "butterfly": 2, "skadi": 0.5, "aghanims_shard": 5, "satanic": 6, "abyssal_blade": -2})
        # One pair of boots however it ranks, two early items at most, no shard, and nothing rare.
        self.assertEqual([key for key, _ in self.build()],
                         ["power_treads", "soul_ring", "manta", "black_king_bar", "butterfly", "skadi"])

    def test_a_component_stands_for_its_upgrade(self):
        self.model = make_model({"swift_blink": row(minute=35), "blink": row(minute=15), "manta": row(minute=20)},
                                {"swift_blink": 3, "blink": -1})
        self.assertEqual(self.build(), [("blink", ["swift_blink"]), ("manta", [])])

    def test_rare_and_early_items_fill_what_is_left(self):
        self.model = make_model({key: row(minute=5) for key in ("magic_wand", "soul_ring", "bracer")}
                                | {"satanic": row(rate=0.06, minute=40)})
        self.assertEqual({key for key, _ in self.build()}, {"magic_wand", "soul_ring", "bracer", "satanic"})
        self.model = make_model({})
        self.assertEqual(self.build(), [])


class NeutralTest(RecommendCase):
    def test_everything_is_listed_best_first(self):
        self.model = make_model({"manta": row()})
        self.assertIsNone(self.run_draft()["neutrals"])
        self.model["neutrals"] = {"offered": 3, "tiers": [{
            "tier": 1, "from": "0:00", "artifacts": ["blink", "manta", "skadi"],
            "enchantments": {"agi": ["bfury", "dust"], "str": ["gem"]}}],
            "heroes": {str(AM): {role: {"games": 9, "artifacts": [[20, 70, 20]], "enchantments": [[10, 90]]} for role in stats.ROLES}}}
        found = self.run_draft()["neutrals"]
        tier = found["tiers"][0]
        self.assertEqual((found["games"], found["patch"], found["offered"], tier["from"]), (9, "9.02", 3, "0:00"))
        self.assertEqual([(a["item"]["key"], a["pct"]) for a in tier["artifacts"]], [("manta", 70), ("blink", 20), ("skadi", 20)])
        self.assertEqual([a["item"]["key"] for a in tier["enchantments"]], ["dust", "bfury"])
        self.assertIsNone(self.run_draft(hero=LINA)["neutrals"])


class TalentTest(RecommendCase):
    """RIKI turns invisible and hides in smoke; the traits come from the real files."""

    def talents(self, *pairs, left=50, **draft):
        self.model = make_model({"manta": row()})
        pairs = [*pairs, *[((), ())] * (4 - len(pairs))]
        self.model["talents"] = {str(AM): {
            "names": [["A", "B"], ["C", "D"], ["E", "F"], ["G", "H"]], "choices": [40, 30, 20, 3],
            "effects": [[list(side) for side in pair] for pair in pairs],
            "roles": {role: {"games": 21, "left": [left, 12, 50, 55]} for role in stats.ROLES}}}
        return self.run_draft(**draft)["talents"]

    def test_without_a_counter_it_is_the_usual_one(self):
        self.model = make_model({"manta": row()})
        self.assertIsNone(self.run_draft()["talents"])
        found = self.talents(left=90)
        self.assertEqual((found["games"], found["patch"], found["previous"]), (21, "9.02", "9.01"))
        self.assertEqual([(level["level"], level["pick"], level["by"]) for level in found["levels"]],
                         [(10, "left", "usual"), (15, "right", "usual"), (20, None, "usual"), (25, "left", "usual")])
        self.assertEqual(found["levels"][1], {"level": 15, "choices": 30, "left": {"name": "C", "pct": 12}, "right": {"name": "D", "pct": 88},
                                              "pick": "right", "by": "usual", "reasons": []})
        self.assertIsNone(self.run_draft(hero=LINA)["talents"])

    def test_the_draft_decides_when_it_is_clear(self):
        pair = (("true_sight",), ("mana",))
        level = self.talents(pair, left=30, enemies=[RIKI])["levels"][0]
        self.assertEqual((level["pick"], level["by"]), ("left", "draft"))
        self.assertEqual((level["reasons"][0]["hero_id"], level["reasons"][0]["kind"]), (RIKI, "counter"))
        self.assertRegex(level["reasons"][0]["text"], r"^Against .+'s .+: Reveals the hero\.$")
        self.assertEqual(self.talents(pair, left=30)["levels"][0]["by"], "usual")                      # nobody to counter
        self.assertEqual(self.talents(pair, left=19, enemies=[RIKI])["levels"][0]["pick"], "right")    # pros avoid it
        # A small advantage is a reason for the usual talent, and no reason to go against it.
        weak = [self.talents((("speed",), ()), left=left, enemies=[CM])["levels"][0] for left in (30, 90)]
        self.assertEqual([(level["pick"], level["by"]) for level in weak], [("right", "usual"), ("left", "draft")])
        # The same effect on both sides cancels out.
        self.assertEqual(self.talents((("true_sight",), ("true_sight",)), left=30, enemies=[RIKI])["levels"][0]["pick"], "right")

    def test_a_poor_fit_alone_is_no_reason_for_the_other_talent(self):
        # "true_sight" is worth less than usual against AXE, but the other talent does nothing for the draft.
        level = self.talents((("true_sight",), ()), left=60, enemies=[AXE])["levels"][0]
        self.assertEqual((level["pick"], level["by"], level["reasons"]), ("left", "usual", []))

    def test_every_rule_uses_known_traits(self):
        known = {trait["tag"] for hero in stats.load_data("hero_traits.json").values() for trait in hero["tags"]}
        for name, sides in talent_effects.EFFECTS.items():
            for tags in sides.values():
                for tag, (weight, reason) in tags.items():
                    with self.subTest(effect=name, tag=tag):
                        self.assertIn(tag, known)
                        self.assertIn(weight, (2, 3))
                        self.assertTrue(reason.endswith("."))


class VerdictTest(unittest.TestCase):
    def test_newest_first_per_item(self):
        notes = {"9.02": [("buff", 5), ("new", 6)], "9.02a": [("nerf", 5)]}
        def patch(version):
            return {"items": [{"kind": "item", "id": id, "verdict": v} for v, id in notes[version]]}
        with mock.patch.object(recommend, "_verdicts_kept", (0.0, {})), \
                mock.patch.object(recommend.patches, "patch_list", return_value=synthetic.PATCHES, create=True), \
                mock.patch.object(recommend.patches, "patch", side_effect=patch, create=True) as loaded:
            found = recommend._verdicts()
            recommend._verdicts()
        self.assertEqual(found[5], [{"version": "9.02a", "verdict": "nerf"}, {"version": "9.02", "verdict": "buff"}])
        self.assertEqual(loaded.call_count, 2)


class DraftChanceTest(RecommendCase):
    VOID = 126

    def setUp(self):
        super().setUp()
        self.answer = net.Fetched(json.loads((FIXTURES / "public_draft.json").read_text("utf-8")), time.time())
        patcher = mock.patch.object(stats, "explorer", side_effect=lambda *a, **k: self.answer)
        self.explorer = patcher.start()
        self.addCleanup(patcher.stop)
        self.ready = False
        patcher = mock.patch.object(recommend.ranked, "status", side_effect=lambda: {"ready": self.ready})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_own_rank_from_stratz(self):
        self.ready = True
        found = {"games": 5000, "wins": 2600, "days": ["2026-11-19", "2026-12-28"], "fetched_at": 1.0, "stale": False,
                 "sides": {"ally": {}, "enemy": {5: (2000, 1200), 1: (23000, 11800)}}}
        with mock.patch.object(recommend.ranked, "matchups", return_value=found) as asked:
            result = recommend.draft_chance(self.VOID, [], [5], "legend")
        asked.assert_called_once_with(self.VOID, "legend")
        self.explorer.assert_not_called()
        self.assertEqual((result["games"], result["rank_name"], result["note"]), (5000, "Legend\u2013Ancient", None))
        self.assertGreater(result["win_pct"], 55)
        self.assertIn("STRATZ, Legend", result["source"])

    def test_all_ranks_step_in_when_stratz_cannot_answer(self):
        self.ready = True
        few = {"games": 40, "wins": 20, "days": ["a", "b"], "sides": {"ally": {}, "enemy": {}}}
        for answer, words in ((few, "Only 40"), (recommend.stratz.TokenError("Copy it again."), "Copy it again"),
                              (net.FetchError("api.stratz.com: HTTP Error 503"), "503")):
            with mock.patch.object(recommend.ranked, "matchups", side_effect=[answer]):
                result = recommend.draft_chance(self.VOID, [], [], "herald")
            self.assertIn(words, result["note"])
            self.assertEqual(result["rank_name"], "All ranks")
            self.assertIn("OpenDota", result["source"])
        with self.assertRaisesRegex(ValueError, "rank"):
            recommend.draft_chance(self.VOID, [], [], "pro")

    def test_base_rate_and_pairs(self):
        alone = recommend.draft_chance(self.VOID, [], [])
        cells = [r for r in self.answer.data["rows"] if r["side"] == "enemy"]
        expected = 100 * sum(int(r["w"]) for r in cells) / sum(int(r["g"]) for r in cells)
        self.assertAlmostEqual(alone["win_pct"], expected, delta=0.06)
        full = recommend.draft_chance(self.VOID, [1, 2], [3, 5, 14])
        self.assertEqual([p["side"] for p in full["pairs"]], ["ally"] * 2 + ["enemy"] * 3)
        self.assertTrue(full["lo"] < full["win_pct"] < full["hi"])
        self.assertGreater(full["hi"] - full["lo"], alone["hi"] - alone["lo"])
        self.assertIn("OpenDota", full["source"])
        json.dumps(full)

    def test_pairs_add_up_on_the_log_odds_scale(self):
        full = recommend.draft_chance(self.VOID, [1], [5])
        base = stats.logit(recommend.draft_chance(self.VOID, [], [])["win_pct"] / 100)
        total = base + sum(stats.logit(p["win_pct"] / 100) - base for p in full["pairs"])
        self.assertAlmostEqual(full["win_pct"], 100 * stats.sigmoid(total), delta=0.3)

    def test_thin_pairs_are_pulled_to_the_hero_rate(self):
        shifts, spread = recommend._pair_shifts({1: (10, 9), 2: (4000, 2400), 3: (4000, 1600), 4: (4000, 2000)}, 0.0)
        self.assertLess(shifts[1][0], 0.3 * math.log(9))
        self.assertAlmostEqual(shifts[2][0], stats.logit(0.6), delta=0.05)
        self.assertGreater(shifts[1][1], shifts[2][1])
        self.assertLessEqual(shifts[1][1], spread)

    def test_unavailable(self):
        self.explorer.side_effect = net.FetchError("api.opendota.com: HTTP Error 503")
        self.assertIn("503", recommend.draft_chance(self.VOID, [], [])["unavailable"])
        self.explorer.side_effect = lambda *a, **k: net.Fetched({"rows": []}, 0.0)
        self.assertIn("Only 0", recommend.draft_chance(self.VOID, [], [])["unavailable"])

    def test_stale_copy_is_marked(self):
        self.answer.stale = True
        self.assertTrue(recommend.draft_chance(self.VOID, [], [])["stale"])


if __name__ == "__main__":
    unittest.main()
