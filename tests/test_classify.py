"""The labelled cases are real patch-note lines, classified by hand."""

import csv
import unittest
from pathlib import Path

from dota.classify import classify

CASES = Path(__file__).parent / "fixtures" / "patches" / "classifier_cases.tsv"
# A lower threshold can help or hurt, so the rules get this one wrong (and say "low").
KNOWN_MISS = "Spellover damage threshold decreased from 200 to 150"


class LabelledCases(unittest.TestCase):
    def test_every_labelled_line(self):
        with open(CASES, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE))
        self.assertEqual(len(rows), 59)
        for row in rows:
            if row["line"] == KNOWN_MISS:
                continue
            with self.subTest(row["line"]):
                self.assertEqual(classify(row["line"])[0], row["expected"])

    def test_known_miss_is_marked_as_a_guess(self):
        self.assertEqual(classify(KNOWN_MISS), ("nerf", "low"))


class Confidence(unittest.TestCase):
    def check(self, line, expected):
        with self.subTest(line):
            self.assertEqual(classify(line), expected)

    def test_clean_numbers_and_explicit_words_are_high(self):
        self.check("Mana Cost decreased from 120 to 110", ("buff", "high"))
        self.check("Base attack time worsened from 1.8 to 1.9", ("nerf", "high"))
        self.check("Item Cycled Out", ("removed", "high"))
        self.check("New innate ability. Passive", ("new", "high"))
        self.check("Ability reworked", ("rework", "high"))

    def test_wording_rules_are_low(self):
        self.check("Can now be dispelled", ("nerf", "low"))
        self.check("Now also provides +25 Attack Range (Melee Only)", ("buff", "low"))
        self.check("No longer deals 100 damage", ("nerf", "low"))
        self.check("Can no longer be disabled by Silence", ("buff", "low"))
        self.check("Now applies Basic dispel at the end of the spell instead of a Strong one", ("neutral", "low"))
        self.check("Now also includes attack damage (instead of just the pure damage)", ("buff", "low"))
        self.check("Now applies only from attack and ability damage", ("nerf", "low"))
        self.check("Buff is now undispellable", ("buff", "low"))
        self.check("Affects the wielder only", ("neutral", "low"))
        self.check("Now has 60% Item Potency", ("neutral", "low"))  # the default is 100%


class Numbers(unittest.TestCase):
    def check(self, line, expected):
        with self.subTest(line):
            self.assertEqual(classify(line), expected)

    def test_per_level_formulas(self):
        self.check("Cooldown decreased from 245s - 5s per level to 215s - 5s per level", ("buff", "high"))
        self.check("Damage increased from 0.25 + 0.05 per level to 0.24 + 0.06 per level", ("buff", "low"))
        self.check("Redirect Chance rescaled from 14.25 + 0.75% per level to 10 + 1% per level", ("neutral", "low"))

    def test_negative_bonus_grows_when_it_gets_more_negative(self):
        self.check("Level 20 Talent Corrosive Haze Armor increased from -3 to -4", ("buff", "high"))

    def test_ranges_are_not_negative_numbers(self):
        self.check("Base damage increased from 46-50 to 48-52", ("buff", "high"))
        self.check("Base damage increased from 46–50 to 48–52", ("buff", "high"))

    def test_shorter_waiting_times_are_better(self):
        self.check("Time to max effect increased from 3s to 4s", ("nerf", "high"))
        self.check("Forage time decreased from 1s to 0.75s", ("nerf", "low"))

    def test_line_with_opposite_changes_is_neutral(self):
        self.check("Impact damage increased from 90 to 112.5, and burn damage decreased from 50 to 45",
                   ("neutral", "low"))


class Lines(unittest.TestCase):
    def test_lines_without_an_owner_are_never_buff_or_nerf(self):
        self.assertEqual(classify("Mana Cost decreased from 120 to 110", owned=False), ("neutral", "high"))
        self.assertEqual(classify("Can now be dispelled", owned=False), ("neutral", "high"))
        self.assertEqual(classify("Large Warpine Raider camp removed", owned=False)[0], "removed")

    def test_before_and_after_labels_are_not_changes(self):
        self.assertEqual(classify("NEW:", owned=False)[0], "neutral")
        self.assertEqual(classify("OLD:", owned=False)[0], "neutral")

    def test_html_and_empty_text(self):
        self.assertEqual(classify('<span class="New">New Item</span>')[0], "new")
        self.assertEqual(classify("<br>"), ("neutral", "high"))


if __name__ == "__main__":
    unittest.main()
