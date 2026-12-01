import unittest

from replayer import Name
from replayer.HealingAbsorb import ZIKU_IDS, absorb_capacity
from release.NameGenerator import therapy_absorb_capacity


class TherapyAbsorbCapacityTests(unittest.TestCase):
    def test_new_stack_capacity_uses_the_correct_season_and_rounds_per_layer(self):
        self.assertEqual(absorb_capacity("2,20399,2", 10_001, 3), (10_001 * 8 // 1024) * 3)
        self.assertEqual(absorb_capacity("2,20399,2", 10_001, 3, 151), (10_001 * 6 // 1024) * 3)
        self.assertIsNone(absorb_capacity("2,20399,4", 10_001, 1, 151))
        self.assertEqual(absorb_capacity("2,20554,1", 10_240), 24_580)
        self.assertEqual(absorb_capacity("2,71224,1", 10_240, 1, 151), 30_720)
        self.assertEqual(absorb_capacity("2,71160,3", 10_240), 30)

    def test_only_observed_new_layers_and_known_inputs_have_capacity(self):
        self.assertEqual(absorb_capacity('"2,20709,1"', None), 9_000_000)
        self.assertIsNone(absorb_capacity("2,20554,1", None))
        self.assertEqual(absorb_capacity("2,20554,1", None, 0), 0)
        self.assertIsNone(absorb_capacity("2,21953,1", 100_000))  # same-name sleep
        self.assertNotIn("2,70546,1", Name.THERAPY_ABSORB_BUFFS)  # incoming damage shield
        self.assertNotIn("2,71225,1", Name.THERAPY_ABSORB_BUFFS)  # cooldown marker
        self.assertEqual(ZIKU_IDS, {"20399", "71160"})
        self.assertEqual(absorb_capacity("2,21960,1", 100_000), 100_000)  # NPC copy, no debit

    def test_generator_uses_only_begin_absorption_and_both_life_coefficient_columns(self):
        self.assertEqual(therapy_absorb_capacity({
            "BeginAttrib4": "atGlobalTherapyAbsorbBySelfMaxLife",
            "BeginValue4A": "157", "BeginValue4B": "512",
        }), (157, 512))
        self.assertIsNone(therapy_absorb_capacity({
            "BeginAttrib1": "atBeTherapyCoefficient", "BeginValue1A": "-1024",
            "ActiveAttrib2": "atGlobalTherapyAbsorb", "ActiveValue2A": "123",
        }))
