import json
import os
import unittest
from types import SimpleNamespace

from replayer.BattleHistory import BattleHistory
from replayer.HealingIntervals import HealingIntervalRecorder, interval_presets, interval_stats

try:
    from PySide6.QtWidgets import QApplication, QWidget
except ImportError:
    QApplication = None


def healing_ledger():
    info = SimpleNamespace(player={'N': None, 'D': None}, getName=lambda pid: pid, getOcc=lambda pid: '2d')
    bh = BattleHistory(4000, 14000)
    bh.setBadPeriod(8000, 9000)
    bh.setCritPeriod(5000, 7000)
    bh.setCritPeriod(6000, 8500)
    bh.setCritPeriod(11000, 12000)
    bh.critPeriodDesc = '两轮承伤'
    bh.calBadPeriod()
    recorder = HealingIntervalRecorder(info, bh, {'N': '2h'})
    for time, metric, amount in (
            (14000, 'hps', 70), (12000, 'hps', 80), (11000, 'rhps', 30), (5000, 'hps', 12),
            (5000, 'hps', 8), (4000, 'thps', 2), (8000, 'hps', 100), (11000, 'thps', 10)):
        recorder.add(metric, time, 'N', amount)
    recorder.add('hps', 15000, 'N', 999)
    recorder.add('hps', 14000, 'NPC', 999)
    return recorder


