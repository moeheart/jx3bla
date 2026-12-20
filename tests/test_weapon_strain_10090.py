"""10090 武器无双变化，按战斗开始时间复核原表、精炼和跨场缓存。"""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from data.ReplaySession import ReplaySession
from equip.AttributeDisplay import AttributeDisplay
from equip.EquipmentInfo import WEAPON_STRAIN_10090
from tests import test_equipment_fallback as fixtures
from tests.test_cangsheng_equipment import equipment_text
from tools.Names import EQUIPMENT_10090


ROOT = Path(__file__).resolve().parents[1]


class WeaponStrainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = {}
        cls.old = AttributeDisplay(table_cache=cls.cache, battle_time=EQUIPMENT_10090 - 1).ac
        cls.new = AttributeDisplay(table_cache=cls.cache, battle_time=EQUIPMENT_10090).ac

    def test_exact_table_diff_and_values_for_all_weapons(self):
        path = ROOT / 'docs/160/evidence/dongfang10132/weapon-evidence.json'
        proof = json.loads(path.read_text(encoding='utf-8'))
        expected = {i: g for g in proof['groups'] for i in g['weaponIDs']}
        self.assertEqual(WEAPON_STRAIN_10090, {g['oldAttrib']: g['newAttrib'] for g in proof['groups']})
        self.assertEqual(len(expected), 488)
        actual = set()
        with (ROOT / proof['localReference'] / 'Custom_Weapon.tab').open(encoding='utf-8-sig') as source:
            self.assertEqual(next(source).split('\t')[57], 'Magic5Type')
            for lineno, line in enumerate(source, 2):
                row = line.split('\t')
                if row[57] not in WEAPON_STRAIN_10090:
                    continue
                item = int(row[0])
                actual.add(item)
                group = expected[item]
                self.assertEqual((lineno, row[57], int(row[12])), (item - 310, group['oldAttrib'], group['itemLevel']))
                before = self.old.equipmentInfo.getFeature('8,%d' % item)
                after = self.new.equipmentInfo.getFeature('8,%d' % item)
                self.assertEqual(before.pop('atStrainBase'), group['oldBase'])
                self.assertEqual(after.pop('atStrainBase'), group['newBase'])
                self.assertEqual(before, after)
        self.assertEqual(actual, set(expected))
        digest = hashlib.sha256(''.join('%d\n' % i for i in sorted(actual)).encode('ascii')).hexdigest()
        self.assertEqual(digest, proof['weaponIDsSha256'])
        self.assertEqual(digest, 'b7fbcf712f9b80159eb970ee9f40f48fb643e03fd8c37b99d051fd2205b69912')

    def test_pre_refinement_replacement_preserves_shared_rows_and_slot_rules(self):
        self.assertIs(self.old.equipmentInfo.data, self.new.equipmentInfo.data)
        undated = AttributeDisplay(table_cache=self.cache).ac
        for items, before, after in [
            ({'0': [46572, 6]}, 447, 671),
            ({'0': [46720, 6]}, 554, 831),
            ({'0': [46721, 6], '1': [46722, 0]}, 554 + 515, 831 + 773),
        ]:
            gear = equipment_text(items)
            for calculator, expected in ((self.new, after), (self.old, before), (undated, before), (self.new, after)):
                self.assertEqual(calculator.CalculateAll(gear)['atStrainBase'], expected)
        self.assertEqual(self.new.equipmentInfo.getAttribute('8,46720', 'Magic5Type'), '40099')

    def test_other_item_categories_columns_and_already_updated_values_are_untouched(self):
        info = self.new.equipmentInfo
        for full_id, column, reference, expected in [
            ('7,111692', 'Magic5Type', '40099', 515), ('6,18', 'Magic5Type', '40099', 515),
            ('8,46720', 'Magic4Type', '40099', 515), ('8,46720', 'Magic5Type', '89961', 773),
        ]:
            with patch.object(info, 'getAttribute', side_effect=lambda item, key: reference if key == column else ''):
                self.assertEqual(info.getFeature(full_id)['atStrainBase'], expected)

    def test_actor_recalculates_same_gear_using_each_battle_start(self):
        session = ReplaySession()
        session.equipmentTableCache = self.cache
        values = []
        for start in (EQUIPMENT_10090, EQUIPMENT_10090 - 1, EQUIPMENT_10090):
            actor = fixtures.EstimatedReplayTests().make_actor(scripted_gear=True)
            actor.window = session
            info = actor.bld.info
            info.battleTime = start
            del info.player['missing']
            for slot in info.player['scripted'].equip.values():
                if slot['1'] == '0':
                    slot['3'], slot['4'] = '46720', '6'
                if slot['1'] == '2':
                    slot['3'] = '46629'
            actor.FirstStageAnalysis()
            values.append(actor.baseAttribDict['scripted']['_raw']['atStrainBase'])
        self.assertEqual(values[0] - values[1], 831 - 554)
        self.assertEqual(values[0], values[2])


if __name__ == '__main__':
    unittest.main()
