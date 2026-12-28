"""Offline tests for dota.ranked, with a stand-in for STRATZ."""

import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dota import net, ranked, stratz

NOW = ranked.WEEK * 3000 + 2 * net.DAY  # two days into a week
THIS_WEEK = ranked.WEEK * 3000
ITEMS = {1: "blink", 2: "manta", 3: "power_treads", 4: "bottle"}


def buys(item, *cells, instance=0):
    return [{"itemId": item, "instance": instance, "time": minute, "matchCount": games, "winCount": wins}
            for minute, games, wins in cells]


class RankedTest(unittest.TestCase):
    def setUp(self):
        self.released = THIS_WEEK - 2 * ranked.WEEK
        self.queries, self.error = [], None
        # Per week: 400 games (each has 5 enemies and 4 allies), 220 of them won.
        self.week = {
            "matchUp": [{"vs": [{"heroId2": 7, "matchCount": 1500, "winCount": 800},
                                {"heroId2": 8, "matchCount": 500, "winCount": 300}],
                         "with": [{"heroId2": 9, "matchCount": 1600, "winCount": 880}]}],
            "itemFullPurchase": (buys(1, (10, 100, 60), (12, 100, 55), (30, 40, 10))
                                 + buys(1, (40, 300, 300), instance=1) + buys(4, (1, 20, 10))),
            "itemBootPurchase": buys(3, (410 * 9 * 60, 410, 200)),  # boots: seconds of all games together
            "stats": [{"matchCount": 100}], "stats all": [{"matchCount": 200}]}
        for patcher in (
                mock.patch.object(ranked.time, "time", return_value=NOW),
                mock.patch.object(ranked.patches, "patch_list", return_value={}),
                mock.patch.object(ranked.stats, "two_majors", side_effect=lambda _: ("9.02", "9.01", self.released)),
                mock.patch.object(ranked.gamedata, "item", side_effect=lambda id: {"key": ITEMS[id]}),
                mock.patch.object(stratz, "query", side_effect=self.query)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def query(self, text, ttl):
        self.queries.append(text)
        if self.error:
            raise self.error
        found = {}
        for alias, kind, args in re.findall(r"(\w+): (matchUp|itemFullPurchase|itemBootPurchase|stats)\((.*?)\) \{", text):
            found[alias] = self.week["stats all" if kind == "stats" and "positionIds" not in args else kind]
        return net.Fetched({"heroStats": found}, NOW)

    def test_whole_weeks_of_the_current_patch(self):
        self.assertEqual(ranked._weeks(), ([THIS_WEEK, THIS_WEEK - ranked.WEEK, THIS_WEEK - 2 * ranked.WEEK], False))
        self.released = 0
        self.assertEqual(len(ranked._weeks()[0]), ranked.MAX_WEEKS)
        self.released = NOW - net.DAY  # the patch came out this week, so older games are mixed in
        self.assertEqual(ranked._weeks(), ([THIS_WEEK], True))

    def test_matchups_add_up_the_weeks(self):
        found = ranked.matchups(5, "legend")
        self.assertEqual((found["games"], found["wins"]), (1200, 660))
        self.assertEqual(found["sides"]["enemy"][7], (4500, 2400))
        self.assertEqual(found["sides"]["ally"], {9: (4800, 2640)})
        self.assertEqual(found["days"], [time.strftime("%Y-%m-%d", time.gmtime(t))
                                         for t in (THIS_WEEK - 2 * ranked.WEEK, NOW)])

    def test_rank_and_role_reach_the_query(self):
        ranked.items(5, "legend", "support")
        self.assertTrue(all("bracketBasicIds: [LEGEND_ANCIENT]" in text for text in self.queries))
        self.assertIn("positionIds: [POSITION_4, POSITION_5]", self.queries[1])
        self.queries.clear()
        ranked.items(5, "all", "any")
        self.assertNotIn("bracketBasicIds", "".join(self.queries))
        self.assertNotIn("positionIds", "".join(self.queries))

    def test_item_numbers(self):
        found = ranked.items(5, "all", "any")
        json.dumps(found)
        self.assertEqual((found["games"], found["rank_name"], found["mixed"]), (1200, "All ranks", False))
        # The second Blink of a game does not count as another buyer.
        self.assertEqual(found["items"][1], {"pct": 60.0, "minute": 12, "win_pct": 52.1, "games": 720})
        self.assertEqual((found["items"][3]["pct"], found["items"][3]["minute"]), (100.0, 9))  # never above 100
        self.assertNotIn(4, found["items"])                # Bottle is not counted reliably

    def test_role_uses_its_share_of_the_games(self):
        self.week["itemBootPurchase"] = buys(3, (5, 150, 70))
        found = ranked.items(5, "all", "core")
        self.assertEqual((found["games"], found["items"][3]["pct"]), (600, 75.0))

    def test_too_few_games(self):
        self.week["stats"] = [{"matchCount": 10}]
        self.assertEqual(ranked.items(5, "divine", "support"), {
            "unavailable": "There are only 60 recent Divine\u2013Immortal games of this hero as support."})
        self.week["matchUp"] = []
        self.assertIn("only 0", ranked.items(5, "all", "any")["unavailable"])

    def test_problems_become_sentences(self):
        self.error = stratz.TokenError("There is no token.")
        self.assertEqual(ranked.items(5, "all", "any"), {"unavailable": "There is no token."})
        self.error = net.FetchError("api.stratz.com: HTTP Error 503")
        self.assertIn("could not be loaded", ranked.items(5, "all", "any")["unavailable"])

    def test_status(self):
        with mock.patch.object(stratz, "problem", return_value="No token yet."):
            found = ranked.status()
        self.assertEqual((found["ready"], found["problem"], len(found["ranks"])), (False, "No token yet.", 5))


class ForgetTest(unittest.TestCase):
    def test_only_old_answers_go(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(net, "CACHE_DIR", Path(folder)):
            (Path(folder) / "api.stratz.com").mkdir()
            old, new = (Path(folder) / "api.stratz.com" / name for name in ("old.json", "new.json"))
            for path in (old, new):
                path.write_text("{}")
            os.utime(old, (time.time() - 9 * net.DAY,) * 2)
            ranked.forget_old()
            self.assertEqual((old.exists(), new.exists()), (False, True))


if __name__ == "__main__":
    unittest.main()
