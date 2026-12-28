"""Offline tests for dota.patches, on trimmed copies of real patch notes."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dota import gamedata, net, patches
from tests.test_gamedata import FETCHED_AT, fixture, install


def walk(changes):
    for change in changes:
        yield change
        yield from walk(change["children"])


def entities(patch):
    return [e for section in patches.SECTIONS[1:] for e in patch[section]]


def all_changes(patch):
    groups = patch["general"] + [g for e in entities(patch) for g in e["groups"]]
    return [c for g in groups for c in walk(g["changes"])]


def raw_notes(node):
    if isinstance(node, dict):
        if "note" in node:
            yield node
        else:
            for value in node.values():
                yield from raw_notes(value)
    elif isinstance(node, list):
        for value in node:
            yield from raw_notes(value)


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (dict, list)):
        for value in node.values() if isinstance(node, dict) else node:
            yield from strings(value)


def find(patch, section, name):
    return next(e for e in patch[section] if e["name"] == name)


class PatchList(unittest.TestCase):
    def test_newest_first_with_the_active_patches(self):
        feed = install(self)
        listed = patches.patch_list()
        self.assertEqual((listed["current"], listed["current_major"]), ("7.42a", "7.42"))
        self.assertEqual(listed["active"], ["7.42", "7.42a"])
        self.assertEqual(listed["patches"][0],
                         {"version": "7.42a", "date": "2026-11-24", "major": "7.42", "is_letter": True})
        self.assertEqual(listed["patches"][-1]["version"], "7.08")
        self.assertEqual((listed["fetched_at"], listed["stale"], listed["error"]), (FETCHED_AT, False, None))
        self.assertEqual(feed.ttls["patchnoteslist"], 30 * net.MINUTE)

    def test_stale_copy_is_reported(self):
        install(self).stale = True
        listed = patches.patch_list()
        self.assertTrue(listed["stale"])
        self.assertEqual(listed["error"], "timed out")


class WholePatch(unittest.TestCase):
    def test_no_line_is_lost_and_no_html_is_left(self):
        install(self)
        for version in ("7.36", "7.38", "7.40", "7.42", "7.42a"):
            with self.subTest(version):
                patch = patches.patch(version)
                raw = [n for n in raw_notes(fixture(f"patchnotes_{version}.json"))
                       if "Subtitle" not in n["note"] and n["note"].strip() != "<br>"]
                self.assertEqual(len(all_changes(patch)), len(raw))
                self.assertFalse([s for s in strings(patch) if re.search(r"</?[a-z][^>]*>|&\w+;", s)])

    def test_newest_patch_has_a_short_cache_life(self):
        feed = install(self)
        patches.patch("7.42a")
        patches.patch("7.42")
        self.assertEqual(feed.ttls["patchnotes_7.42a"], net.HOUR)
        self.assertGreaterEqual(feed.ttls["patchnotes_7.42"], 7 * net.DAY)

    def test_header_fields(self):
        install(self)
        patch = patches.patch(" 7.42A ")
        self.assertEqual((patch["version"], patch["date"], patch["major"]), ("7.42a", "2026-11-24", "7.42"))
        self.assertEqual((patch["fetched_at"], patch["stale"], patch["error"]), (FETCHED_AT, False, None))

    def test_real_counts_of_7_42a(self):
        install(self)
        counts = patches.patch("7.42a")["counts"]
        self.assertEqual(sum(counts["heroes"].values()), 40)
        self.assertEqual((counts["heroes"]["buff"], counts["heroes"]["nerf"], counts["heroes"]["mixed"]),
                         (13, 22, 1))
        self.assertEqual((counts["items"]["nerf"], counts["map"], counts["timings"]), (2, 0, 0))


class Nesting(unittest.TestCase):
    def setUp(self):
        install(self)
        self.patch = patches.patch("7.42")

    def test_deeper_lines_become_children(self):
        lanes = next(g for g in self.patch["general"] if g["title"].startswith("Lane Creeps"))
        siege = next(c for c in lanes["changes"] if "Siege creep spawn count" in c["text"])
        self.assertEqual([c["text"] for c in siege["children"]], ["OLD:", "NEW:"])
        self.assertEqual(len(siege["children"][1]["children"]), 3)
        self.assertEqual(siege["subtitle"], "Creep Spawn Intervals")

    def test_list_that_starts_deep_stays_top_level(self):
        horn = find(self.patch, "items", "Greater Horn of Battle")
        self.assertEqual(horn["groups"][0]["changes"][0]["text"], "Dropped from Tormentor on every death")

    def test_spacer_ends_a_subtitle(self):
        notes = [{"indent_level": 1, "hide_dot": True, "note": '<span class="Subtitle">Roshan</span>'},
                 {"indent_level": 1, "note": "One"},
                 {"indent_level": 1, "hide_dot": True, "note": "<br>"},
                 {"indent_level": 1, "note": "Two"}]
        self.assertEqual([c["subtitle"] for c in patches._changes(notes)], ["Roshan", None])

    def test_only_top_level_lines_are_counted(self):
        notes = [{"indent_level": 1, "note": "Agility gain decreased from 1.7 to 1.5"},
                 {"indent_level": 2, "note": "Damage at level 1 increased from 46 to 48"}]
        group = patches._group(None, "base", None, patches._changes(notes))
        entity = patches._entity("hero", 1, "x", "X", None, [group])
        self.assertEqual((entity["verdict"], entity["counts"]["buff"], entity["counts"]["nerf"]), ("nerf", 0, 1))


class Text(unittest.TestCase):
    def test_html_and_entities(self):
        change = patches._changes([{"note": "<font color='#e03e2e'>Fire</font> &amp; ice \u00a0 < 5",
                                    "info": "* One<br>* Two<br><br><br>* Three", "aghanims": "scepter"}])[0]
        self.assertEqual(change["text"], "Fire & ice < 5")
        self.assertEqual(change["info"], "* One\n* Two\n\n* Three")
        self.assertEqual(change["aghanims"], "scepter")


class Entities(unittest.TestCase):
    def setUp(self):
        install(self)
        self.patch = patches.patch("7.42")

    def test_section_headers(self):
        header = find(self.patch, "items", "Basic Items")
        self.assertEqual((header["kind"], header["id"], header["groups"], header["verdict"]),
                         ("header", -1, [], "change"))
        rules = find(self.patch, "neutral_items", "Global Changes")
        self.assertEqual((rules["kind"], rules["counts"]["buff"], rules["counts"]["nerf"]), ("header", 0, 0))

    def test_headers_are_not_counted(self):
        real = [e for e in self.patch["items"] if e["kind"] != "header"]
        self.assertEqual(sum(self.patch["counts"]["items"].values()), len(real))

    def test_status_and_verdict(self):
        expected = {("items", "Greater Horn of Battle"): ("new", "new"),
                    ("items", "Quarterstaff"): ("returning", "new"),
                    ("items", "Javelin"): ("removed", "removed"),
                    ("neutral_items", "Revenant's Brooch"): ("reworked", "rework"),
                    ("neutral_items", "Dagger of Ristul"): ("removed", "removed"),
                    ("neutral_creeps", "Radigull"): ("new", "new"),
                    ("neutral_creeps", "Kobold"): (None, "change"),
                    ("heroes", "Tiny"): (None, "buff"),
                    ("heroes", "Phantom Lancer"): (None, "nerf"),
                    ("heroes", "Anti-Mage"): (None, "change")}
        for (section, name), outcome in expected.items():
            with self.subTest(name):
                entity = find(self.patch, section, name)
                self.assertEqual((entity["status"], entity["verdict"]), outcome)

    def test_status_from_the_first_line(self):
        gloves = find(patches.patch("7.40"), "neutral_items", "Duelist Gloves")
        self.assertEqual(gloves["status"], "returning")

    def test_ownerless_lines_are_never_buff_or_nerf(self):
        groups = self.patch["general"] + [g for e in self.patch["neutral_creeps"] for g in e["groups"]]
        self.assertFalse({c["cls"] for g in groups for c in walk(g["changes"])} & {"buff", "nerf"})

    def test_hero_groups(self):
        lancer = find(self.patch, "heroes", "Phantom Lancer")
        self.assertEqual([(g["kind"], g["title"]) for g in lancer["groups"]],
                         [("base", None), ("ability", "Phantom Rush"), ("ability", "Juxtapose"),
                          ("talent", "Talents")])
        scepter = lancer["groups"][1]["changes"][0]
        self.assertEqual((scepter["aghanims"], scepter["cls"], scepter["confidence"]),
                         ("scepter", "nerf", "high"))

    def test_spirit_bear(self):
        bear = find(patches.patch("7.40"), "heroes", "Spirit Bear")
        self.assertEqual((bear["id"], bear["key"], bear["status"]), (1961, "spirit_bear", "new"))


class Facets(unittest.TestCase):
    def titles(self, version, name):
        return [(g["kind"], g["title"]) for g in find(patches.patch(version), "heroes", name)["groups"]]

    def test_new_and_reworked_facets(self):
        install(self)
        self.assertIn(("facet", "Chicken Fingers (new facet)"), self.titles("7.38", "Shadow Shaman"))
        self.assertIn(("facet", "Flow (reworked facet)"), self.titles("7.38", "Morphling"))

    def test_innate_and_unfilled_facet_title(self):
        install(self)
        titles = self.titles("7.36", "Axe")
        self.assertIn(("ability", "Innate Ability"), titles)
        self.assertIn(("facet", "One Man Army"), titles)

    def test_facet_talents(self):
        install(self)
        self.assertIn(("facet", "Sidekick: Talents"), self.titles("7.36", "Marci"))


class Topics(unittest.TestCase):
    def setUp(self):
        install(self)
        self.patch = patches.patch("7.42")

    def texts(self, topic):
        return [t["change"]["text"] for t in self.patch[topic]]

    def test_every_real_7_42_timing_change(self):
        found = [(t["section"], t["source"], t["change"]["text"][:40]) for t in self.patch["timings"]]
        lanes = ("general", "Lane Creeps, Towers and Bases")
        goals = ("general", "Map Objectives")
        self.assertEqual(found, [
            (*lanes, "Number of melee creeps spawned no longer"),
            (*lanes, "Now makes Flagbearer creep spawn every w"),
            (*lanes, "Time at which 1 Ranged creep is added ch"),
            (*lanes, "Reworked Siege creep spawn count after t"),
            (*lanes, "No longer resets cooldown when specific "),
            (*lanes, "Now has 2 charges with a 6 minute replen"),
            (*goals, "Initial spawn time decreased from 20:00 "),
            (*goals, "Base respawn timer now decreases by 1 mi"),
            ("neutral_items", "Global Changes", "Number of item tiers decreased from 5 to"),
        ])

    def test_map_list_covers_items_and_creep_camps(self):
        found = {(t["section"], t["change"]["text"]) for t in self.patch["map"]}
        self.assertIn(("items", "Dropped from Tormentor on every death"), found)
        self.assertIn(("neutral_creeps", "Medium Centaur camp removed"), found)
        self.assertIn(("general", "Fountain's True Sight radius increased from 1200 to 1800"), found)

    def test_plain_mentions_are_not_map_changes(self):
        for text in ("Couriers now have fragile pip health",
                     "All units are now able to damage units with health bar pips",
                     "Siege creeps no longer switch aggro to the towers that attack heroes"):
            self.assertNotIn(text, self.texts("map"))

    def test_hero_lines_that_only_mention_the_map(self):
        for text in ("Cooldown increased from 14s to 15s", "No longer affects trees",
                     "Damage against Roshan increased from 200 to 260", "Cogs no longer block creep camps",
                     "Enchanted trees now expire after 5 minutes", "Can now be cast on Tormentor every 30s"):
            with self.subTest(text):
                self.assertEqual(patches._entity_tags(text), set())

    def test_general_wording(self):
        def tags(text, context=""):
            return patches._general_tags(text, context)

        self.assertEqual(tags("Tier 1 availability changed from 5:00 to 0:00"), {"timing"})
        self.assertEqual(tags("Spawn interval increased from 3 minutes to 4 minutes", "Bounty Runes"), {"timing"})
        self.assertEqual(tags("Barrier upgrade per minute increased from 20 to 50", "Tormentor"), set())
        self.assertEqual(tags("Twin Gates"), set())
        self.assertEqual(tags("Attacks from heroes, Roshan and towers deal 1 full pip"), set())

    def test_counts_match_the_lists(self):
        self.assertEqual(self.patch["counts"]["map"], len(self.patch["map"]))
        self.assertEqual(self.patch["counts"]["timings"], len(self.patch["timings"]))


class MissingData(unittest.TestCase):
    def test_sections_and_fields_may_be_missing(self):
        install(self, **{"patchnotes_7.42": {
            "success": True, "items": [{"ability_id": 1}, {}], "neutral_creeps": [{}],
            "general_notes": [{}, {"title": None, "generic": [{}, {"note": "Text"}]}],
            "heroes": [{"hero_id": 1, "abilities": [{}], "subsections": [{}]}, {}]}})
        patch = patches.patch("7.42")
        self.assertEqual(patch["neutral_items"], [])
        self.assertEqual(patch["general"][1]["changes"][0]["text"], "Text")

    def test_unknown_ids(self):
        note = [{"indent_level": 1, "note": "Damage increased from 1 to 2"}]
        install(self, **{"patchnotes_7.42": {
            "success": True, "items": [{"ability_id": 1234567, "ability_notes": note}],
            "heroes": [{"hero_id": 9999, "abilities": [{"ability_id": 7654321, "ability_notes": note}]}]}})
        patch = patches.patch("7.42")
        item, hero = patch["items"][0], patch["heroes"][0]
        self.assertEqual((item["name"], item["key"], item["icon"]), ("Unknown item 1234567", None, None))
        self.assertEqual((hero["name"], hero["verdict"]), ("Unknown hero 9999", "buff"))
        self.assertEqual(hero["groups"][0]["title"], "Unknown ability 7654321")

    def test_names_unavailable(self):
        install(self, abilitylist=None)
        patch = patches.patch("7.42a")
        self.assertIn("names could not be loaded", patch["error"])
        self.assertEqual(len(patch["heroes"]), 40)

    def test_patch_without_notes_says_so(self):
        install(self, **{"patchnotes_7.23": {"patch_number": "7.23", "success": True}})
        self.assertIn("no notes", patches.patch("7.23")["error"])

    def test_unknown_version(self):
        install(self)
        with self.assertRaises(KeyError):
            patches.patch("9.99")

    def test_error_body_with_status_200_is_never_cached(self):
        error = fixture("error_missing_version.json")
        for body in (error, None, {}):
            with self.subTest(body), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(net, "CACHE_DIR", Path(folder)), \
                    mock.patch.object(patches, "patch_list", return_value={
                        "current": "7.42a",
                        "patches": [{"version": "7.42a", "date": "2026-11-24", "major": "7.42"}]}), \
                    mock.patch.object(net, "_download", return_value=body):
                with self.assertRaises(net.FetchError):
                    patches.patch("7.42a")
                self.assertFalse(list(Path(folder).rglob("*.json")))


class History(unittest.TestCase):
    def test_active_patches_newest_first(self):
        install(self)
        entries = patches.history("hero", 1961)
        self.assertEqual([(e["version"], e["date"]) for e in entries],
                         [("7.42a", "2026-11-24"), ("7.42", "2026-11-18")])
        self.assertEqual(entries[0]["entity"]["name"], "Spirit Bear")

    def test_chosen_versions(self):
        install(self)
        self.assertEqual([e["version"] for e in patches.history("hero", 1961, ["7.40", "7.42a"])],
                         ["7.42a", "7.40"])

    def test_items_include_neutral_items_but_not_headers(self):
        install(self)
        brooch = gamedata.item_by_key("revenants_brooch")["id"]
        self.assertEqual([e["entity"]["kind"] for e in patches.history("item", brooch)], ["neutral_item"])
        self.assertEqual(patches.history("item", -1), [])

    def test_bad_requests(self):
        install(self)
        with self.assertRaises(ValueError):
            patches.history("creep", 1)
        with self.assertRaises(KeyError):
            patches.history("hero", 1, ["9.99"])


if __name__ == "__main__":
    unittest.main()
