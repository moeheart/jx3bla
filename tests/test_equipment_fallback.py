"""Missing gear uses a marked, source-backed average without official ranking."""
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import json
import gzip
import hashlib
import math
import io
import http.client
import urllib.parse

from data.DataContent import OverallData
from data.ReplaySession import ReplaySession
from equip.AttributeDisplay import AttributeDisplay
from equip.CangshengAttributeData import make_base_attributes, static_attributes
from equip.EquipmentFallback import (
    EQUIPMENT_FALLBACK_WARNING, REQUIRED_EQUIPMENT_SLOTS, average_equipment_data,
    make_average_base_attributes, missing_equipment_slots,
)
from equip.EquipmentExport import ImportExcelEquipment
from equip.EquipmentInfo import EquipmentInfo
from replayer.ActorReplayPro import ActorProReplayer
from replayer.CombatTracker import CombatTracker
from replayer.ReplayerBase import RankCalculator, ReplayerBase
from release.AverageEquipmentGenerator import (
    build_average_equipment, read_player_equipment, main as generate_average_equipment,
)
from tools.ValidateLuoyang import ValidationWindow


ROOT = Path(__file__).resolve().parents[1]
TEST_TEMP = ROOT / '.tmp/average-equipment-fallback/test-temp'


class AverageEquipmentResourceTests(unittest.TestCase):
    def test_shipped_current_profiles_apply_each_kungfus_native_attributes(self):
        data = average_equipment_data()
        self.assertEqual((data['gameEdition'], data['profile'], data['level']), (161, 'cangsheng50', 50))
        self.assertGreater(data['sourceFileCount'], 0)
        self.assertEqual(data['clientVersion'], '1.6.0.10009')
        self.assertTrue(all(row['clientMode'] == 'zhcn_hd' for row in data['sourceFiles']))
        self.assertTrue(all(date >= '2026-10-29' for date in data['sourceDates']))
        for occ in set(data['occupations']) | set(data['aliases']):
            with self.subTest(occ=occ):
                sample_occ = data['aliases'].get(occ, occ)
                sample = data['occupations'][sample_occ]
                expected = make_base_attributes(sample['equipment'], occ)
                actual = make_average_base_attributes(occ)
                self.assertEqual(actual['_raw'], expected['_raw'])
                self.assertEqual(actual['_estimated']['occ'], occ)
                self.assertEqual(actual['_estimated']['sampleOcc'], sample_occ)
                self.assertEqual(actual['_estimated']['sampleCount'], sample['sampleCount'])
                self.assertEqual(actual['_estimated']['warning'], EQUIPMENT_FALLBACK_WARNING)
                self.assertTrue(all(math.isfinite(value) for value in actual['_raw'].values()))
        for occ in ('10t', '22d', '22h', '24', '6d'):
            self.assertIsNotNone(make_average_base_attributes(occ))

    def test_mobile_alias_shares_only_equipment_and_keeps_own_kungfu(self):
        data = average_equipment_data()
        self.assertEqual(data['aliases']['6dw'], '6d')
        self.assertNotEqual(static_attributes('6dw'), static_attributes('6d'))
        normal = make_average_base_attributes('6d')
        mobile = make_average_base_attributes('6dw')
        self.assertNotEqual(normal['_raw'], mobile['_raw'])
        self.assertEqual(mobile['_raw'], make_base_attributes(data['occupations']['6d']['equipment'], '6dw')['_raw'])

    def test_returned_reference_cannot_pollute_other_players_or_resource_cache(self):
        data_before = deepcopy(average_equipment_data())
        initial = make_average_base_attributes('6d')
        altered = make_average_base_attributes('6d')
        altered['_raw']['atSpiritBase'] = -999999
        altered['_estimated']['sourceDates'].append('2099-01-01')
        self.assertEqual(make_average_base_attributes('6d'), initial)
        self.assertEqual(average_equipment_data(), data_before)

    def test_supported_kungfus_without_family_use_recorded_equipment_in_the_same_role(self):
        for occ in average_equipment_data()['unavailableOccupations']:
            with self.subTest(occ=occ):
                result = make_average_base_attributes(occ)
                self.assertEqual(result['_estimated']['kind'], 'recorded-role-average')
                self.assertGreater(result['_estimated']['sampleCount'], 0)
        self.assertIsNone(make_average_base_attributes('unknown'))

    def test_role_mean_uses_equipped_peers_and_translates_off_school_gear(self):
        samples = [('3d', {'atPhysicsAttackPowerBase': 600, 'atStrengthBase': 100}, 1),
                   ('2d', {'atMagicAttackPowerBase': 400, 'atSpunkBase': 300}, 1),
                   ('2h', {'atTherapyPowerBase': 900}, 1), ('10t', {'atVitalityBase': 900}, 1),
                   ('2d', {}, 1), ('6d', {'atSpiritBase': float('nan')}, 1)]
        base = make_average_base_attributes('1d', samples)
        expected = make_base_attributes({'atSpunkBase': 200, 'atSolarAttackPowerBase': 300,
                                         'atMagicAttackPowerBase': 200}, '1d')
        self.assertEqual(base['_estimated']['sampleCount'], 2)
        self.assertEqual(base['_estimated']['kind'], 'team-role-average')
        for key in expected['_raw']:
            self.assertEqual(base['_raw'][key], expected['_raw'][key])
        self.assertNotIn('atTherapyPowerBase', base['_raw'])
        for occ, role in [('3t','tank'), ('6hw','healer')]:
            with self.subTest(occ=occ):
                base = make_average_base_attributes(occ, samples)
                self.assertEqual((base['_estimated']['sampleCount'], base['_estimated']['role']), (1, role))

    def test_corrupted_raw_average_is_rejected(self):
        examples = ({'atSpiritBase': float('nan')}, {'atSpiritBase': float('inf')},
                    {'atSpiritBase': True}, {'atSpiritBase': '1000'}, {'根骨': 1000}, {})
        for equipment in examples:
            with self.subTest(equipment=equipment):
                data = {'gameEdition': 161, 'level': 50,
                        'occupations': {'6d': {'equipment': equipment, 'sampleCount': 1}}}
                with patch('equip.EquipmentFallback.average_equipment_data', return_value=data):
                    with self.assertRaises(ValueError):
                        make_average_base_attributes('6d')
        with patch('equip.EquipmentFallback.average_equipment_data', return_value={
                'gameEdition': 161, 'level': 50,
                'occupations': {'6d': {'equipment': {'atSpiritBase': 1000}, 'sampleCount': 0}}}):
            with self.assertRaises(ValueError):
                make_average_base_attributes('6d')

    def test_old_season_average_is_rejected_before_calculation(self):
        for game_edition, level in ((130, 130), (161, 130), (130, 50), (160, 50)):
            data = {'gameEdition': game_edition, 'level': level, 'occupations': {}}
            with patch('equip.EquipmentFallback.average_equipment_data', return_value=data):
                with self.assertRaises(ValueError):
                    make_average_base_attributes('6d')

    def test_complete_gear_may_omit_only_the_optional_secondary_weapon(self):
        equipment = {slot: {'id': '100'} for slot in REQUIRED_EQUIPMENT_SLOTS}
        self.assertEqual(missing_equipment_slots(equipment), [])
        equipment['1'] = {'id': '0'}
        self.assertEqual(missing_equipment_slots(equipment), [])
        equipment['12']['id'] = '0'
        self.assertEqual(missing_equipment_slots(equipment), ['12'])
        equipment.pop('0')
        self.assertEqual(missing_equipment_slots(equipment), ['0', '12'])
        self.assertEqual(set(missing_equipment_slots({})), REQUIRED_EQUIPMENT_SLOTS)


