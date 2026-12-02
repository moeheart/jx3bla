import math
import unittest

from replayer.RaidHealing import RaidHealing, window_denominator


class SignedHealingWindowTest(unittest.TestCase):
    def score(self, positive, direct=0, ceiling=0):
        raid = RaidHealing()
        raid.hit(0, 'target', 100, 90, 90, {}, {})
        raid.pay(1, 'target', 'source', 'ordinary', 'heal', positive)
        raid.window_debit(2, 'target', 'source', 'directHpLoss', 'cost', direct)
        raid.window_debit(3, 'target', 'source', 'maxHpLoss', 'ceiling', ceiling)
        raid.hit(4, 'target', 100, 50, 50, {}, {})
        windows = []
        _, audit = raid.score(on_window=windows.append)
        return windows[0], audit

    def test_numerator_only_loss_does_not_change_positive_unit_price(self):
        for cost in (0, 60, 100, 200):
            with self.subTest(cost=cost):
                row, audit = self.score(100, ceiling=cost)
                self.assertEqual(row['denominator'], 100)
                self.assertEqual(audit['ordinary'], 40)
                self.assertAlmostEqual(audit['maxHpLoss'], -cost * .4)
                self.assertAlmostEqual(row['assigned'], (100-cost)*.4)

    def test_direct_cost_sign_continuity_bounds_and_endpoints(self):
        for p, d in ((0, 0), (0, 40), (100, 0), (100, 20), (100, 99.9999),
                     (100, 100), (100, 100.0001), (100, 160), (100, 1e8)):
            with self.subTest(p=p, d=d):
                row, audit = self.score(p, d, ceiling=15)
                overlap = 2*p*d/(p+d) if p+d else 0
                denom = math.hypot(p-d, overlap)
                self.assertAlmostEqual(row['denominator'], denom)
                rate = 40 / denom if denom else 0
                self.assertAlmostEqual(audit['ordinary'], p*rate)
                self.assertAlmostEqual(audit['directHpLoss'], -d*rate)
                self.assertAlmostEqual(audit['maxHpLoss'], -15*rate)
                self.assertLessEqual(abs((p-d)*rate), 40+1e-9)
                if p or d:
                    self.assertLessEqual(rate, math.sqrt(2)*40/max(p,d))
                self.assertEqual(denom, window_denominator(d,p))
        self.assertAlmostEqual(window_denominator(100, 100-1e-7),
                               window_denominator(100, 100+1e-7), places=6)
