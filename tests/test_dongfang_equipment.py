"""东方未暝 10132 开荒样本，保留未知参数、未核悟端与旧版战斗的边界。"""
import hashlib
import json
import unittest

from data.DataContent import SingleDataBuff
from equip.AttributeDisplay import AttributeDisplay
from equip.CangshengAttributeData import calculate_attributes
from equip.EquipmentEffects import effect_catalogue, effect_key, resolve_equipment_effects
from release.EquipmentEffectGenerator import (
    DONGFANG_EVIDENCE, HEROIC_EVIDENCE, LATEST_HEROIC_EVIDENCE, build_catalogue,
)
from replayer import Name
from tests import test_formal_server_buffs as fixtures
from tests.test_cangsheng_equipment import equipment_text
from tools.Names import EQUIPMENT_10090, LUOYANG_FIRST_NERF


def evidence(name):
    return json.loads((DONGFANG_EVIDENCE / (name + '.json')).read_bytes())


def buff(identifier, level, stack=1, time=1000):
    event = SingleDataBuff()
    event.setByJcl(['0', '0', '0', str(time), '13', {
        '1': 'target', '2': 'false' if stack else 'true', '3': '17', '4': 'true',
        '5': str(identifier), '6': str(stack), '7': '0', '9': str(level),
        '10': 'target', '11': 'true'}])
    return event


