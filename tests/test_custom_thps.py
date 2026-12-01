import unittest
import math
from types import SimpleNamespace

from ConfigTools import get_custom_thps, parse_thps_parameters
from data.ReplayLibrary import _needs_reanalysis, signature
from replayer.RaidHealing import RHPS_MODEL_REVISION
from replayer.TimingHps import TimingHps


class CustomTimingHpsTests(unittest.TestCase):
    def test_unconfigured_axis_also_invalidates_old_team_healing(self):
        header = {"mapDetail": "未知", "bossAnalyseName": "首领", "thpsParameters": None}
        self.assertTrue(_needs_reanalysis(header))
        header["rhpsCalculatorRevision"] = 1
        self.assertTrue(_needs_reanalysis(header))
        header["rhpsCalculatorRevision"] = RHPS_MODEL_REVISION
        self.assertFalse(_needs_reanalysis(header))
        header["rhpsCalculatorRevision"] = None
        self.assertFalse(_needs_reanalysis(header))

    def test_same_events_give_independent_standard_and_custom_results(self):
        info = SimpleNamespace(player={"h": {}}, getName=lambda _: "治疗", getOcc=lambda _: "5h")
        def filled(seconds, share):
            scorer = TimingHps(seconds, share)
            scorer.hit(0, "p", 100, {"h": 8}, {})
            scorer.heal(5000, "p", "h", 70)
            return scorer
        main = filled(50, .2)
        standard = main.export(10000, info, {})
        custom = main.export(10000, info, {}, parameters=parse_thps_parameters("10", "1"))
        self.assertNotEqual(custom["sum"], standard["sum"])
        self.assertEqual(custom, filled(10, 1).export(10000, info, {}))
        self.assertEqual(standard, main.export(10000, info, {}))

    def test_only_enabled_valid_parameters_change_the_cache(self):
        config = SimpleNamespace(item={"general": {}})
        standard = signature(config)
        general = config.item["general"]
        general.update(thpscustom=0, thpsseconds="12.5", thpsshare="1.25")
        self.assertEqual(signature(config), standard)
        general["thpscustom"] = 1
        self.assertEqual(get_custom_thps(config), {"halfLifeSeconds": 12.5, "share": 1.25})
        custom = signature(config)
        self.assertNotEqual(custom, standard)
        general["thpsseconds"] = "12.500"
        self.assertEqual(signature(config), custom)
        for value in ("0", "-2", "", "NaN", "Inf"):
            with self.subTest(value=value):
                general["thpsseconds"] = value
                with self.assertRaises(ValueError):
                    parse_thps_parameters(value, .2)
                self.assertIsNone(get_custom_thps(config))
                self.assertEqual(signature(config), standard)

    def test_shortest_and_largest_finite_parameters(self):
        scorer = TimingHps(50, .2)
        scorer.hit(0, "p", 100, {"h": 20}, {})
        scorer.hit(1, "p", 500, {}, {})
        scorer.heal(1, "p", "h", 100)
        scorer.settle_debt(1000, "p", "h", 100, "治疗")
        info = SimpleNamespace(player={"h": {}}, getName=lambda _: "治疗", getOcc=lambda _: "5h")
        for seconds in (5e-324, 1e308):
            for share in (5e-324, 1e308):
                result = scorer.export(1000, info, {}, parse_thps_parameters(seconds, share))
                self.assertTrue(math.isfinite(result["sum"]))
                self.assertGreaterEqual(result["sum"], 0)
