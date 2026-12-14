import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from data.DisplayRanks import desktop_percentiles
from tools.HealingRank import axis_group, window_group
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
from equip.EquipmentExport import EquipmentAnalyser, forge_tooltip
from tools.ValidateCleanupReplays import baseline_differences, digest


class EquipmentSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.equipment = EquipmentAnalyser()

    @staticmethod
    def item(category, number, stars=6):
        return {'id_cat': str(category), 'id': str(number), 'star': stars, 'magic1': '', 'magic2': ''}

    def test_formal_items_use_set_ids_and_actual_simple_marker(self):
        # 112444 is 迟舟护腰·尊 (精简, maximum six); 49922 and 47942 belong
        # to other item tables. Slot 24 is horse gear and cannot add a fourth piece.
        gear = {'8': self.item(7, 112444), '6': self.item(8, 49922),
                '2': self.item(6, 47942, 3), '24': self.item(7, 112444),
                '11': self.item(7, 112035), '7': self.item(8, 50323)}
        sketch = self.equipment.getSketch(gear)
        self.assertEqual(sketch, '无套装，3白字，0黄字')
        self.assertTrue(self.equipment.getForge(gear).startswith('4/'))

    def test_effective_set_tier_weapon_and_yellow_effects(self):
        item = self.item
        gear = {'11': item(7, 112035), '4': item(7, 112305), '8': item(7, 112003),
                '5': item(8, 51490), '9': item(8, 49916), '0': item(6, 46720)}
        self.assertEqual(self.equipment.getSketch(gear), '2件套，0白字，2黄字，水特效')
        gear.update({'3': item(7, 112099), '0': item(6, 47732)})
        self.assertEqual(self.equipment.getSketch(gear), '4件套，0白字，2黄字，大橙武')

    def test_gaibang_recorded_loadout_white_and_yellow_items(self):
        # The same 12 items were recorded across all six Nov 26 encounters.
        ordinary = {'0': (6, 47533), '3': (7, 112196), '6': (8, 49834), '12': (7, 112404)}
        white = {'2': (6, 47993), '4': (7, 114857), '7': (8, 49939),
                 '8': (7, 112461), '10': (7, 112521)}
        yellow = {'5': (8, 51482), '9': (8, 51361), '11': (7, 112793)}
        for group, sketch in ((ordinary, '无套装，0白字，0黄字'), (white, '无套装，1白字，0黄字'),
                              (yellow, '无套装，0白字，1黄字')):
            for slot, item in group.items():
                with self.subTest(slot=slot, item=item):
                    self.assertEqual(self.equipment.getSketch({slot: self.item(*item)}), sketch)
        gear = {slot: self.item(*item) for slot, item in {**ordinary, **white, **yellow}.items()}
        self.assertEqual(self.equipment.getSketch(gear), '无套装，5白字，3黄字')

    def test_all_twelve_enchant_slots_quality_roles_and_major_count(self):
        ids = {'0': '16488', '2': '16626', '3': '16565', '4': '16517', '5': '16633',
               '6': '16621', '7': '16375', '8': '16501', '9': '16638', '10': '16493',
               '11': '16577', '12': '16540'}
        gear = {slot: {**self.item(7, 112035), 'magic1': enchant, 'magic2': '16670'}
                for slot, enchant in ids.items()}
        gear['1'] = gear['5']
        self.assertEqual(self.equipment.getForge(gear, '2h').split('/')[3:], ['2-3-3-2', '5'])
        self.assertEqual(self.equipment.getForge(gear, '3tw').split('/')[3:], ['2-4-4-2', '5'])
        self.assertIn('挑战 / 精品 / 紫色 / 蓝色及以下附魔　2 / 3 / 3 / 2',
                      forge_tooltip(self.equipment.getForge(gear, '2d')))
        self.assertIn('旧版', forge_tooltip('11/0-0-18/6/3-2/001020'))


