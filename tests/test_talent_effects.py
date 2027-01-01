"""What the talent rules read from a talent's text and its ability."""

import unittest

from dota.talent_effects import effects_of, properties

PHYSICAL, MAGIC, PURE = 1, 2, 4


class EffectsTest(unittest.TestCase):
    CASES = [  # text, traits of the ability, damage type, effects
        ("+200 Health", (), 0, ["health"]),
        ("+10 Strength", (), 0, ["health"]),
        ("+12 Intelligence", (), 0, ["mana"]),
        ("+10% Magic Resistance", (), 0, ["magic_resist"]),
        ("+8% Solar Bind Magic Resistance Reduction", (), MAGIC, ["magic_amp"]),
        ("+5 Armor", (), 0, ["armor"]),
        ("-3 Corrosive Haze Armor", (), 0, ["armor_reduction"]),
        ("+15% Evasion", (), 0, ["evasion"]),
        ("Earthbind grants True Strike on Targets", (), 0, ["true_strike"]),
        ("+20% Heartstopper Regen Reduction", (), MAGIC, ["heal_cut"]),
        ("+25 Health Regen", (), 0, ["sustain"]),
        ("+80 Aphotic Shield Barrier Amount", ("save_ally",), MAGIC, ["tough"]),
        ("-8% Focus Fire Damage Reduction", (), PHYSICAL, ["attack"]),          # its own penalty gets smaller
        ("+10% Anchor Smash Damage Reduction", (), PHYSICAL, ["weaken"]),
        ("Chakra Magic Strong Dispels", (), 0, ["strong_dispel"]),
        ("Refraction Dispels", (), 0, ["dispel"]),
        ("Corrosive Haze Undispellable", (), 0, []),
        ("+20% God's Strength Slow Resistance", (), 0, ["slow_resist"]),
        ("+0.5s Spear of Mars Stun", ("hard_disable",), MAGIC, ["disable"]),
        ("-2s Hex Cooldown", ("hard_disable", "single_target_disable"), 0, ["disable"]),
        ("-15s Global Silence Cooldown", ("silence",), 0, ["silence"]),
        ("+100 Spear Of Mars Damage", ("hard_disable",), MAGIC, ["magic_damage"]),
        ("+1.25% Max Health Sun Ray Damage", (), PURE, ["percent_damage", "pure_damage"]),
        ("-0.7% Bloodrage Max Health DPS", (), 0, ["attack"]),                  # damage to himself, not a share of theirs
        ("+30 Liquid Fire Attack Speed Slow", (), MAGIC, ["slow", "weaken"]),
        ("325 AoE Lightning Bolt", (), MAGIC, ["area", "magic_damage"]),
        ("-2s Blink Cooldown", ("high_mobility",), 0, ["escape"]),
        ("-3s Shallow Grave Cooldown", ("save_ally",), 0, ["save"]),
        ("+1 Familiar", (), 0, ["units"]),
        ("Rocket Flare True Sight", (), MAGIC, ["true_sight"]),
        ("Doom applies Mute", ("silence",), 0, []),                            # blocks items, not spells
        ("+50 Track Gold", (), 0, []),
    ]

    def test_reading_talents(self):
        for text, traits, damage, expected in self.CASES:
            with self.subTest(text):
                self.assertEqual(effects_of(text, set(traits), damage), expected)

    def test_properties_have_the_shape_of_item_answers(self):
        self.assertEqual(properties(["true_sight"], "answers"), [{"tag": "invisibility", "weight": 3, "reason": "Reveals the hero."}])
        self.assertEqual(properties(["true_sight"], "helps"), [])


if __name__ == "__main__":
    unittest.main()