def player_record(player_id, name, xinfa=10026, item=10, slots=None, has_equipment=True):
    if slots is None:
        slots = [*range(2, 13), 0]
    equipment = '{' + ','.join('{%d,7,%d,0,{},0,0}' % (pos, item) for pos in slots) + '}' if has_equipment else '{}'
    return '{%d,"%s",3,%d,18000,%s}' % (player_id, name, xinfa, equipment)


class AverageEquipmentSamplingTests(unittest.TestCase):
    def test_canonical_generation_refreshes_provenance_but_custom_output_is_isolated(self):
        result = {'clientVersion': '1.6.0.10009', 'clientMode': 'zhcn_hd',
                  'sourceDates': ['2026-11-02'], 'sourceFileCount': 1, 'sampleCount': 2,
                  'method': 'selected formal snapshots', 'sourceFiles': [{'file': 'sample.jcl'}],
                  'occupations': {}, 'aliases': {}, 'unavailableOccupations': [], 'exclusionCounts': {}}
        with self.temporary_directory() as directory:
            output = Path(directory) / 'average_equipment.json'
            manifest_path = output.parent / 'source_manifest.json'
            unrelated = {'name': 'other.tab', 'sha256': 'keep this source unchanged'}
            manifest_path.write_text(json.dumps({'files': [unrelated,
                {'name': output.name, 'sha256': 'stale', 'supported_samples': 1}]}), encoding='utf-8')
            with patch('release.AverageEquipmentGenerator.DEFAULT_OUTPUT', output), \
                    patch('release.AverageEquipmentGenerator.collect_paths', return_value=[]), \
                    patch('release.AverageEquipmentGenerator.build_average_equipment', return_value=(result, {})):
                with patch('sys.argv', ['AverageEquipmentGenerator', 'sample.jcl']):
                    generate_average_equipment()
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                self.assertEqual(manifest['files'][0], unrelated)
                self.assertEqual(len(manifest['files']), 2)
                entry = manifest['files'][1]
                self.assertEqual(entry['sha256'], hashlib.sha256(output.read_bytes()).hexdigest())
                self.assertEqual(entry['bytes'], output.stat().st_size)
                self.assertEqual(entry['supported_samples'], 2)
                self.assertEqual(entry['source_dates'], ['2026-11-02'])
                before = manifest_path.read_bytes()
                custom_output = output.parent / 'preview.json'
                with patch('sys.argv', ['AverageEquipmentGenerator', 'sample.jcl', '--output', str(custom_output)]):
                    generate_average_equipment()
                self.assertTrue(custom_output.is_file())
                self.assertEqual(manifest_path.read_bytes(), before)

    def write_log(self, directory, suffix, records):
        path = Path(directory) / ('2026-11-02-21-%s-25人普通洛阳之战(835)-田承嗣(139329).jcl' % suffix)
        header = '0\t0\t0\t0\t1\t{1,"zhcn_hd::formal_test::1793620894",0}'
        lines = [header] + ['%d\t%d\t0\t%d\t4\t%s' % (index, index, index, record)
                            for index, record in enumerate(records, 1)]
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def temporary_directory(self):
        TEST_TEMP.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=TEST_TEMP)

    def test_metadata_name_arriving_after_equipment_does_not_lose_equipment(self):
        with self.temporary_directory() as directory:
            path = self.write_log(directory, '00-00', [player_record(1, ''),
                                  player_record(1, 'Alpha', has_equipment=False)])
            source, players = read_player_equipment(path)
        self.assertEqual(players['1']['name'], 'Alpha')
        self.assertEqual(players['1']['server'], 'formal_test')
        self.assertEqual(len(players['1']['equipment']), 12)
        self.assertEqual(len(source['sha256']), 64)

    def test_nonformal_or_unknown_client_cannot_be_relabelled_as_formal_average(self):
        with self.temporary_directory() as directory:
            for mode in ('zhcn_exp', 'zhcn_classic', ''):
                with self.subTest(mode=mode):
                    path = self.write_log(directory, '00-00', [player_record(1, 'Alpha')])
                    path.write_text(path.read_text(encoding='utf-8').replace('zhcn_hd', mode), encoding='utf-8')
                    with self.assertRaisesRegex(ValueError, 'formal-server'):
                        build_average_equipment([path])

    def test_latest_supported_character_snapshot_has_one_vote_and_missing_fields_are_zero(self):
        class FakeCal:
            def __init__(self, edition):
                self.lastWarnings = []

            def CalculateAll(self, equipment):
                item = int(equipment.split('\t', 1)[0])
                self.lastWarnings = ['unsupported script'] if item == 99 else []
                if item == 999:
                    return {}
                raw = {'atPhysicsAttackPowerBase': item}
                if item == 50:
                    raw['atPhysicsCriticalStrike'] = 100
                return raw

        with self.temporary_directory() as directory:
            older = self.write_log(directory, '00-00', [player_record(1, 'Alpha', item=10)])
            newer = self.write_log(directory, '01-00', [player_record(999, 'Alpha', item=30),
                                   player_record(1, 'Beta', item=50),
                                   player_record(10, 'Mobile', xinfa=100406, item=200)])
            last = self.write_log(directory, '02-00', [player_record(999, 'Alpha', item=99),
                                  player_record(20, 'Partial', slots=[2]),
                                  player_record(21, 'Absent', has_equipment=False),
                                  player_record(22, 'NoAttributes', item=999)])
            with patch('release.AverageEquipmentGenerator.AttributeCal', FakeCal):
                data, audit = build_average_equipment([older, newer, last])
        normal = data['occupations']['3d']
        self.assertEqual(normal['sampleCount'], 2)
        self.assertEqual(normal['equipment'], {'atPhysicsAttackPowerBase': 40, 'atPhysicsCriticalStrike': 50})
        self.assertEqual(data['occupations']['3dw']['sampleCount'], 1)
        self.assertEqual(data['occupations']['3dw']['equipment']['atPhysicsAttackPowerBase'], 200)
        self.assertEqual(data['sampleCount'], 3)
        self.assertEqual(len({(row['characterKeySHA256'], row['occ']) for row in audit['selectedSamples']}), 3)
        self.assertEqual(data['exclusionCounts'], {'unsupported_effects': 1, 'missing_slots': 1,
                                                 'missing_equipment': 1, 'missing_attributes': 1})


    def test_known_nonnumeric_effects_keep_static_samples_but_invalid_inputs_do_not(self):
        class FakeCal:
            def __init__(self, edition):
                self.lastWarnings = []

            def CalculateAll(self, equipment):
                item = int(equipment.split('\t', 1)[0])
                effects = ['atExecuteScript', 'atSetEquipmentRecipe',
                           'atSkillEventHandler', 'atSetEquipmentSkill']
                self.lastWarnings = ['装备7,%s词条1: %s' % (item, effects[item - 10])] if 10 <= item <= 13 else []
                if item == 99:
                    raise KeyError('Unknown item fixture')
                if item == 98:
                    return {'atPhysicsAttackPowerBase': float('nan')}
                if item == 97:
                    self.lastWarnings = ['装备7,97词条1: unrecognizedEffect']
                return {'atPhysicsAttackPowerBase': item}

        with self.temporary_directory() as directory:
            path = self.write_log(directory, '03-00',
                [player_record(i, 'Distinct%d' % i, item=i) for i in range(10, 14)] +
                [player_record(99, 'Unknown', item=99), player_record(98, 'Nonfinite', item=98),
                 player_record(97, 'Unrecognized', item=97),
                 player_record(96, 'Partial', item=10, slots=[2])])
            with patch('release.AverageEquipmentGenerator.AttributeCal', FakeCal):
                data, audit = build_average_equipment([path])
        self.assertEqual(data['sampleCount'], 4)
        self.assertEqual(data['occupations']['3d']['equipment'], {'atPhysicsAttackPowerBase': 11.5})
        self.assertEqual(data['occupations']['3d']['unmodeledEffectSampleCount'], 4)
        self.assertEqual(len(data['occupations']['3d']['unmodeledEffectTypes']), 4)
        self.assertEqual(len(audit['acceptedWithUnmodeledEffects']), 4)
        self.assertEqual(len(audit['excludedSnapshots']), 4)
        self.assertIn('invalid_attributes', data['exclusionCounts'])
        self.assertIn('unsupported_effects', data['exclusionCounts'])
        self.assertIn('missing_slots', data['exclusionCounts'])


