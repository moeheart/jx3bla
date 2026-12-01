import unittest

from replayer.RaidHealing import BoostedHeal, RaidHealing


class RaidHealBoostTest(unittest.TestCase):
    def test_split_only_final_awarded_points_at_original_time(self):
        raid = RaidHealing()
        raid.hit(0, "target", 100, 80, 80, {}, {})
        # Different buff states can occur within the same millisecond.
        boosted = BoostedHeal("heal", (("provider", "2,31886,1", .125),
                                       ("healer", "2,5795,1", .25)))
        raid.pay(1, "target", "healer", "ordinary", boosted, 30)
        raid.pay(1, "target", "healer", "ordinary", "heal", 10)
        raid.hit(2, "target", 100, 60, 60, {}, {})
        raid.pay(3, "target", "healer", "ordinary", boosted, 1000)
        events = []
        values, audit = raid.score(on_credit=events.append)
        self.assertEqual(audit["budget"], 40)
        self.assertEqual(values["healer"]["target", "heal", "ordinary"][0], 28.75)
        self.assertEqual(values["provider"]["target", "2,31886,1", "healBoost"][0], 3.75)
        self.assertEqual(values["healer"]["target", "2,5795,1", "healBoost"][0], 7.5)
        self.assertEqual(audit["ordinary"] + audit["healBoost"], 40)
        self.assertEqual({e["time"] for e in events}, {1})

    def test_debt_clearing_share_keeps_the_same_single_budget(self):
        raid = RaidHealing()
        heal = BoostedHeal("heal", (("provider", "2,33484,1", .25),))
        raid.pay(1, "target", "healer", "debt", heal, 60, "playerApplied", absorb_active=True)
        _, audit = raid.score()
        self.assertEqual(audit["debtByOrigin"]["playerApplied"], 45)
        self.assertEqual(audit["healBoostByChannel"], {"debt": 15})
        self.assertEqual(audit["debt"] + audit["healBoost"], 60)