class DongfangEquipmentTests(unittest.TestCase):
    def test_audited_gear_and_exact_scopes(self):
        old = build_catalogue(supplemental=(HEROIC_EVIDENCE, LATEST_HEROIC_EVIDENCE))
        previous = {effect_key(row): row for row in old['effects']}
        observations = evidence('observations')['effects']
        seen = {effect_key(row) for row in observations}
        reviewed = {effect_key(row) for category in ('event', 'yellow', 'recipe', 'script')
                    for row in evidence(category + '-models')}
        self.assertEqual((len(seen), len(seen - previous.keys()), len(seen & previous.keys())), (74, 53, 21))
        self.assertEqual(reviewed - seen, {('atSkillEventHandler', str(i), '0')
                                          for i in (3295, 3301, 3302, 3305, 3306, 3307, 3330)})
        self.assertFalse(seen - reviewed)
        initial = build_catalogue(supplemental=(HEROIC_EVIDENCE, LATEST_HEROIC_EVIDENCE, DONGFANG_EVIDENCE))
        initial_keys = {effect_key(row) for row in initial['effects']}
        self.assertEqual(len(initial_keys), 265)
        audit = evidence('full-cycle/observations')
        raw = (json.dumps(initial, ensure_ascii=False, indent=2) + '\n').encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), audit['baseline']['catalogueSha256'])
        more = audit['effects']
        added = {effect_key(row) for row in more}
        self.assertEqual((len(added), len(added - initial_keys), len(added & initial_keys)), (90, 52, 38))
        self.assertEqual(added, {effect_key(row) for category in ('event', 'recipe', 'script')
                                 for row in evidence('full-cycle/' + category + '-models')})
        scopes = {key: set(row.get('wujieOccupations', [])) for key, row in previous.items()}
        for row in observations + more:
            key = effect_key(row)
            effect = dict(row, source='test', warning='unverified')
            for occ in row['occupations']:
                with self.subTest(key=key, occ=occ['occ']):
                    matched, unknown, _ = resolve_equipment_effects([effect], occ['occ'])
                    self.assertEqual((len(matched), unknown), (1, set()))
                    for changed in (dict(effect, value1='unknown'), dict(effect, value2='999')):
                        self.assertEqual(resolve_equipment_effects([changed], occ['occ']),
                                         ([], {'unverified'}, {}))
            audited = {o['occ'] for o in row['occupations'] if o['occ'].endswith('w')}
            scopes.setdefault(key, set()).update(audited)
        for key in reviewed | added:
            self.assertEqual(set(effect_catalogue()[key].get('wujieOccupations', [])), scopes.get(key, set()), key)
        for identifier in ('3309', '3311', '3312'):
            self.assertNotIn(('atSkillEventHandler', identifier, '0'), effect_catalogue())

    def test_full_cycle_shoe_records_have_matching_fight_and_actor_windows(self):
        study = evidence('full-cycle/shoes')
        sample = evidence('full-cycle/observations')['sessions']
        self.assertEqual(len(study['rows']), 4)
        for row in study['rows']:
            self.assertEqual(row['日志时间'], sample[row['场次'] - 1]['fileTime'])
            windows = [w for w in study['windows'] if w['场次'] == row['场次'] and w['心法'] == row['心法']]
            self.assertEqual(len(windows), row['全触发'])
            self.assertEqual(sum(w['计入毫秒'] for w in windows), row['全覆盖'])
            self.assertTrue(all(0 < w['计入毫秒'] <= 10000 for w in windows))
            self.assertLessEqual(row['全覆盖'], row['全时间'])
            self.assertLessEqual(row['全覆盖伤害'], row['全伤害'])

    def test_yellow_attributes_match_exact_levels(self):
        levels = set()
        for row in evidence('yellow-evidence')['events']:
            for b in row['buffRows']:
                key = '2,{ID},{Level}'.format(**b)
                if key == '2,31978,3':
                    self.assertNotIn(key, Name.BOOST_DICT)
                    continue
                expected = {b[f'BeginAttrib{i}']: int(b[f'BeginValue{i}A'])
                            for i in range(1, 20) if f'BeginValue{i}A' in b}
                self.assertEqual(Name.BOOST_DICT[key], expected)
                levels.add(key)
        self.assertEqual(len(levels), 33)

    def test_shoes_require_actual_buff_and_do_not_grant_static_rating(self):
        tracker = fixtures.FormalServerBuffTests().tracker(LUOYANG_FIRST_NERF)
        display = AttributeDisplay()
        for item, event, identifier, attribute in (
                (112790, '3313', 29524, 'atAllTypeCriticalStrike'),
                (112789, '3314', 29526, 'atAllTypeOvercomeBase')):
            text = equipment_text({'11': [item, 0, 0, 0, 0, 0, 0, 0]})
            sample = {}
            base = display.GetBaseAttrib(text, '4p', sample)
            self.assertNotIn('_warnings', base)
            self.assertEqual([r['value1'] for r in base['_modeledEffects']], [event])
            self.assertEqual(base['_raw'].get(attribute, 0), sample.get(attribute, 0))
            key = (f'2,{identifier},10', 'slot', '17')
            active = tracker.boostCounter['target'].boost
            self.assertNotIn(key, active)
            tracker.recordBuff(buff(identifier, 10))
            tracker.recordBuff(buff(identifier, 10, time=1100))
            self.assertEqual(active[key]['effect'], {attribute: 974})
            tracker.recordBuff(buff(identifier, 10, 0, 1200))
            self.assertNotIn(key, active)

    def test_weapon_buff_versions_and_stack_removal(self):
        factory = fixtures.FormalServerBuffTests()
        for time, values in ((EQUIPMENT_10090, [15, 57, 64, 72, 77, 84]),
                             (LUOYANG_FIRST_NERF, [15, 57, 64, 72, 77, 84]),
                             (EQUIPMENT_10090 - 1, [15, 20, 22, 25, 27, 29])):
            tracker = factory.tracker(time)
            self.assertEqual(tracker.boostDict['2,29608,28']['atStrainBase'],
                             52 if time >= EQUIPMENT_10090 else 21)
            self.assertEqual([tracker.boostDict[f'2,29608,{i}']['atStrainBase']
                              for i in range(17, 23)], values)
            active = tracker.boostCounter['target'].boost
            key = ('2,29608,22', 'slot', '17')
            for stack in (1, 5, 2):
                tracker.recordBuff(buff(29608, 22, stack))
                self.assertEqual(active[key]['effect'], {'atStrainBase': stack * values[-1]})
            tracker.recordBuff(buff(29608, 22, 0, 1100))
            self.assertNotIn(key, active)
        self.assertEqual(Name.BOOST_DICT['2,29608,22']['atStrainBase'], 29)

    def test_enchant_passives_and_healing_crit_effect(self):
        for occ in ('2dw', '7pw'):
            effects = [dict(row, source='test', warning='test') for row in evidence('script-models')]
            resolved, warnings, raw = resolve_equipment_effects(effects * 2, occ)
            self.assertEqual((len(resolved), warnings), (4, set()))
            self.assertEqual(raw, {'atAllTypeAttackPowerBase': 90, 'atBeTherapyCoefficient': -102})
        for school in ('Solar', 'Lunar', 'Neutral', 'Poison', 'Physics'):
            base = calculate_attributes({}, '5h', school=school)
            panel = calculate_attributes(Name.BOOST_DICT['2,15475,2'], '5h', school=school)
            self.assertAlmostEqual(panel['会心'] - base['会心'], 0 if school == 'Physics' else .30)
            self.assertAlmostEqual(panel['会心效果'] - base['会心效果'], 0 if school == 'Physics' else .15)
        self.assertNotIn('atMagicCriticalDamagePowerPercent', Name.BOOST_DICT['2,15475,1'])
