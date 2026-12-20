"""东方未暝装备固伤只按实际伤害子技能归因。"""
import json
from pathlib import Path
import unittest

from data.DataContent import SingleDataSkill
from replayer import Name
from replayer.CombatTracker import BoostCounter, FIXED_EQUIPMENT_DAMAGE
from tests import test_target_boost_sources as targets


YELLOW_CHILDREN = ('1,40789,1', '1,42837,1', '1,38966,9', '1,38966,10', '1,38966,13', '1,38966,14')
ENCHANT_CHILDREN = ('1,37561,1', '1,37562,1')


def jcl_skill(skill, effective, time=1000):
    scheme, identifier, level = skill.split(',')
    event = SingleDataSkill()
    event.setByJcl(['', '16', '1797670156', str(time), '21',
        {'1': 'self', '2': 'boss', '3': '0', '4': scheme, '5': identifier,
         '6': level, '7': 'false', '9': {'0': '4000', '3': '6000', '13': str(effective)} if effective else {}}])
    return event


class DongfangFixedDamageTests(unittest.TestCase):
    def test_five_log_evidence_limits_mobile_support_to_observed_children(self):
        folder = Path(__file__).resolve().parents[1] / 'docs/160/evidence/dongfang10132/full-cycle'
        proof = json.loads((folder / 'fixed-damage-evidence.json').read_bytes())
        events = {row['ID']: row for row in proof['eventRows']}
        observed = proof['observations']
        expected = {(occ, skill) for occ in ('4mw', '8w', '24w', '212dw', '214w') for skill in ENCHANT_CHILDREN}
        expected.update({('2dw', '1,40789,1'), ('212dw', '1,38966,9')})
        self.assertEqual({(row['occ'], row['child']) for row in observed}, expected)
        self.assertEqual(sum(row['effectiveEvents'] for row in observed), 566)
        self.assertEqual(sum(row['damage'] for row in observed), 10775621)
        for row in observed:
            event = events[row['event']]
            self.assertEqual(row['wrapper'], '1,{SkillID},{SkillLevel}'.format(**event))
            self.assertEqual(row['wrapperDamage'], 0)
            self.assertEqual(row['matchingTargets'], row['events'])
            self.assertLess(row['minMedianMaxWrapperDelayMs'][-1], 62.5)
            counter = BoostCounter('self', row['occ'], 0, 5000,
                baseAttribute={'_raw': {'atAllTypeAttackPowerBase': 1000}},
                targetProfiles={'boss': targets.PROFILE})
            counter.addBoost('ap', {'atAllTypeAttackPowerBase': 200}, 'provider', 1, 0)
            counter.addBoost('game', {'atGamePlayDamageFinalCof': 256}, 'support', 1, 0)
            hit = jcl_skill(row['child'], row['commonDamage'][0][0])
            hit.fullResult = {next(iter(row['schools'])): str(hit.damageEff), '13': str(hit.damageEff)}
            rates = counter.getRateForEvent(hit, '装备伤害')
            self.assertEqual(set(rates), {'self', 'game'})
            self.assertAlmostEqual(rates['self']['rate'], .8)
            self.assertEqual(counter.skillCategory(row['wrapper'], '装备伤害'), 'all')
        for skill in proof['ordinarySkills']:
            self.assertEqual(skill['HasCriticalStrike'], '1')
            self.assertNotIn('1,%s,1' % skill['SkillID'], FIXED_EQUIPMENT_DAMAGE)

    def test_children_keep_only_final_pools_in_ranking_and_marginal_damage(self):
        tracker = targets.TargetBoostSourceTests().tracker('25人普通洛阳之战')
        counter = tracker.boostCounter['self']
        counter.addBoost('shoe', Name.BOOST_DICT['2,29524,10'], 'self', 1, 0)
        counter.addBoost('ordinary', {'atAllTypeAttackPowerBase': 200,
            'atAllTypeOvercomeBase': 3000, 'atAllTypeCriticalStrike': 3000, 'atStrainRate': 256,
            'atAllDamageAddPercent': 256, 'atDstNpcDamageCoefficient': 256}, 'tg', 1, 0)
        counter.addTargetBoost('boss', 'vulnerable', {'atPhysicsDamageCoefficient': 256,
            'atLunarDamageCoefficient': 256, 'atPhysicsShieldAdditional': -1000}, 'tg', 1, 0)
        counter.addBoost('activity', {'atActivityDamageFinalCof': 256}, 'fs', 1, 0)
        counter.addBoost('game', {'atGamePlayDamageFinalCof': 512}, 'fs2', 1, 0)
        counter.setSpecificSkill('zyhr', 'tg')
        counter.setSpecificSkill('mhsn', 'tg')
        for wrapper in ('1,40788,7', '1,42767,3', '1,42768,3', '1,38950,14'):
            tracker.recordSkill(jcl_skill(wrapper, 0))
        for skill in YELLOW_CHILDREN:
            event = jcl_skill(skill, 9000)
            tracker.recordSkill(event)
            for records in (tracker.rdpsCast, tracker.mrdpsCast):
                self.assertAlmostEqual(records['self'].skill[event.full_id]['sum'], 9000 / 1.875)
                self.assertEqual(records['tg'].skill, {})
            stats = tracker.marginalStats
            self.assertAlmostEqual(stats.support['fs']['activity', 'self', skill], 9000 / 5)
            self.assertAlmostEqual(stats.support['fs2']['game', 'self', skill], 9000 / 3)
            self.assertFalse(stats.support['tg'])

        counter.removeBoost('activity', 1500)
        counter.removeBoost('game', 1500)
        for skill in YELLOW_CHILDREN:
            event = jcl_skill(skill, 9000, 2000)
            tracker.recordSkill(event)
            self.assertAlmostEqual(tracker.rdpsCast['self'].skill[event.full_id]['sum'], 9000 / 1.875 + 9000)
        self.assertEqual(dict(stats.direct['self']), dict.fromkeys(YELLOW_CHILDREN, 18000))
        for records in (tracker.ndpsCast, tracker.mndpsCast, tracker.rdpsCast, tracker.mrdpsCast):
            total = sum(row['sum'] for player in records.values() for row in player.skill.values())
            self.assertAlmostEqual(total, 18000 * len(YELLOW_CHILDREN))

    def test_wujie_support_is_per_child_and_neighbors_stay_ordinary(self):
        self.assertEqual(FIXED_EQUIPMENT_DAMAGE, set(YELLOW_CHILDREN + ENCHANT_CHILDREN))
        neighbors = ('1,40788,7', '1,42767,3', '1,42768,3', '1,38950,14', '1,38966,8',
                     '1,38966,11', '1,38966,12', '1,38966,15', '1,40789,2', '1,42837,2',
                     '2,40789,1', '2,42837,1', '2,38966,14', '"1,38966,14', '1,40789,1"')
        for occ, allowed in (('3d', YELLOW_CHILDREN + ENCHANT_CHILDREN),
                             ('2dw', ENCHANT_CHILDREN + ('1,40789,1',)),
                             ('212dw', ENCHANT_CHILDREN + ('1,38966,9',)),
                             ('7pw', ENCHANT_CHILDREN + ('1,38966,14',)),
                             ('4mw', ENCHANT_CHILDREN), ('8w', ENCHANT_CHILDREN),
                             ('24w', ENCHANT_CHILDREN), ('214w', ENCHANT_CHILDREN),
                             ('3dw', ()), ('7mw', ())):
            counter = BoostCounter('self', occ, 0, 5000,
                baseAttribute={'_raw': {'atPhysicsAttackPowerBase': 1000}},
                targetProfiles={'boss': targets.PROFILE})
            counter.addBoost('ap', {'atAllTypeAttackPowerBase': 200}, 'provider', 1, 0)
            for skill in YELLOW_CHILDREN + ENCHANT_CHILDREN + neighbors:
                with self.subTest(occ=occ, skill=skill):
                    rates = counter.getRate('boss', skill, '装备伤害', 'Physics')
                    if skill in allowed:
                        self.assertEqual(rates, {'self': {'source': 'self', 'rate': 1.0}})
                    else:
                        self.assertGreater(rates['ap']['rate'], 0)


if __name__ == '__main__':
    unittest.main()