class DisplayPercentileTests(unittest.TestCase):
    def setUp(self):
        self.actor = SimpleNamespace(
            timestamp=1795673277, mapDetail='25人普通洛阳之战', bossAnalyseName='突利和顺',
            attributeStatus={'staticAttributes': 'available', 'unmodeledEffects': ['特效']},
            statDict=[{'name': '甲', 'occ': '2d'}, {'name': '乙', 'occ': '2h'}],
            combatTracker={'rdps': {'player': {'42': {'name': '甲', 'dps': 25.9}}},
                           'rhps': {'player': {'42': {'name': '甲', 'hps': 89}}}})
        self.key = 'huajianyou-835-突利和顺-stat-rdps-161'
        self.sample = {'num': 23, 'value': json.dumps([i + 0.5 for i in range(101)])}

    def test_logs_uses_full_fight_integer_rdps_for_damage_roles(self):
        ranks = desktop_percentiles(self.actor, {self.key: self.sample})
        self.assertEqual(ranks['甲']['rdps'], {'scope': 'logs', 'metric': 'rdps', 'edition': '161',
                                     'percent': 24, 'num': 23, 'reference': True,
                                     'basis': 'unmodeled_effects'})
        self.assertNotIn('乙', ranks)

    def test_first_nerf_starts_a_new_cohort_even_before_new_rates_are_published(self):
        rates = {self.key: self.sample}
        self.actor.timestamp = 1797202799
        self.assertEqual(desktop_percentiles(self.actor, rates)['甲']['rdps']['edition'], '161')
        self.actor.timestamp += 1
        self.assertEqual(desktop_percentiles(self.actor, rates), {})
        rates[self.key.replace('161', '162')] = dict(self.sample, num=7)
        rank = desktop_percentiles(self.actor, rates)['甲']['rdps']
        self.assertEqual((rank['edition'], rank['num']), ('162', 7))

    def test_no_other_season_difficulty_metric_or_party_fallback(self):
        rates = {self.key.replace('stat-rdps', 'general-rdps'): self.sample,
                 self.key.replace('835', '836'): self.sample,
                 self.key.replace('stat-rdps', 'healer-rhps'): self.sample,
                 self.key.replace('161', '160'): self.sample}
        self.assertEqual(desktop_percentiles(self.actor, rates), {})
        self.actor.timestamp = 1791000000
        self.actor.attributeStatus = {}
        self.assertEqual(desktop_percentiles(self.actor, rates)['甲']['rdps']['edition'], '160')

    def test_quality_and_missing_measurements_do_not_fabricate_zero_percent(self):
        self.actor.attributeStatus['targetProfileUnavailable'] = True
        self.actor.statDict[1]['occ'] = '1t'
        rates = {self.key: self.sample, self.key.replace('huajianyou', 'xisuijing'): self.sample}
        ranks = desktop_percentiles(self.actor, rates)
        for name in ('甲', '乙'):
            self.assertEqual(ranks[name]['rdps']['basis'], 'unavailable')
            self.assertNotIn('percent', ranks[name]['rdps'])

    def test_partial_equipment_requires_evidence_of_attribution(self):
        self.actor.attributeStatus.update(missingEquipmentPlayers={'42': {'hasReference': False}})
        rates = {self.key: self.sample}
        self.assertNotIn('percent', desktop_percentiles(self.actor, rates)['甲']['rdps'])
        self.actor.combatTracker['ndps'] = {'player': {'42': {'dps': 14}}}
        self.assertEqual(desktop_percentiles(self.actor, rates)['甲']['rdps']['basis'], 'partial_attribution')

    def test_repeated_thresholds_use_online_tie_rule_and_allow_real_p0(self):
        sample = {'num': 1, 'value': [25] * 101}
        self.assertEqual(desktop_percentiles(self.actor, {self.key: sample})['甲']['rdps']['percent'], 100)
        self.actor.combatTracker['rdps']['player']['42']['dps'] = 24
        self.assertEqual(desktop_percentiles(self.actor, {self.key: sample})['甲']['rdps']['percent'], 0)

    def test_healer_percentile_uses_unrounded_standard_score_and_matching_model(self):
        m, boss = self.actor.mapDetail, self.actor.bossAnalyseName
        axis = dict(get_thps_config(m, boss), status='available', modelRevision=THPS_MODEL_REVISION,
                    player={'43': {'name': '乙', 'hps': 25.9}})
        self.actor.combatTracker.update(thps=axis, thpsCustom=dict(axis, player={'43': {'name': '乙', 'hps': 99}}))
        key = f'lijingyidao-835-{boss}-{axis_group(m, boss)}-thps-161'
        rates = {key: self.sample, self.key.replace('huajianyou', 'lijingyidao'): self.sample}
        self.actor.attributeStatus['targetProfileUnavailable'] = True
        rank = desktop_percentiles(self.actor, rates)['乙']['thps']
        self.assertEqual((rank['metric'], rank['percent'], rank['num']), ('thps', 25, 23))
        self.assertNotIn('乙', desktop_percentiles(self.actor, {self.key: self.sample}))
        for k, v in [('share', 0.4), ('modelRevision', 0), ('halfLifeSeconds', 1), ('status', 'unavailable')]:
            with self.subTest(field=k), patch.dict(axis, {k: v}):
                self.assertNotIn('thps', desktop_percentiles(self.actor, rates)['乙'])

    def test_four_metrics_use_leaderboard_cohorts_and_metric_specific_precision(self):
        boss = self.actor.bossAnalyseName
        tracker = self.actor.combatTracker
        tracker['ndps'] = {'player': {'42': {'name': '甲', 'dps': 12.9}}}
        tracker['rhps']['modelRevision'] = 9
        tracker['rhps']['player']['42']['hps'] = 45.9
        tracker['thps'] = dict(get_thps_config('835', boss), modelRevision=THPS_MODEL_REVISION,
                               status='available', player={'42': {'name': '甲', 'hps': 56.9}})
        rates = {self.key.replace('stat-rdps', cohort): self.sample for cohort in
                 ('stat-rdps', 'stat-ndps', f'{window_group("stat", 9)}-rhps', f'{axis_group("835", boss)}-thps')}
        ranks = desktop_percentiles(self.actor, rates)['甲']
        self.assertEqual({m: r['percent'] for m, r in ranks.items()},
                         {'rdps': 24, 'ndps': 11, 'rhps': 44, 'thps': 56})
        self.actor.attributeStatus['targetProfileUnavailable'] = True
        tracker['rhps']['healthCoverage'] = 'absorbOnly'
        ranks = desktop_percentiles(self.actor, rates)['甲']
        self.assertEqual(ranks['rdps']['basis'], 'unavailable')
        self.assertEqual(ranks['rhps']['basis'], 'absorb_only')
        self.assertNotIn('percent', ranks['rhps'])
        self.assertEqual(ranks['ndps']['percent'], 11)
        self.assertEqual(ranks['thps']['percent'], 56)
        tracker['rhps']['modelRevision'] = 3
        self.assertNotIn('rhps', desktop_percentiles(self.actor, rates)['甲'])


class MigrationEvidenceTests(unittest.TestCase):
    def test_original_and_new_hashes_accept_only_the_approved_display_fields(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'9.0').mkdir()
            path = root/'160'/'baseline.json'
            actor = SimpleNamespace(statDict=[{'name':'甲', 'occ':'2h', 'rdps':42, 'equip':{'sketch':'新'}}])
            expected = {'teamTableSha256':'old'}
            actual = {'teamTableSha256':digest(actor.statDict)}
            record = {'source':'known', 'originalTeam':'old', 'updatedTeam':actual['teamTableSha256'],
                      'excludingPresentation':digest([{'name':'甲', 'occ':'2h', 'rdps':42, 'equip':{}}])}
            (root/'9.0'/'装备摘要回归.json').write_text(json.dumps({'cases':[record]}), encoding='utf8')
            self.assertEqual(baseline_differences(actor, actual, expected, 'known', path), [])
            self.assertEqual(baseline_differences(actor, actual, expected, 'other', path), ['teamTableSha256'])
            actor.statDict[0]['rdps'] = 43
            self.assertEqual(baseline_differences(actor, actual, expected, 'known', path), ['teamTableSha256'])
