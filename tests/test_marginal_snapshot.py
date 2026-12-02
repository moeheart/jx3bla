import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from data.ReplayLibrary import ReplayLibrary, fingerprint
from data.ReplaySession import display_result
from replayer.CombatTracker import CombatTracker
from replayer.RaidHealing import RHPS_MODEL_REVISION
from serverFunc.UpdateReplayRank import _sample_data
from test_cangsheng_rank_collection import replay_record
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
from tools.HealingRank import axis_group
from tools.ReplayRevision import RDPS_ATTRIBUTION_REVISION


class MarginalSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tracker = CombatTracker.__new__(CombatTracker)
        for metric in ('hps', 'ohps', 'rhps', 'ndps', 'rdps', 'mndps', 'mrdps'):
            setattr(self.tracker, metric, {'player': {'42': {
                'name': '甲', 'dps': 25, 'skill': {'1,1,1': {'sum': 250}},
            }}})
        self.tracker.rdpsStatus = {'status': 'supported'}
        self.marginal = {'status': 'supported', 'players': {'42': {
            'innerDps': 91, 'outerDps': 93, 'directSkills': [{'id': '1,1,1', 'dps': 25}],
        }}, 'timeline': [[500, [['42', 250]]]]}
        self.actor = NS(
            bld=NS(info=NS(server='服', battleTime=1795673277, player={'42': NS(name='甲')})),
            startTime=1000, finalTime=11000, battleTime=10000, mapDetail='25人普通洛阳之战',
            bossAnalyseName='史朝义', win=1, statDict=[{'name': '甲', 'occ': '212h'}],
            occResult={}, detail={}, bh=None, attributeStatus=self.tracker.rdpsStatus, potList=[],
            config=NS(item={'general': {}}), combatTracker=self.tracker, window=NS(stat_percent={
                f'lingsu-835-史朝义-{axis_group("835", "史朝义")}-thps-161':
                    {'num': 101, 'value': list(range(101))},
            }),
        )

    def test_local_cache_round_trip_with_and_without_marginal(self):
        self.tracker.rdps['attributionRevision'] = RDPS_ATTRIBUTION_REVISION
        self.tracker.rhps['calculatorRevision'] = RHPS_MODEL_REVISION
        params = get_thps_config(self.actor.mapDetail, self.actor.bossAnalyseName)
        self.tracker.thps = {'status': 'available', **params, 'modelRevision': THPS_MODEL_REVISION,
                             'player': {'42': {'name': '甲', 'hps': 52.8}}}
        self.tracker.healingIntervals = {'duration': 10000, 'events': []}
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'fixture.jcl'
            log.write_bytes(b'fixture')
            stamp = fingerprint(log)
            session = NS(playerEquipment={}, playerEquipmentAnalysed={}, playerEquipmentOwners={})
            library = ReplayLibrary(Path(tmp) / 'replays.sqlite3')
            for with_marginal in (False, True):
                with self.subTest(with_marginal=with_marginal):
                    if with_marginal:
                        self.tracker.marginal = self.marginal
                    snapshot = display_result(self.actor)
                    library.save(log, stamp, 'v', snapshot, session)
                    restored, _ = ReplayLibrary(library.path).load(log, stamp, 'v')
                    self.assertEqual(restored.combatTracker['thps'], self.tracker.thps)
                    self.assertEqual(restored.combatTracker['healingIntervals'], self.tracker.healingIntervals)
                    if with_marginal:
                        self.assertEqual(restored.combatTracker['marginal'], self.marginal)
                    else:
                        self.assertNotIn('marginal', restored.combatTracker)
                    rank = restored.displayRanks['甲']['thps']
                    self.assertEqual((rank['metric'], rank['percent']), ('thps', 52))

    def test_personal_marginal_values_are_queryable_without_entering_rank_or_losing_zero(self):
        from replayer.ReplayerBase import ReplayerBase
        from tools.HealingRank import healing_revision_change, stored_marginal_scores

        replay = ReplayerBase.__new__(ReplayerBase)
        replay.act, replay.mykey = self.tracker, '42'
        replay.window = NS(stat_percent={})
        replay.gameEdition = '161'
        replay.result = {'overall': {'map': self.actor.mapDetail, 'boss': self.actor.bossAnalyseName},
                         'skill': {'general': {}}}
        row = self.marginal['players']['42']
        row.update(innerDps=0, outerDps=None)
        self.tracker.marginal = self.marginal
        replay.getRankFromStat('lingsu')
        self.assertEqual(replay.result['skill']['general'], {'innerDps': 0})
        self.assertEqual(replay.rank['general'], {})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'replay'
            path.write_text(json.dumps(replay.result), encoding='utf-8')
            self.assertEqual(stored_marginal_scores(path, '835', '史朝义'), (0, None))
            row['outerDps'] = -12.5
            replay.getRankFromStat('lingsu')
            self.assertEqual(healing_revision_change(path, replay.result, '835', '史朝义'), 'upgrade')
            path.write_text(json.dumps(replay.result), encoding='utf-8')
            self.assertEqual(stored_marginal_scores(path, '835', '史朝义'), (0, -12.5))
            self.assertEqual(healing_revision_change(path, {'skill': {}}, '835', '史朝义'), 'downgrade')

    def test_repeated_upload_preserves_local_details_and_rank_inputs(self):
        old = self.tracker.generateJson()
        self.assertNotIn('marginal', old)
        self.tracker.marginal = self.marginal
        uploaded = json.loads(json.dumps(self.tracker.generateJson()))
        self.assertEqual(self.tracker.generateJson(), uploaded)
        self.assertEqual(uploaded['marginal']['players'], self.marginal['players'])
        self.assertNotIn('timeline', uploaded['marginal'])
        self.assertIn('timeline', self.tracker.marginal)
        self.assertNotIn('skill', uploaded['rdps']['player']['42'])
        self.assertEqual(self.tracker.rdps['player']['42']['skill']['1,1,1']['sum'], 250)

        row = replay_record('8.16.8', '161')
        personal = {'overall': {'playerID': row[1]}, 'skill': {'general': {'rdps': row[22]}}}
        before = _sample_data(row, dict(personal, act=old), row[16])
        after = _sample_data(row, dict(personal, act=uploaded), row[16])
        self.assertIn('lingsu-835-史朝义-stat-rdps-161', before[0])
        self.assertEqual(after, before)