class EstimatedReplayTests(unittest.TestCase):
    def make_actor(self, scripted_gear=False):
        info = OverallData()
        info.map = '25人普通洛阳之战'
        info.server = 'test'
        info.battleTime = 1793620894
        info.sumTime = 10000
        info.addPlayer('missing', 'Missing', '6', '10175')
        if scripted_gear:
            info.addPlayer('scripted', 'Scripted', '22', '10448')
            importer = ImportExcelEquipment()
            full_gear = {}
            for index, (position, category) in enumerate(zip(importer.orderTable, importer.scemeTable), 1):
                if position == '1':
                    continue
                full_gear[str(index)] = {'1': position, '2': category,
                    '3': {'7': '111692', '8': '46253', '6': '18'}[category], '4': '0',
                    '5': {}, '6': '11272' if position == '12' else '0', '7': '0'}
            info.player['scripted'].equip = full_gear
        info.npc = {'boss': SimpleNamespace(name='田承嗣', templateID='139329')}
        actor = ActorProReplayer.__new__(ActorProReplayer)
        actor.window = ValidationWindow()
        actor.bld = SimpleNamespace(info=info, log=[SimpleNamespace(dataType='Battle', time=time) for time in (0, 10000)])
        actor.mapDetail = info.map
        actor.gameEdition = 161
        actor.bossname = actor.bossAnalyseName = '田承嗣'
        actor.win = 1
        return actor

    def tracker(self, actor, extra_unresolved=False):
        info = actor.bld.info
        bases = dict(actor.baseAttribDict)
        occupations = dict(actor.occDetailList)
        if extra_unresolved:
            info.addPlayer('unresolved', 'No family sample', '9', '10268')
            bases['unresolved'] = None
            occupations['unresolved'] = '9'
        history = SimpleNamespace(badPeriodDpsLog=[], badPeriodHealerLog=[], critPeriodHealerLog=[],
                                  critPeriodSum=0, mainTargets=['boss'], startTime=0, finalTime=10000)
        return CombatTracker(info, history, occupations, {}, {},
                             {key: {'id': '0', 'stack': 0} for key in ('zxyz', 'qs', 'zzm')}, bases)

    def test_missing_gear_gets_estimate_without_creating_real_panel_or_cache(self):
        actor = self.make_actor()
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['status'], 'estimated')
        self.assertEqual(actor.attributeStatus['staticAttributes'], 'estimated')
        self.assertTrue(actor.attributeStatus['missingEquipmentPlayers']['missing']['hasReference'])
        self.assertEqual(set(actor.attributeStatus['estimatedPlayers']), {'missing'})
        self.assertIn('_estimated', actor.baseAttribDict['missing'])
        self.assertIsNone(actor.panelAttribDict['missing'])
        self.assertEqual(actor.bld.info.player['missing'].equip, {})
        self.assertNotIn('missing', actor.window.playerEquipment)
        self.assertEqual(actor.window.playerEquipmentAnalysed['missing']['status'], 'notfound')
        tracker = self.tracker(actor)
        self.assertEqual(tracker.rdpsStatus['status'], 'estimated')
        self.assertEqual(tracker.rdpsStatus['warning'], EQUIPMENT_FALLBACK_WARNING)

    def test_estimated_metadata_survives_additional_incomplete_equipment(self):
        actor = self.make_actor(scripted_gear=True)
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['status'], 'incomplete')
        self.assertEqual(set(actor.attributeStatus['estimatedPlayers']), {'missing'})
        self.assertNotIn('_estimated', actor.baseAttribDict['scripted'])
        self.assertEqual(actor.baseAttribDict['scripted']['_warnings'], ['附魔11272: atExecuteScript'])
        tracker = self.tracker(actor, extra_unresolved=True)
        self.assertEqual(tracker.rdpsStatus['status'], 'incomplete')
        self.assertEqual(set(tracker.rdpsStatus['estimatedPlayers']), {'missing'})
        self.assertEqual(tracker.rdpsStatus['warning'], EQUIPMENT_FALLBACK_WARNING)

    def test_nonempty_partial_gear_also_gets_marked_estimate(self):
        actor = self.make_actor(scripted_gear=True)
        raw = actor.bld.info.player['scripted'].equip
        missing_entry = next(key for key, row in raw.items() if row['1'] == '12')
        raw.pop(missing_entry)
        original = deepcopy(raw)
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['status'], 'estimated')
        self.assertEqual(actor.baseAttribDict['scripted']['_estimated']['missingSlots'], ['12'])
        self.assertIsNone(actor.panelAttribDict['scripted'])
        self.assertEqual(actor.bld.info.player['scripted'].equip, original)
        self.assertEqual(actor.window.playerEquipment['scripted'], original)
        self.assertNotIn('12', actor.jsonEquip['scripted'])

    def actor_with_complete_gear(self):
        actor = self.make_actor(scripted_gear=True)
        actor.bld.info.player['missing'].equip = deepcopy(actor.bld.info.player['scripted'].equip)
        for row in actor.bld.info.player['missing'].equip.values():
            row['6'] = '0'
        del actor.bld.info.player['scripted']
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['status'], 'supported')
        self.assertIsNotNone(actor.panelAttribDict['missing'])
        return actor

    def test_same_character_can_reuse_real_gear_between_bosses(self):
        previous = self.actor_with_complete_gear()
        actor = self.make_actor()
        actor.window = previous.window
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['status'], 'supported')
        self.assertNotIn('_estimated', actor.baseAttribDict['missing'])
        self.assertEqual(actor.baseAttribDict['missing'], previous.baseAttribDict['missing'])
        self.assertIsNotNone(actor.panelAttribDict['missing'])

    def test_new_measured_score_disqualifies_previous_gear(self):
        previous = self.actor_with_complete_gear()
        previous.window.playerEquipmentAnalysed['missing']['equipmentScore'] = 18000
        actor = self.make_actor()
        actor.window = previous.window
        actor.bld.info.player['missing'].equipScore = 20000
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['staticAttributes'], 'estimated')
        self.assertIsNone(actor.panelAttribDict['missing'])
        self.assertNotIn('missing', actor.window.playerEquipment)
        self.assertEqual(actor.jsonEquip['missing']['score'], 20000)

    def test_session_reuses_tables_while_preserving_equipment_ownership(self):
        session = ReplaySession()
        first = self.make_actor(scripted_gear=True)
        first.window = session
        second = self.make_actor()
        second.window = session
        second.bld.info.addPlayer('scripted', 'Another character', '22', '10448')
        with patch.object(EquipmentInfo, 'LoadFromStaticData', autospec=True,
                          side_effect=EquipmentInfo.LoadFromStaticData) as load:
            first.FirstStageAnalysis()
            second.FirstStageAnalysis()
        self.assertEqual(load.call_count, 1)
        self.assertNotIn('scripted', second.strEquip)
        self.assertNotIn('scripted', session.playerEquipmentOwners)
        self.assertIsNone(second.panelAttribDict['scripted'])
        self.assertIn('scripted', first.strEquip)

    def test_shared_tables_keep_per_calculator_effects_separate(self):
        cache = ReplaySession().equipmentTableCache
        with patch.object(EquipmentInfo, 'LoadFromStaticData', autospec=True) as load:
            first = AttributeDisplay(table_cache=cache)
            second = AttributeDisplay(table_cache=cache)
            separate = AttributeDisplay(table_cache=ReplaySession().equipmentTableCache)
        self.assertEqual(load.call_count, 2)
        a, b = first.ac.equipmentInfo, second.ac.equipmentInfo
        self.assertIs(a.data, b.data)
        self.assertIsNot(a.data, separate.ac.equipmentInfo.data)
        a.staticAttribute('atSetEquipmentRecipe', '123', '装备', '2')
        self.assertTrue(a.effects)
        self.assertTrue(a.unsupportedEffects)
        self.assertEqual(b.effects, [])
        self.assertEqual(b.unsupportedEffects, set())
        second.ac.CalculateAll('')
        self.assertTrue(a.effects)
        self.assertTrue(a.unsupportedEffects)

    def test_partial_table_load_retries_and_different_resources_reload(self):
        class OtherEquipmentInfo(EquipmentInfo):
            pass

        cache = ReplaySession().equipmentTableCache
        def fail_once(info):
            info.attrib['partial'] = 'only present after a failed load'
            raise ValueError('truncated table')

        with patch.object(EquipmentInfo, 'LoadFromStaticData', autospec=True, side_effect=fail_once):
            with self.assertRaisesRegex(ValueError, 'truncated table'):
                EquipmentInfo().load_for_replay(cache)
        self.assertFalse(cache)
        with tempfile.TemporaryDirectory() as tmp:
            for file in EquipmentInfo.RESOURCE_FILES:
                (Path(tmp) / file).touch()
            with patch.object(EquipmentInfo, 'LoadFromStaticData', autospec=True) as load:
                first = EquipmentInfo()
                first.load_for_replay(cache)
                self.assertEqual(first.attrib, {})
                EquipmentInfo().load_for_replay(cache)
                self.assertEqual(load.call_count, 1)
                other = OtherEquipmentInfo()
                other.load_for_replay(cache)
                self.assertEqual(load.call_count, 2)
                other = OtherEquipmentInfo()
                other.resourceRoot = tmp
                other.load_for_replay(cache)
                (Path(tmp) / 'attrib.tab').write_text('updated')
                refreshed = OtherEquipmentInfo()
                refreshed.resourceRoot = tmp
                refreshed.load_for_replay(cache)
                self.assertEqual(load.call_count, 4)
                self.assertIsNot(other.data, refreshed.data)

    def test_compact_rows_preserve_all_columns_across_files_and_blocks(self):
        def load(info):
            for scene, name in ((6, '饰品'), (7, '防具')):
                rows = ['ID\tName\tExtra\tEmpty']
                rows.extend(f'{i}\t{name}{i}\tα|β\t' for i in range(620))
                rows.append(f'3\t覆盖{name}\t+004\t')
                with patch.object(info, 'openTextFile', return_value=io.StringIO('\n'.join(rows))):
                    info.loadSingleFile(name, scene)

        baseline, cached = EquipmentInfo(), EquipmentInfo()
        with patch.object(EquipmentInfo, 'LoadFromStaticData', autospec=True, side_effect=load):
            baseline.load_for_replay(None)
            cached.load_for_replay({})
        self.assertEqual(list(baseline.data), list(cached.data))
        self.assertEqual(cached.headerID, baseline.headerID)
        for key in baseline.data:
            self.assertEqual(cached.data[key], baseline.data[key])
            self.assertEqual(cached.getAttribute(key, 'Extra'), baseline.getAttribute(key, 'Extra'))
        self.assertEqual(cached.getAttribute('6,3', 'Name'), '覆盖饰品')
        self.assertEqual(cached.getAttribute('7,619', 'Empty'), '')
        self.assertEqual(cached.getAttribute('7,999', 'Missing'), 0)

    def test_reused_actor_id_or_unowned_cache_cannot_supply_someone_elses_gear(self):
        for changed in ('name', 'server', 'unowned'):
            with self.subTest(changed=changed):
                previous = self.actor_with_complete_gear()
                actor = self.make_actor()
                actor.window = previous.window
                if changed == 'name':
                    actor.bld.info.player['missing'].name = 'Different character'
                elif changed == 'server':
                    actor.bld.info.server = 'different server'
                else:
                    del actor.window.playerEquipmentOwners
                actor.FirstStageAnalysis()
                self.assertEqual(actor.attributeStatus['status'], 'estimated')
                self.assertIn('_estimated', actor.baseAttribDict['missing'])
                self.assertIsNone(actor.panelAttribDict['missing'])
                self.assertEqual(actor.bld.info.player['missing'].equip, {})

    def test_no_equipped_teammates_or_family_still_allows_buff_attribution(self):
        actor = self.make_actor()
        actor.bld.info.player['missing'].occ = '9'
        actor.bld.info.player['missing'].xinfaCode = '10268'
        actor.FirstStageAnalysis()
        self.assertEqual(actor.baseAttribDict['missing']['_estimated']['kind'], 'recorded-role-average')
        self.assertIsNone(actor.panelAttribDict['missing'])
        tracker = self.tracker(actor)
        self.assertEqual(tracker.rdpsStatus['status'], 'estimated')
        counter = tracker.boostCounter['missing']
        counter.addBoost('2,1,1', {'atPhysicsAttackPowerPercent': 512}, 'teammate', 1, 0)
        rates = counter.getRate('boss', 'all', '攻击')
        self.assertGreater(rates['2,1,1']['rate'], 0)
        self.assertAlmostEqual(sum(row['rate'] for row in rates.values()), 1)

    def test_partial_gear_without_family_sample_is_not_a_complete_panel(self):
        actor = self.make_actor(scripted_gear=True)
        player = actor.bld.info.player['scripted']
        player.occ, player.xinfaCode = '9', '10268'
        player.equip.pop(next(key for key, row in player.equip.items() if row['1'] == '12'))
        actor.FirstStageAnalysis()
        self.assertEqual(actor.baseAttribDict['scripted']['_estimated']['kind'], 'recorded-role-average')
        self.assertEqual(actor.baseAttribDict['scripted']['_estimated']['missingSlots'], ['12'])
        self.assertIsNone(actor.panelAttribDict['scripted'])
        self.assertEqual(self.tracker(actor).rdpsStatus['status'], 'estimated')

    def test_quality_tagged_group_and_player_replays_enqueue_real_payloads(self):
        for status in ({'status': 'estimated', 'staticAttributes': 'estimated',
                        'estimatedPlayers': {'missing': {'sampleCount': 2}}},
                       {'status': 'incomplete', 'staticAttributes': 'available',
                        'unmodeledEffects': ['附魔11272: atExecuteScript']},
                       {'status': 'incomplete', 'staticAttributes': 'missing',
                        'missingEquipmentPlayers': {'missing': {'hasReference': False}}}):
            with self.subTest(status=status):
                actor = ActorProReplayer.__new__(ActorProReplayer)
                actor.win, actor.attributeStatus = 1, status
                actor.window = SimpleNamespace(addUploadData=Mock())
                actor.bld = SimpleNamespace(info=SimpleNamespace(server='test', map='25人普通洛阳之战'))
                actor.bossname, actor.battleDate, actor.beginTime = '田承嗣', '2026-11-02', 1793620894
                actor.battleTime = 10000
                actor.config = SimpleNamespace(item={'user': {'uuid': 'fixture'},
                    'general': {'team': 'fixture', 'mask': 0}})
                actor.hashGroup = Mock(return_value='a' * 32)
                actor.combatTracker = SimpleNamespace(generateJson=Mock(return_value={
                    'rdpsStatus': deepcopy(status), 'ndps': {'sum': 70}, 'hps': {'sum': 50}}))
                actor.prepareUpload()
                battle = actor.window.addUploadData.call_args.args[0]
                self.assertEqual(battle['type'], 'battle')
                self.assertEqual(battle['data']['statistics']['attributeStatus'], status)
                self.assertEqual(battle['data']['statistics']['act']['ndps']['sum'], 70)
                replay = ReplayerBase.__new__(ReplayerBase)
                replay.win, replay.actorData = 1, {'attributeStatus': status}
                replay.window, replay.config = actor.window, actor.config
                replay.public, replay.occ, replay.battleID = 1, '6d', 'a' * 32
                replay.getHash = Mock(return_value='b' * 32)
                replay.result = {'overall': {'server': 'test', 'playerID': 'fixture',
                    'battleTime': 1793620894, 'map': actor.bld.info.map,
                    'boss': actor.bossname, 'edition': 'fixture'},
                    'review': {'score': 70}, 'skill': {'general': {'ndps': 70}}}
                replay.prepareUpload()
                self.assertEqual(actor.window.addUploadData.call_count, 2)
                payload = actor.window.addUploadData.call_args.args[0]
                self.assertEqual(payload['type'], 'replay')
                self.assertEqual(payload['data']['statistics']['overall']['attributeStatus'], status)
                self.assertEqual(payload['data']['statistics']['skill']['general']['ndps'], 70)

    def test_not_won_battle_still_does_not_enqueue(self):
        for cls in (ActorProReplayer, ReplayerBase):
            instance = cls.__new__(cls)
            instance.win, instance.attributeStatus, instance.actorData = 0, {}, {}
            instance.window = SimpleNamespace(addUploadData=Mock())
            instance.prepareUpload()
            instance.window.addUploadData.assert_not_called()

    def test_complete_gear_keeps_static_panel_and_discloses_unmodeled_effects(self):
        actor = self.make_actor(scripted_gear=True)
        del actor.bld.info.player['missing']
        actor.FirstStageAnalysis()
        self.assertEqual(actor.attributeStatus['staticAttributes'], 'available')
        self.assertEqual(actor.attributeStatus['unmodeledEffects'], ['附魔11272: atExecuteScript'])
        self.assertIsNotNone(actor.panelAttribDict['scripted'])
        self.assertNotIn('estimatedPlayers', actor.attributeStatus)
        self.assertNotIn('missingEquipmentPlayers', actor.attributeStatus)

    def test_unknown_item_does_not_abort_team_analysis_and_uses_reference(self):
        actor = self.make_actor(scripted_gear=True)
        del actor.bld.info.player['missing']
        next(iter(actor.bld.info.player['scripted'].equip.values()))['3'] = '999999999'
        actor.FirstStageAnalysis()
        self.assertIn('scripted', actor.attributeStatus['equipmentErrors'])
        self.assertEqual(actor.attributeStatus['staticAttributes'], 'estimated')
        self.assertTrue(actor.attributeStatus['missingEquipmentPlayers']['scripted']['hasReference'])
        self.assertIsNone(actor.panelAttribDict['scripted'])
        self.assertIn('_estimated', actor.baseAttribDict['scripted'])

    def test_estimate_hides_attribute_rank_but_direct_damage_percentile_remains(self):
        percent_data = {'6d-835-田承嗣-stat-%s-161' % key: {'num': 100, 'value': json.dumps(list(range(102)))}
                        for key in ('rdps', 'mrdps', 'score', 'ndps', 'mndps', 'hps', 'rhps')}
        for status in ({'status': 'estimated'}, {'status': 'incomplete'},
                       {'status': 'incomplete', 'estimatedPlayers': {'missing': {}}}):
            with self.subTest(status=status):
                rank = RankCalculator({'overall': {'attributeStatus': status}}, percent_data, 161)
                for key in ('rdps', 'mrdps', 'score'):
                    self.assertEqual(rank.getSkillPercent('6d', '835', '田承嗣', 'stat', key, 70), (0, -1))
                for key in ('ndps', 'mndps', 'hps', 'rhps'):
                    self.assertEqual(rank.getSkillPercent('6d', '835', '田承嗣', 'stat', key, 70), (100, 70))
        rank = RankCalculator({'overall': {}}, percent_data, 161)
        self.assertEqual(rank.getSkillPercent('6d', '835', '田承嗣', 'stat', 'rdps', 70), (0, -1))
        rank = RankCalculator({'overall': {}, 'skill': {'general': {'rdps': 70}}}, percent_data, 161)
        self.assertEqual(rank.getSkillPercent('6d', '835', '田承嗣', 'stat', 'rdps', 70), (100, 70))

    def test_unresolved_status_reaches_personal_ranks_even_without_any_estimate(self):
        replay = ReplayerBase.__new__(ReplayerBase)
        status = {'status': 'incomplete', 'reason': 'No sample for this kungfu'}
        replay.actorData = {'attributeStatus': status}
        replay.result = {'overall': {'map': '25人普通洛阳之战', 'boss': '田承嗣'},
                         'skill': {'stat': {'rdps': 70, 'ndps': 70}}, 'review': {'score': 70}}
        replay.gameEdition = 161
        replay.window = SimpleNamespace(stat_percent={
            '6d-835-田承嗣-stat-%s-161' % key: {'num': 100, 'value': json.dumps(list(range(102)))}
            for key in ('rdps', 'ndps', 'score')})
        replay.getRankFromStat('6d')
        self.assertEqual(replay.result['overall']['attributeStatus'], status)
        self.assertEqual(replay.rank['stat']['rdps'], {'num': 0, 'percent': -1})
        self.assertEqual(replay.rank['stat']['ndps'], {'num': 100, 'percent': 70})
        self.assertEqual(replay.getScoreRankFromStat('6d')['score'], {'num': 0, 'percent': -1})


