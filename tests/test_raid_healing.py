import random
import unittest
from collections import defaultdict
from types import SimpleNamespace

from replayer.RaidHealing import RaidHealing, damage_layers
from replayer.Ziku import ZikuGrant


def enumerate_windows(damages, max_hp):
    """Chapter 79's cumulative definition, evaluated separately for every start."""
    windows = []
    for start, first_damage in enumerate(damages):
        total = previous = 0
        for stop in range(start, len(damages)):
            total += damages[stop]
            due = min(first_damage, max(0, total - max_hp))
            if due > previous:
                windows.append((start, stop, due - previous))
            previous = due
    return windows


def enumerate_credit(damages, payments, max_hp):
    """Directly split each window among its raw healing events, with no HP replay."""
    points = defaultdict(float)
    windows = {}
    for start, stop, weight in enumerate_windows(damages, max_hp):
        events = [event for cell in payments[start:stop] for event in cell]
        supply = sum(amount for _, _, amount in events)
        windows[start, stop] = (weight, supply)
        for _, skill, amount in events:
            points[skill] += weight * amount / supply
    return points, windows


def score(damages, payments, cap=100):
    raid = RaidHealing()
    for i, damage in enumerate(damages):
        raid.hit(1000 * i, 'p', cap, damage, damage, {}, {})
        for caster, skill, amount in payments[i]:
            raid.pay(1000 * i + 100, 'p', caster, 'ordinary', skill, amount)
    credits, windows = [], []
    totals, audit = raid.score(on_credit=credits.append, on_window=windows.append)
    return totals, audit, credits, windows


