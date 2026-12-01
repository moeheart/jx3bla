import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from data.DataContent import SingleDataSkill
from replayer.JclTimingHps import JclTimingHps
from replayer.RaidProtection import meihua_capacity, shield_capacity
from test_jcl_timing_hps import action, buff


class RaidProtectionTests(unittest.TestCase):
    def setUp(self):
        self.adapter = JclTimingHps(Mock(), {'healer', 'other', 'target'}, [])
        self.adapter.health_snapshots['target'] = [(0, 0, 1024)]

    def grant(self, skill, owner, slot, frame, **fields):
        self.adapter.buff(buff(skill, owner, slot, frame, **fields))

    def absorb(self, frame, amount, schools=()):
        return self.adapter._raid_shield(action(frame, {}), amount, schools)

    def resist(self, frame, damage):
        return self.adapter._raid_mitigation(action(frame, {}), [('Solar', damage)], 0)

    def test_newest_tied_strongest_additive_and_team_flag(self):
        self.grant('2,33086,30', 'healer', 1, 1)
        self.grant('2,33086,30', 'other', 2, 1)
        self.grant('2,33086,30', 'healer', 1, 2)  # 同一实例无变化的回报不抢占
        self.grant('2,33086,15', 'target', 3, 3)
        self.grant('2,31981,1', 'healer', 4, 4)
        self.grant('2,2573,1', 'target', 5, 5)
        saved, shares = self.resist(6, 1024 - 307 - 51 - 307)
        self.assertEqual(saved, 307 + 51 + 307)
        self.assertEqual(shares, {('other', '2,33086,30'): 307, ('healer', '2,31981,1'): 51})
        self.assertEqual(self.adapter.audit['raidMitigationTeam'], 307)
        self.grant('2,33086,30', 'other', 2, 7, stack=0, delete=True)
        self.assertIn(('healer', '2,33086,30'), self.resist(8, 359)[1])

    def test_same_frame_reversed_parent_resolves_to_wu_longkui_once(self):
        child = buff('2,70173,30', 'healer', 11, 10, dataType='Buff')
        parent = buff('2,70546,2', 'healer', 10, 10, dataType='Buff')
        self.adapter.index_health([child, parent])
        self.adapter.health_snapshots['target'] = [(0, 0, 1024)]
        self.adapter.buff(child)
        self.adapter.buff(parent)
        self.assertEqual(self.absorb(11, 40), {('healer', '2,70546,2'): 40})
        self.assertEqual(len(self.adapter.shields['target']), 1)

    def test_expired_slot_does_not_consume_the_other_schools_or_timing_reduction(self):
        self.grant('2,33086,55', 'other', 1, 1, end=2)
        self.grant('2,33086,30', 'healer', 2, 1)
        saved, shares = self.adapter._raid_mitigation(action(3, {}), [('Solar', 717), ('Physics', 717)], 0)
        self.assertEqual((saved, shares), (614, {('healer', '2,33086,30'): 614}))

    def test_tongmeng_adjusts_actual_20398_before_fifo(self):
        self.adapter.longkui_talents['healer'] = {'28700'}
        self.grant('2,20398,1', 'healer', 1, 1)
        self.grant('2,4244,1', 'other', 2, 1)
        self.assertEqual(self.absorb(2, 320), {('healer', '2,20398,1'): 308, ('other', '2,4244,1'): 12})

    def test_fifo_consumes_partial_and_drains_both_sources_once(self):
        self.grant('2,4244,1', 'other', 2, 1)  # 8 + 1024 * 102/1024 = 110
        self.grant('2,20398,1', 'healer', 1, 2)
        self.assertEqual(self.absorb(3, 30), {('other', '2,4244,1'): 30})
        self.grant('2,4244,1', 'other', 2, 4, end=101)
        self.assertEqual(self.absorb(5, 150), {('other', '2,4244,1'): 80, ('healer', '2,20398,1'): 70})
        self.assertEqual(self.absorb(6, 4), {('healer', '2,20398,1'): 4})
        self.assertEqual(self.adapter.raid_shield_estimates, {('other', '2,4244,1'), ('healer', '2,20398,1')})

    def test_meihua_credits_only_spent_initial_then_excludes_refill_even_in_overlap(self):
        panel = {'治疗': 7200, '会心': .2, '会心效果': 1.8}
        self.adapter.shield_panels = {'healer': panel}
        self.grant('2,9334,1', 'healer', 1, 1)
        self.grant('2,20398,1', 'other', 2, 2)
        initial = meihua_capacity(panel, None)
        self.assertEqual(self.absorb(3, initial - 100), {('healer', '2,9334,1'): initial - 100})
        self.adapter.skill(action(4, {'6': 250, '14': 50}), False)
        self.assertEqual(self.absorb(5, 330), {('healer', '2,9334,1'): 100, ('other', '2,20398,1'): 30})
        self.assertEqual(self.adapter.audit['raidShieldMeihuaFillExcluded'], 200)
        self.assertEqual(self.adapter.audit['raidShieldUnresolved'], 0)
        self.adapter.skill(action(6, {'9': 50}), False)
        score_hit = self.adapter.scorer.hit.call_args
        self.assertEqual(score_hit.args[3], {('other', '2,20398,1'): 50})
        self.assertEqual(self.adapter.raid.segments[-1][-1][-1].protection,
                         [(6 * 63, 'other', 'shield', '2,20398,1', 50)])

    def test_missing_attributes_use_only_demonstrable_initial_shield(self):
        self.grant('2,9334,1', 'healer', 1, 1)
        self.assertEqual(self.absorb(2, 40), {('healer', '2,9334,1'): 40})
        self.adapter.skill(action(3, {'6': 30}), False)
        self.assertEqual(self.absorb(4, 50), {('healer', '2,9334,1'): 20})
        self.grant('2,20398,1', 'other', 4, 4)
        self.assertFalse(self.absorb(5, 10))
        self.assertEqual(self.adapter.audit['raidShieldUnresolved'], 10)

    def test_school_restriction_and_broken_shield_before_hit_retained_one_frame(self):
        self.grant('2,307,1', 'healer', 1, 1)
        self.grant('2,20398,1', 'other', 2, 2)
        self.grant('2,307,1', 'healer', 1, 3, delete=True, stack=0)
        self.assertEqual(self.absorb(3, 10, ['Physics']), {('healer', '2,307,1'): 3, ('other', '2,20398,1'): 7})
        self.assertEqual(self.absorb(4, 50, ['Solar']), {('other', '2,20398,1'): 50})

    def test_logged_critical_binds_by_recipient_and_caster(self):
        s = SingleDataSkill()
        s.setByJcl(['0','10','0','630','21',
                    {'1':'healer','2':'target','3':'0','4':'1','5':'15054','6':'25','7':'true','9':{}}])
        panel = {'治疗': 6000, '会心': .5, '会心效果': 2}
        self.adapter.shield_panels = {'healer': panel}
        other = NS(**dict(vars(s), target='other', isCritical=False))
        self.adapter.index_health([s, other])
        self.grant('2,9334,1', 'healer', 1, 11)
        self.assertEqual(self.adapter.shields['target'][1]['raidShield'].capacity, meihua_capacity(panel, s))
        self.assertEqual(meihua_capacity(panel, s), 2 * meihua_capacity(panel, other))
        tianyin = NS(id='44413', level=25, isCritical=False)
        self.assertEqual(meihua_capacity(panel, tianyin), int(1.9 * meihua_capacity(panel, None)))
        self.assertIsNone(shield_capacity('2,20398,1', None, None, None))