class ClientUploadQueueTests(unittest.TestCase):
    def test_empty_queue_has_notice_without_request(self):
        from MainWindow import MainWindow
        app = MainWindow.__new__(MainWindow)
        app.uploadData, app.setNotice = [], Mock()
        with patch('MainWindow.EDITION', '8.16.5'), patch('MainWindow.urllib.request.urlopen') as request:
            app.executeUploadData()
        request.assert_not_called()
        self.assertIn('没有待上传', app.setNotice.call_args.args[0]['t1'])

    def test_failed_upload_retains_queue_and_explains_retry(self):
        from MainWindow import MainWindow
        cases = (("network", OSError("offline")), ("timeout", TimeoutError("timed out")),
                 ("incomplete_http", http.client.IncompleteRead(b"partial")),
                 ("invalid_json", "{"), ("server_failure", json.dumps({"status": "fail"})),
                 ("missing_records", json.dumps({"status": "success", "data": []})))
        for name, response in cases:
            with self.subTest(name=name):
                app = MainWindow.__new__(MainWindow)
                app.setNotice = Mock()
                anchor = {"overall": {}}
                queue = [{"id": 0, "type": "replay", "data": {"statistics": {}}, "anchor": anchor}]
                app.uploadData = queue
                arguments = {"side_effect": response} if isinstance(response, Exception) else {"return_value": io.StringIO(response)}
                with patch("MainWindow.EDITION", "8.16.5"), \
                        patch("MainWindow.get_api_url", return_value="offline://upload"), \
                        patch("MainWindow.urllib.request.urlopen", **arguments) as request:
                    app.executeUploadData()
                self.assertIs(app.uploadData, queue)
                self.assertEqual(anchor, {"overall": {}})
                self.assertEqual(request.call_count, 1)
                self.assertEqual(request.call_args.kwargs["timeout"], 120)
                notice = app.setNotice.call_args.args[0]
                self.assertIn("失败", notice["t1"])
                self.assertIn("保留", notice["t2"])

    def test_nonempty_queue_keeps_quality_in_form_payload_and_processes_response(self):
        from MainWindow import MainWindow
        status = {'status': 'estimated', 'staticAttributes': 'estimated'}
        anchor = {'overall': {}}
        app = MainWindow.__new__(MainWindow)
        app.setNotice = Mock()
        app.uploadData = [{'id': 0, 'type': 'replay',
            'data': {'statistics': {'overall': {'attributeStatus': status}}},
            'anchor': anchor}]
        response = io.StringIO(json.dumps({'status': 'success', 'data': [
            {'result': 'success', 'shortID': 123, 'num': 1, 'scoreRank': -1}]}))
        with patch('MainWindow.EDITION', '8.16.5'), \
                patch('MainWindow.get_api_url', return_value='offline://upload'), \
                patch('MainWindow.urllib.request.urlopen', return_value=response) as request:
            app.executeUploadData()
        body = b''.join(request.call_args.args[0].data)
        form = urllib.parse.parse_qs(gzip.decompress(body).decode('utf-8'))
        payload = json.loads(form['jdata'][0])
        self.assertEqual(payload['data'][0]['data']['statistics']['overall']['attributeStatus'], status)
        self.assertEqual(anchor['overall']['shortID'], 123)
        self.assertEqual(app.uploadData, [])


if __name__ == '__main__':
    unittest.main()