class RaidHealingTest(unittest.TestCase):
    def test_five_hits_from_the_chapter(self):
        damages = [30] * 5
        self.assertEqual(list(damage_layers(damages, 100)), [(0, 3, 20), (0, 4, 10), (1, 4, 20)])
        totals, audit, _, windows = score(damages, [[('a', 'first', 20)], [], [], [('b', 'fourth', 10)], []])
        self.assertEqual([(w['required'], w['budget'], w['supply']) for w in windows],
                         [(20, 20, 20), (10, 10, 30), (20, 20, 10)])
        self.assertAlmostEqual(totals['a']['p', 'first', 'ordinary'][0], 20 + 10 * 2 / 3)
        self.assertAlmostEqual(totals['b']['p', 'fourth', 'ordinary'][0], 20 + 10 / 3)
        self.assertEqual(audit['budget'], 50)

    def test_threshold_and_partially_due_hit(self):
        for last, expected in ((39, []), (40, []), (41, [(0, 1, 1)])):
            with self.subTest(last=last):
                self.assertEqual(list(damage_layers([60, last], 100)), expected)
        for damage, budget in (([30, 30, 30, 10], 0), ([30, 30, 30, 70], 60)):
            _, audit, _, _ = score(damage, [[], [], [('a', 'only', 1)], []])
            self.assertEqual(audit['budget'], budget)
            self.assertEqual(audit['ordinary'], budget)

    def test_raw_amounts_ignore_personal_deficit_and_give_credit_per_event(self):
        # At 60 damage, both of a's spells together exceed the missing health.
        cell = [('a', 'small', 20), ('a', 'large', 100), ('b', 'other', 40)]
        for events in (cell, list(reversed(cell))):
            totals, audit, _, _ = score([60, 60], [events, []])
            self.assertEqual(totals['a']['p', 'small', 'ordinary'], [2.5, 1])
            self.assertEqual(totals['a']['p', 'large', 'ordinary'], [12.5, 1])
            self.assertEqual(totals['b']['p', 'other', 'ordinary'], [5, 1])
            self.assertEqual(audit['ordinary'], 20)

    def test_empty_windows_and_healing_after_last_hit(self):
        _, audit, credits, windows = score([30] * 5, [[], [], [], [('b', 'fourth', 5)], [('a', 'late', 1000)]])
        self.assertEqual([(w['supply'], w['assigned']) for w in windows], [(0, 0), (5, 10), (5, 20)])
        self.assertEqual([(e['caster'], e['points']) for e in credits], [('b', 30)])
        self.assertEqual((audit['budget'], audit['unclaimed'], audit['ordinary']), (50, 20, 30))

    def test_long_gap_and_tail(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 60, 60, {}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'skill', 80)
        raid.pay(59000, 'p', 'b', 'ordinary', 'skill', 80)
        raid.hit(60000, 'p', 100, 60, 60, {}, {})
        raid.pay(60001, 'p', 'late', 'ordinary', 'skill', 1000)
        credits = []
        _, audit = raid.score(on_credit=credits.append)
        self.assertEqual({r['caster']: r['points'] for r in credits}, {'a': 10, 'b': 10})
        self.assertEqual(audit['budget'], 20)

    def test_same_timestamp_follows_hit_order_and_targets_are_separate(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 60, 60, {}, {})
        raid.hit(0, 'q', 100, 30, 30, {}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'before', 2)
        raid.hit(1, 'p', 100, 50, 50, {}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'after', 3)
        raid.pay(1, 'q', 'a', 'ordinary', 'before', 15)
        raid.hit(2, 'q', 100, 80, 80, {}, {})
        totals, _ = raid.score()
        self.assertEqual(dict(totals['a']), {('p', 'before', 'ordinary'): [10, 1],
                                             ('q', 'before', 'ordinary'): [10, 1]})

    def test_gross_damage_opens_one_window_for_shields_mitigation_and_healing(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 30, 60, {'s': 20}, {'m': 10})
        raid.pay(3, 'p', 'd', 'debt', 'skill', 10)
        raid.pay(5, 'p', 'h', 'ordinary', 'heal', 40)
        raid.hit(10, 'p', 100, 30, 60, {'s': 20}, {'m': 10})
        raid.pay(11, 'p', 'late', 'debt', 'skill', 30)
        credits, windows = [], []
        _, audit = raid.score(on_credit=credits.append, on_window=windows.append)
        self.assertEqual([(w['budget'], w['supply']) for w in windows], [(20, 80)])
        self.assertEqual({(p['caster'], p['time']): p['points'] for p in credits},
                         {('s', 0): 5, ('m', 0): 2.5, ('d', 3): 2.5, ('h', 5): 10})
        self.assertEqual(audit['unclaimed'], 0)

    def test_fully_absorbed_hit_opens_a_cell_and_unassigned_shield_keeps_its_share(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 0, 100, {'shield': 40}, {})
        raid.pay(1, 'p', 'h', 'ordinary', 'heal', 100)
        self.assertEqual(raid.score()[1]['budget'], 0)
        raid.hit(2, 'p', 100, 50, 50, {}, {})
        windows = []
        totals, audit = raid.score(on_window=windows.append)
        self.assertEqual((audit['shield'], audit['ordinary'], audit['unclaimed']), (10, 25, 15))
        self.assertEqual((windows[0]['supply'], windows[0]['budget'], windows[0]['assigned']), (200, 50, 35))
        self.assertEqual(set(totals), {'shield', 'h'})

    def test_overcap_rescue_and_later_window_use_each_protection_packet_once(self):
        raid = RaidHealing()
        # Gross 150 would exceed full health by 50. Of 100 prevented, 20
        # shield and 40 mitigation have owners, and 40 have no attributable owner.
        raid.hit(0, 'p', 100, 50, 150, {'s': 20}, {'m': 40})
        raid.pay(1, 'p', 'h', 'ordinary', 'heal', 50)
        totals, audit = raid.score()
        self.assertEqual((audit['budget'], audit['shield'], audit['mitigation'], audit['unclaimed']), (50, 10, 20, 20))
        self.assertNotIn('h', totals)
        raid.hit(2, 'p', 100, 60, 60, {}, {})
        credits, windows = [], []
        totals, audit = raid.score(on_credit=credits.append, on_window=windows.append)
        self.assertEqual([(w['start'], w['end'], w['budget'], w['supply']) for w in windows],
                         [(0, 0, 50, 100), (0, 2, 60, 100)])
        self.assertEqual((audit['shield'], audit['mitigation'], audit['ordinary'], audit['unclaimed']),
                         (16, 32, 30, 32))
        self.assertEqual(audit['budget'], 150 + 60 - 100)
        self.assertEqual(sorted((e['amount'], e['points']) for e in credits), [(20,16), (40,32), (50,30)])

    def test_absorb_activates_real_wound_without_inventing_a_hit_or_protection(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 60, 65, {'s': 5}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'before', 30)
        raid.absorb(2, 'p', 100, 70)
        raid.pay(3, 'p', 'b', 'ordinary', 'late', 200)
        windows = []
        totals, audit = raid.score(on_window=windows.append)
        self.assertEqual((audit['physicalBudget'], audit['physicalWindows'], audit['budget']), (0, 0, 35))
        self.assertEqual((audit['shield'], audit['lethalSingleHits'], audit['missingHealthHits']), (5, 0, 0))
        self.assertEqual(totals['a']['p', 'before', 'ordinary'], [30, 1])
        self.assertNotIn('b', totals)
        self.assertEqual([(w['start'], w['end']) for w in windows], [(0, 2)])

    def test_absorb_wound_prices_the_known_grant_and_leaves_an_unknown_hp_target_unscored(self):
        raid = RaidHealing()
        for cap, target in ((100, 'p'), (None, 'q')):
            raid.absorb(10, target, cap, 80)
            grant = ZikuGrant(10, 's', '2,20399,4', 1, paid=6)
            raid.ziku(10, target, grant, absorb_active=True, frame=10, unit=6)
            raid.clear_ziku(11, target, 'a', '清除', 'playerApplied', [(grant, 6)])
            raid.pay(11, target, 'a', 'debt', '清除', 13, 'unknown')
            raid.pay(12, target, 'a', 'ordinary', 'unused', 9000)
            raid.absorb(13, target, cap, 1000)
            raid.pay(14, target, 'b', 'debt', 'unknown', 20)
        credits = []
        totals, audit = raid.score(on_credit=credits.append)
        # 6 of each [8] pays the witnessed cost. Only the other 13 and
        # the regular 9,000 supply the 80-point window on the known-HP target.
        self.assertAlmostEqual(audit['debt'], 80 * 19 / 9013)
        self.assertAlmostEqual(audit['ordinary'], 80 * 9000 / 9013)
        self.assertAlmostEqual(audit['ziku'], -80 * 6 / 9013)
        self.assertEqual((audit['budget'], audit['windows'], audit['lethalSingleHits']), (80, 1, 0))
        self.assertEqual([(r['target'], r['time']) for r in credits if r['channel'] == 'ziku'], [('p', 10)])
        self.assertNotIn('b', totals)

    def test_physical_and_absorb_activation_settle_one_payment_once(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 60, 60, {}, {})
        raid.absorb(1, 'p', 100, SimpleNamespace(amount=None))
        raid.pay(2, 'p', 'a', 'debt', 'clear', 20, 'playerApplied', absorb_active=9)
        raid.hit(3, 'p', 100, 50, 50, {}, {})
        totals, audit = raid.score()
        # 9 direct settlement plus 10 allocated from the window (11 raw supply).
        self.assertEqual(totals['a']['p', 'clear', 'debt'][0], 19)
        self.assertEqual(audit['debtByOrigin']['playerApplied'], 19)
        self.assertEqual((audit['physicalBudget'], audit['budget']), (10, 10))

    def test_absorb_capacity_resolved_after_recording_preserves_segments(self):
        raid = RaidHealing()
        opening = SimpleNamespace(amount=0)
        raid.hit(0, 'p', 100, 84, 84, {}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'first', 1)
        raid.absorb(2, 'p', 100, opening)
        self.assertEqual(raid.score()[1]['budget'], 0)
        opening.amount = 30
        self.assertEqual(raid.score()[1]['budget'], 14)
        raid.reset('p')
        raid.absorb(3, 'p', 100, 200)
        self.assertEqual(raid.score()[1]['budget'], 14)

    def test_boundaries(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 80, 80, {}, {})
        raid.pay(1, 'p', 'a', 'ordinary', 'a', 10)
        raid.reset('p')
        raid.hit(2, 'p', 100, 90, 90, {}, {})
        raid.pay(3, 'p', 'a', 'ordinary', 'a', 10)
        raid.hit(4, 'p', 101, 30, 30, {}, {})
        raid.hit(5, 'p', 101, 101, 101, {}, {})
        raid.hit(6, 'p', None, 20, 20, {}, {})
        _, audit = raid.score()
        self.assertEqual(audit['ordinary'], 0)
        self.assertEqual(audit['missingHealthHits'], 1)
        self.assertEqual(audit['lethalSingleHits'], 1)

    def test_a_lethal_single_hit_cannot_activate_preceding_safe_protection(self):
        raid = RaidHealing()
        raid.hit(0, 'p', 100, 5, 15, {'s': 10}, {})
        raid.pay(1, 'p', 'd', 'debt', 'skill', 8)
        raid.hit(2, 'p', 100, 100, 100, {}, {})
        _, audit = raid.score()
        self.assertEqual((audit['debt'], audit['shield'], audit['ordinary']), (0, 0, 0))

    def test_protection_matches_equivalent_ordinary_heals_across_overlapping_windows(self):
        raid = RaidHealing()
        gross = [60, 35, 80, 50, 65]
        shield = [60, 0, 16, 0, 40]
        mitigation = [0, 12, 24, 0, 10]
        heal = [20, 0, 30, 25, 100]
        cells = []
        for i, damage in enumerate(gross):
            skills = ['%s-%d' % (kind, i) for kind in ('shield', 'mitigation', 'heal')]
            raid.hit(i, 'p', 100, damage - shield[i] - mitigation[i], damage,
                     {('s', skills[0]): shield[i]}, {('m', skills[1]): mitigation[i]})
            raid.pay(i, 'p', 'h', 'ordinary', skills[2], heal[i])
            cells.append([(owner, skill, amount) for owner, skill, amount in
                          zip('smh', skills, (shield[i], mitigation[i], heal[i])) if amount])
        expected, _ = enumerate_credit(gross, cells, 100)
        credits = []
        _, audit = raid.score(on_credit=credits.append)
        self.assertEqual({p['skill'] for p in credits}, set(expected))
        for p in credits:
            self.assertAlmostEqual(p['points'], expected[p['skill']])
        self.assertAlmostEqual(sum(expected.values()), sum(gross) - 100)
        self.assertAlmostEqual(audit['ordinary'] + audit['shield'] + audit['mitigation'], audit['budget'])

    def test_optimized_score_against_chapter_definition(self):
        rng = random.Random(8512)
        for case in range(200):
            max_hp = rng.randrange(2, 101)
            damages = [rng.randrange(1, 4 * max_hp) / 4 for _ in range(rng.randrange(1, 24))]
            payments = [[(rng.choice('abc'), f'{i}-{j}', rng.randrange(1, 1600) / 8)
                         for j in range(rng.randrange(5))] for i in range(len(damages))]
            with self.subTest(case=case):
                expected, reference = enumerate_credit(damages, payments, max_hp)
                totals, audit, credits, windows = score(damages, payments, max_hp)
                actual = {e['skill']: e['points'] for e in credits}
                self.assertEqual(len(actual), len(credits))
                self.assertEqual(actual.keys(), expected.keys())
                for skill, value in expected.items():
                    self.assertAlmostEqual(actual[skill], value)
                observed = {(w['start'] // 1000, w['end'] // 1000): (w['budget'], w['supply'])
                            for w in windows}
                self.assertEqual(observed, reference)
                self.assertEqual(len(windows), len(reference))
                for w in windows:
                    self.assertEqual(w['required'], w['budget'])
                    self.assertEqual(w['assigned'], w['budget'] if w['supply'] else 0)
                allocated = sum(v[0] for caster in totals.values() for v in caster.values())
                self.assertAlmostEqual(allocated, sum(expected.values()))
                self.assertAlmostEqual(audit['ordinary'], allocated)
                self.assertAlmostEqual(audit['ordinary'] + audit['unclaimed'], audit['budget'])
                self.assertAlmostEqual(audit['budget'], max(0, sum(damages) - max_hp))
