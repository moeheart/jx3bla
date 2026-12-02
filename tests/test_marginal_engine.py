"""Counterfactual losses on the same JCL events as the ranking rDPS."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from replayer.CombatTracker import BoostCounter, MAX_SHAPLEY_EFFECTS
from replayer.MarginalStats import MarginalStats
from tests import test_heroic_equipment_events as equipment
from tests import test_target_boost_sources as targets


class MarginalEventTests(TestCase):
    def setUp(self):
        self.counter = BoostCounter('owner', '10t', 0, 10000,
            {'_raw': {'atSolarAttackPowerBase': 1000, 'atLunarAttackPowerBase': 1000}},
            targetProfiles={'boss': targets.PROFILE}, marginalPlayers={'owner', 'a', 'b', 'c'})
        self.stats = MarginalStats()

    def hit(self, skill='1,1,1', name='damage', damage=400, **kwargs):
        event = SimpleNamespace(time=1000, damageEff=damage, full_id=skill,
                                fullResult=kwargs.pop('fullResult', {'1': damage}),
                                target=kwargs.pop('target', 'boss'), **kwargs)
        ranking = self.counter.getRateForEvent(event, name)
        self.counter.recordMarginalHit(self.stats, event, name)
        return ranking

    def test_two_pools_one_provider_and_mixed_school(self):
        self.counter.addBoost('ap', {'atSolarAttackPowerPercent': 1024}, 'a', 1, 0)
        self.counter.addTargetBoost('boss', 'vuln', {'atSolarDamageCoefficient': 1024}, 'a', 1, 0)
        self.hit(fullResult={'1': 300, '3': 100})
        # Full solar = 4x, omitting both = 1x. The lunar quarter is unaffected.
        # Each symmetric effect gets half of 300 * (1 - 1/4).
        self.assertAlmostEqual(self.stats.support['a']['ap', 'owner', '1,1,1'], 112.5)
        self.assertAlmostEqual(self.stats.support['a']['vuln', 'owner', '1,1,1'], 112.5)
        self.assertAlmostEqual(self.stats.template_losses['owner']['a'], 225)
        with patch.object(self.counter, 'calculateCoeff', wraps=self.counter.calculateCoeff) as calc:
            self.hit(fullResult={'1': 300, '3': 100})
            calc.assert_not_called()
            self.counter.removeTargetBoost('boss', 'vuln', 2000)
            self.hit(fullResult={'1': 300, '3': 100})
            self.assertEqual(calc.call_count, 2)
        self.assertAlmostEqual(self.stats.template_losses['owner']['a'], 600)

    def test_channels_with_duplicate_instances_and_signed_losses(self):
        for slot in (1, 2):
            self.counter.addBoost('ap', {'atSolarAttackPowerPercent': 512}, 'a', 1, 0,
                                  instance=('slot', slot))
        self.counter.addTargetBoost('boss', 'harm', {'atSolarDamageCoefficient': -512}, 'b', 1, 0)
        self.counter.addBoost('environment', {'atAllDamageAddPercent': 100}, '*环境增益', 1, 0)
        self.hit()
        self.assertAlmostEqual(self.stats.support['a']['ap', 'owner', '1,1,1'], 200)
        self.assertAlmostEqual(self.stats.support['b']['harm', 'owner', '1,1,1'], -400)
        self.assertNotIn('*环境增益', self.stats.support)

    def test_panel_reuse_preserves_target_source_stack_and_base(self):
        counter = self.counter
        counter.targetProfiles['add'] = targets.PROFILE
        attack = {'atSolarAttackPowerBase': 1000}
        counter.addBoost('ap', attack, 'a', 1, 0)
        with patch.object(counter.attributeData, 'getFinalAttrib', wraps=counter.attributeData.getFinalAttrib) as build:
            first = self.hit()
            builds = build.call_count
            counter.addTargetBoost('add', 'vuln', {'atSolarDamageCoefficient': 1024}, 'c', 1, 0)
            self.assertIn('vuln', self.hit(target='add'))
            self.assertNotIn('vuln', first)
            self.assertEqual(build.call_count, builds)

            counter.addBoost('ap', attack, 'b', 1, 0)
            self.assertEqual(self.hit()['ap']['source'], 'b')
            self.assertEqual(build.call_count, builds)
            counter.addBoost('ap', attack, 'b', 2, 0)
            self.assertGreater(self.hit()['ap']['rate'], first['ap']['rate'])
            self.assertGreater(build.call_count, builds)

            counter.addBoost('ap', attack, 'a', 1, 0)
            counter.attributeData.baseAttrib['_raw']['atSolarAttackPowerBase'] *= 2
            counter.SetUpdateFlag()
            self.assertLess(self.hit()['ap']['rate'], first['ap']['rate'])

    def test_two_capped_increments_can_have_no_individual_removal_loss(self):
        self.counter.attributeData.baseAttrib['_raw']['atSolarCriticalStrikeBaseRate'] = 9500
        for key in ('first', 'second'):
            self.counter.addBoost(key, {'atSolarCriticalStrikeBaseRate': 500}, 'a', 1, 0)
        self.hit()
        losses = self.stats.support['a']
        self.assertGreater(losses['first', 'owner', '1,1,1'], 0)
        self.assertAlmostEqual(losses['first', 'owner', '1,1,1'], losses['second', 'owner', '1,1,1'])
        self.counter.addBoost('third', {'atSolarCriticalStrikeBaseRate': 500}, 'b', 1, 0)
        self.stats = MarginalStats()
        self.hit()
        self.assertFalse(self.stats.support['a'])
        self.assertFalse(self.stats.support['b'])

    def test_redundant_external_crit_follows_the_ranking_denominator(self):
        self.counter.attributeData.baseAttrib['_raw']['atSolarCriticalStrikeBaseRate'] = 9500
        self.counter.addBoost('first', {'atSolarCriticalStrikeBaseRate': 500}, 'a', 1, 0)
        self.counter.addBoost('second', {'atSolarCriticalStrikeBaseRate': 1000}, 'b', 1, 0)
        rates = self.hit()
        self.assertEqual(set(rates), {'self'})
        own = rates['self']['rate']
        self.assertAlmostEqual(own, (1 + 0.95 * 0.75) / 1.75)
        self.assertAlmostEqual(rates['self']['unassignedRate'], 1 - own)
        mixed = self.hit(fullResult={'1': 100, '3': 300})
        self.assertAlmostEqual(mixed['self']['unassignedRate'], (1 - own) / 4)
        self.counter.addTargetBoost('boss', 'vulnerability', {'atSolarDamageCoefficient': 256}, 'c', 1, 0)
        rates = self.hit()
        self.assertEqual(set(rates), {'self', 'vulnerability'})
        self.assertAlmostEqual(rates['self']['rate'], own / 1.25)
        self.assertNotIn('unassignedRate', rates['self'])
        self.assertAlmostEqual(rates['vulnerability']['rate'], 1 - own / 1.25)
        self.assertFalse(self.stats.support['a'])
        self.assertFalse(self.stats.support['b'])

    def test_oversized_detail_keeps_whole_provider_loss(self):
        count = MAX_SHAPLEY_EFFECTS + 1
        for i in range(count):
            self.counter.addBoost(str(i), {'atSolarAttackPowerBase': 100}, 'a', 1, 0)
        self.hit()
        ledger = self.stats.support['a']
        self.assertEqual(set(ledger), {('同源团辅合计', 'owner', '1,1,1')})
        self.assertAlmostEqual(sum(ledger.values()), 400 * count / (10 + count))

    def test_only_exact_proc_uses_fixed_pools_and_skips_same_provider_numeric_credit(self):
        self.counter.setSpecificSkill('zyhr', 'a')
        self.counter.addBoost('ap', {'atSolarAttackPowerPercent': 1024}, 'c', 1, 0)
        self.counter.addBoost('final', {'atGamePlayDamageFinalCof': 1024}, 'a', 1, 0)
        self.counter.addBoost('activity', {'atActivityDamageFinalCof': 1024}, 'b', 1, 0)
        self.counter.addTargetBoost('boss', 'vuln', {'atSolarDamageCoefficient': 1024}, 'c', 1, 0)
        rates = self.hit('"1,29532,1"', '逐云寒蕊')
        self.assertEqual(set(rates), {'self', 'activity', 'final', '1,29532,1'})
        self.assertEqual(self.stats.support['a'], {('trigger:1,29532,1', 'owner', '1,29532,1'): 400})
        self.assertAlmostEqual(self.stats.support['b']['activity', 'owner', '1,29532,1'], 200)
        self.assertFalse(self.stats.support['c'])
        self.assertFalse(self.stats.template_damage)
        for neighbor in ('1,27789,1', '1,29532,2', '2,29532,1', '"1,29532,1'):
            rates = self.hit(neighbor, '逐云寒蕊')
            self.assertIn('ap', rates)
            self.assertIn('vuln', rates)
            self.assertNotIn('1,29532,1', rates)

    def test_trigger_change_missing_trigger_and_missing_target(self):
        self.counter.setSpecificSkill('mhsn', 'a')
        self.hit('1,21827,1', '相知·玉简')
        self.counter.setSpecificSkill('mhsn', 'b')
        self.assertEqual(self.hit('1,21827,1')['1,21827,1']['source'], 'b')
        self.hit('1,21827,1', target='unknown')
        self.counter.setSpecificSkill('mhsn', '0')
        self.hit('1,21827,1')
        self.hit(target='unknown')
        self.assertEqual(self.stats.direct['owner']['1,21827,1'], 1600)
        self.assertEqual(self.stats.support['a']['trigger:1,21827,1', 'owner', '1,21827,1'], 400)
        self.assertEqual(self.stats.support['b']['trigger:1,21827,1', 'owner', '1,21827,1'], 800)
        self.assertEqual(self.stats.unmodeled_damage, 1200)
        self.assertEqual(self.stats.template_damage['owner'], 400)
        self.assertEqual(self.stats.template_unmodeled['owner'], 400)

    def test_reflection_counted_once_and_excluded_from_template(self):
        tracker = targets.TargetBoostSourceTests().tracker(targets.MAPS[0])
        event = equipment.HeroicEquipmentEventTests().reflection(amount=123)
        tracker.recordSkill(event)
        tracker.recordSkill(event)
        self.assertEqual(tracker.marginalStats.direct['self'], {'7,1,45532,3': 123})
        self.assertFalse(tracker.marginalStats.template_damage)