class HealingIntervalTests(unittest.TestCase):
    def test_adjacent_ranges_partition_even_the_last_event(self):
        data = json.loads(json.dumps(healing_ledger().export(True)))
        full = interval_stats(data, [[0, 10000]])
        early = interval_stats(data, [[0, 7000]])
        late = interval_stats(data, [[7000, 10000]])
        self.assertEqual(full['elapsedMs'], 10000)
        self.assertEqual(full['effectiveMs'], 9000)
        self.assertEqual(full['players']['N']['sum'], dict(hps=270, rhps=30, thps=12))
        for key, amount in full['players']['N']['sum'].items():
            self.assertEqual(early['players']['N']['sum'][key] + late['players']['N']['sum'][key], amount)
        self.assertEqual(full['players']['N']['perSecond']['hps'], 27)
        self.assertAlmostEqual(full['players']['N']['perSecond']['rhps'], 30/9)
        self.assertEqual(data['players']['N']['occ'], '2h')
        self.assertEqual(data['players']['N']['events'][1], [1000, 20, 0, 0])

    def test_boss_critical_union_and_phase(self):
        data = healing_ledger().export(True)
        detail = {'phasePeriods': [{'name': '聚邪', 'start': 11000, 'end': 15000}]}
        presets = dict(interval_presets(data, detail))
        self.assertEqual(presets['首领关键段合计'], [[1000, 4500], [7000, 8000]])
        self.assertEqual(presets['聚邪'], [[7000, 10000]])
        selected = interval_stats(data, presets['首领关键段合计'] + [presets['关键段 1'][0]])
        self.assertEqual(selected['players']['N']['sum'], {'hps': 120, 'rhps': 30, 'thps': 10})
        self.assertEqual((selected['elapsedMs'], selected['effectiveMs']), (4500, 4000))

    def test_trimmed_lifetime_and_game_panel_clock(self):
        base = healing_ledger()
        recorder = HealingIntervalRecorder(base.info, base.bh, base.occupations, (4500, 9000))
        for t in (4000, 4500, 9000, 9001):
            recorder.add('hps', t, 'N', 50)
        data = recorder.export(True, panel_time=4000, effective_time=3500)
        self.assertEqual(data['critical'], [[500, 4000]])
        self.assertEqual(data['excluded'], [[3500, 4500]])
        self.assertEqual(data['players']['N']['events'], [[0, 50, 0, 0], [4500, 50, 0, 0]])
        self.assertEqual(interval_stats(data, [[0, 4500]])['players']['N']['perSecond']['hps'], 25)
        self.assertEqual(interval_stats(data, [[0, 500]])['players']['N']['perSecond']['hps'], 100)

    def test_exclusion_and_unavailable_are_distinct_from_zero(self):
        data = healing_ledger().export(False, rhps_available=False)
        selected = interval_stats(data, [[4000, 5000]])
        self.assertEqual(selected['players']['N']['sum'], {'hps': 100, 'rhps': None, 'thps': None})
        self.assertEqual(selected['players']['N']['perSecond']['hps'], 100)
        self.assertIsNone(selected['players']['N']['perSecond']['rhps'])
        self.assertEqual(selected['players']['D']['sum']['hps'], 0)
        self.assertIsNone(interval_stats(data, [[5000, 4000]])['players']['N']['perSecond']['hps'])

    def test_tail_panel_healing_and_per_player_away_time(self):
        base = healing_ledger()
        recorder = HealingIntervalRecorder(base.info, base.bh, base.occupations, (5000, 9000), (4000, 12000))
        for t in (4000, 5000, 9000, 12000):
            recorder.add('hps', t, 'N', 50)
        for _ in range(2):
            recorder.begin_scoring()
            for t in (4000, 5000, 9000, 12000):
                recorder.add('rhps', t, 'N', 40)
        data = recorder.export(True, panel_time=8050, panel_away={'N': 2})
        full = interval_stats(data, [[0, 8000]])['players']['N']
        self.assertEqual(full['sum'], dict(hps=200, rhps=80, thps=0))
        self.assertEqual(full['perSecond']['hps'], 33)
        tail = interval_stats(data, [[5000, 8000]])
        self.assertEqual(tail['effectiveMs'], 0)
        self.assertEqual(tail['players']['N']['sum'], dict(hps=100, rhps=0, thps=0))
        self.assertEqual(interval_stats(data, [[0, 5000]])['players']['N']['sum']['rhps'], 80)

    def test_authoritative_whole_panel_and_partial_timing_quality(self):
        recorder = healing_ledger()
        recorder.info.panelAwayPeriods = {'N': [(5500, 6000)]}
        data = recorder.export(True, panel_totals={'N': 300}, panel_mismatch={'N'}, panel_away={'N': 1})
        full = interval_stats(data, [[0, 10000]])['players']['N']
        self.assertEqual((full['sum']['hps'], full['perSecond']['hps'], full['panelMismatch']), (300, 33, False))
        partial = interval_stats(data, [[1000, 2000]])['players']['N']
        self.assertEqual((partial['sum']['hps'], partial['perSecond']['hps'], partial['panelMismatch']), (20, 40, True))

    def test_negative_effective_amount_is_a_panel_correction(self):
        recorder = healing_ledger()
        recorder.add('hps', 5000, 'N', -7)
        recorder.add('rhps', 5000, 'N', -7)
        data = recorder.export(True)
        partial = interval_stats(data, [[1000, 1001]])['players']['N']
        self.assertEqual(partial['sum'], {'hps': 13, 'rhps': -7, 'thps': 0})

    def test_panel_keeps_fractional_recount_clock(self):
        recorder = healing_ledger()
        data = recorder.export(True, panel_totals={'N': 40000}, panel_time=4999, panel_away={'N': 1})
        full = interval_stats(data, [[0, data['durationMs']]])
        self.assertEqual(full['players']['N']['perSecond']['hps'], 40000000 // 3999)


@unittest.skipUnless(QApplication, 'PySide6 is optional in source-only environments')
class HealingIntervalViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def test_select_critical_and_custom_windows(self):
        from window.QtHealingInterval import HealingIntervalDialog
        parent = QWidget()
        parent._redact = lambda name: '匿名'
        dialog = HealingIntervalDialog(parent, healing_ledger().export(True), {})
        dialog.selector.setCurrentIndex(dialog.selector.findText('首领关键段合计'))
        self.assertIn('两轮承伤', dialog.status.text())
        model = dialog.table.model()
        self.assertEqual(model.data(model.index(0, 0)), '匿名')
        self.assertEqual(float(model.data(model.index(0, 2))), 7.5)
        dialog.selector.setCurrentIndex(0)
        dialog.start.setValue(8)
        dialog.end.setValue(7)
        self.assertEqual(dialog.table.model().rowCount(), 0)
        self.assertIn('结束时间', dialog.status.text())
        dialog.close()
        parent.close()

    def test_battle_view_opens_interval_dialog_and_explains_older_cache(self):
        from unittest.mock import patch
        from tests.test_qt_results import fixture
        from window.QtResults import BattleView
        actor = fixture()
        old = BattleView(actor)
        old.tabs.setCurrentIndex(2)
        self.assertFalse(old.healing_interval_button.isEnabled())
        self.assertIn('重新解析', old.healing_interval_button.toolTip())
        actor.combatTracker['healingIntervals'] = healing_ledger().export(True)
        with patch('window.QtHealingInterval.show_interval') as show:
            view = BattleView(actor)
            view.tabs.setCurrentIndex(2)
            view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
            self.assertFalse(view.healing_interval_button.isHidden())
            view.healing_interval_button.click()
            show.assert_called_once_with(view, actor.combatTracker['healingIntervals'], view.detail)
        view.close()
        old.close()
