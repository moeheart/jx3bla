"""Compare the interval ledger to the two models, including a real short mitigation spike."""
from collections import Counter
import contextlib
import hashlib
import io
import json
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from replayer.HealingIntervals import HealingIntervalRecorder, interval_stats
from replayer.JclTimingHps import JclTimingHps
from replayer.TimingHps import TimingHps
from test_jcl_timing_hps import action, buff


TIAN = Path(__file__).resolve().parents[1] / '2026-12-05-15-41-21-25人英雄洛阳之战(836)-田承嗣(139382).jcl'


class IntervalProtectionTests(unittest.TestCase):
    def test_same_hit_protection_and_later_heal_keep_their_original_weights(self):
        info = SimpleNamespace(player={'shield', 'defense', 'heal', 'target'}, getName=str, getOcc=lambda _: '2h')
        history = SimpleNamespace(startTime=0, finalTime=300, badPeriodHealerLog=[])
        recorder = HealingIntervalRecorder(info, history, {})
        timing = JclTimingHps(TimingHps(.063, .2), info.player, [])
        timing.health_snapshots['target'] = [(0, 0, 100)]
        timing.buff(buff('2,9334,1', 'shield', 's'))
        timing.buff(buff('2,33086,50', 'defense', 'd'))
        # Gross 60 (30 shield + 30 mitigation), ordinary 60 after 63 ms,
        # then gross 60 (30 lost + 30 mitigation). The second hit closes the window.
        timing.skill(action(2, {'9': 30, '13': 0}, caster='boss'), False)
        timing.skill(action(3, {'6': 60, '14': 0}, caster='heal'), False)
        timing.skill(action(4, {'0': 30, '13': 30}, caster='boss'), False)

        def record(event):
            recorder.add('rhps', event['time'], event['caster'], event['points'])

        for _ in range(2):
            recorder.begin_scoring()
            timing.raid.score(on_credit=record)
            timing.scorer.export(300, info, {}, on_credit=lambda t, c, p: recorder.add('thps', t, c, p))
        data = json.loads(json.dumps(recorder.export(True)))
        slices = [interval_stats(data, [span])['players'] for span in ((0, 189), (189, 252), (252, 300))]
        # rHPS has one budget of 20, shared in proportion to 30 / 30 / 60.
        # tHPS: the immediate 30 and 60 delayed by one half-life both consume
        # 30 units on a separate personal wound of capacity 0.2 * 60.
        score = 12 * (1 - 2 ** (-30 / 12)) / math.log(2)
        expected = {'shield': [(5, score), (0, 0), (0, 0)],
                    'defense': [(5, score), (0, 0), (0, score)],
                    'heal': [(0, 0), (10, score), (0, 0)]}
        whole = interval_stats(data, [[0, 252], [126, 300]])['players']
        for pid, values in expected.items():
            for index, metric in enumerate(('rhps', 'thps')):
                for part, pair in zip(slices, values):
                    self.assertAlmostEqual(part[pid]['sum'][metric], pair[index])
                self.assertAlmostEqual(whole[pid]['sum'][metric], sum(pair[index] for pair in values))

    @unittest.skipUnless(TIAN.is_file(), 'Optional 2026-12-05 heroic Tian Chengsi JCL is unavailable')
    def test_real_242_second_spike_and_neighbor_match_per_player_credit(self):
        from replayer.ActorReplayPro import ActorProReplayer
        from tools.ValidateLuoyang import replay

        self.assertEqual(hashlib.sha256(TIAN.read_bytes()).hexdigest(),
                         'b76c10a55dfe2075de5e21b41cab348e3c15dd15e2ca4071f61570cd9b639db9')
        with patch('socket.socket.connect', side_effect=AssertionError('network forbidden')), \
                patch.object(ActorProReplayer, 'collectRecountCredits', True, create=True), \
                patch.object(ActorProReplayer, 'prepareUpload'), \
                patch('replayer.ReplayerBase.ReplayerBase.prepareUpload'), contextlib.redirect_stdout(io.StringIO()):
            actor = replay(TIAN)
        tracker = actor.combatTracker
        data = tracker.healingIntervals
        offset = data['combatRange'][0]
        for second in (242, 243):
            start = offset + second * 1000
            stats = interval_stats(data, [[start, start + 1000]])
            self.assertEqual(stats['effectiveMs'], 1000)
            for metric in ('rhps', 'thps'):
                channels = Counter()
                for pid, player in stats['players'].items():
                    entries = tracker.recountCredits.healing[metric].get(pid, ())
                    credit = 0.
                    for skill, _, time, points in entries:
                        if start <= time - data['startTime'] < start + 1000:
                            channels[skill.split(',', 1)[0]] += points
                            credit += points
                    self.assertAlmostEqual(player['sum'][metric], credit)
                    self.assertAlmostEqual(player['perSecond'][metric], credit)
                defense = channels['shield'] + channels['mitigation']
                if second == 242:
                    shield, mitigation, net = {'rhps': (19597.91, 175953.33, 265169.00),
                                               'thps': (15134.07, 142633.78, 214827.81)}[metric]
                    self.assertAlmostEqual(channels['shield'], shield, delta=.01)
                    self.assertAlmostEqual(channels['mitigation'], mitigation, delta=.01)
                    self.assertAlmostEqual(sum(channels.values()), net, delta=.01)
                else:
                    self.assertEqual(defense, 0)
                    self.assertGreater(sum(channels.values()), 0)
