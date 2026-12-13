import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from window.QtDesktop import DesktopWindow
from window.QtOnlineReplay import OnlineReplayDialog, load_public_replay
from window.QtSettings import load_desktop_config


class OnlineReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_old_and_current_channel_reports_use_the_returned_rank(self):
        current = {'overall': {'playerID': "小'云"}, 'skill': {'dgsn': {'HPS': 90}, 'dgsnCast': {'num': 12}},
                   'rank': {'dgsnCast': {'num': {'num': 0, 'percent': 0}}}}
        old = {'overall': {}, 'skill': {'dgsn': {'num': 198}}}
        for report, rank_key, expected in ((current, 'dgsnCast', 12), (old, 'dgsn', 198)):
            rank = {rank_key: {'num': {'num': 20, 'percent': 42}},
                    'general': {'rdps': {'num': 88, 'percent': 75}}}
            response = {'available': 1, 'raw': json.dumps(report), 'rank': json.dumps(rank)}
            with self.subTest(expected=expected), patch('window.QtOnlineReplay.get_api_url', return_value='http://offline.invalid'), \
                    patch('window.QtOnlineReplay.urlopen', return_value=io.BytesIO(json.dumps(response).encode())):
                record = load_public_replay('42')
                person = next(iter(record['occResult'].values()))
            self.assertEqual(record['displayRanks'], {})
            self.assertEqual(person['result']['skill']['dgsn']['num'], expected)
            self.assertEqual(person['rank']['dgsn']['num'], {'num': 20, 'percent': 42})
            self.assertEqual(person['occ'], '212h')

    def test_healer_summary_uses_only_the_ranked_standard_axis(self):
        from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
        overall = {'playerID': '治疗', 'edition': '灵素复盘', 'map': '25人普通洛阳之战', 'boss': '阿史那承庆'}
        standard = dict(get_thps_config(overall['map'], overall['boss']), modelRevision=THPS_MODEL_REVISION, hps=100)
        custom = dict(standard, halfLifeSeconds=1, hps=999)
        rank = {'stat': {'rdps': {'num': 100, 'percent': 99}, 'ndps': {'num': 39, 'percent': 0},
                         'rhps': {'num': 15, 'percent': 4}, 'hps': {'num': 0, 'percent': 0},
                         'mrdps': {'num': 4, 'percent': 62}},
                'healer': {'thps': {'num': 8, 'percent': 23}}}
        for healer, expected in (({'thps': standard, 'thpsCustom': custom}, 23),
                                 ({'thpsCustom': custom}, None), ({'thps': custom}, None)):
            report = {'overall': overall, 'healer': healer, 'skill': {'dgsn': {'HPS': 1}}}
            reply = json.dumps({'available': 1, 'rank': rank, 'raw': report,
                                'quality': {'rankEligible': {'mrdps': False}}}).encode()
            with self.subTest(healer=healer), patch('window.QtOnlineReplay.get_api_url', return_value='http://offline.invalid'), \
                    patch('window.QtOnlineReplay.urlopen', return_value=io.BytesIO(reply)):
                result = load_public_replay('42')
            comparisons = result['displayRanks']['治疗']
            self.assertEqual(comparisons.get('thps', {}).get('percent'), expected)
            self.assertEqual({k: v['percent'] for k, v in comparisons.items() if k != 'thps'},
                             {'rdps': 99, 'ndps': 0, 'rhps': 4})

    def test_main_window_id_lookup_opens_only_personal_data_and_allows_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            window = DesktopWindow(load_desktop_config(Path(tmp) / 'config.ini'), services=False)
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            window.show()
            try:
                button = next(b for b in window.findChildren(QPushButton) if b.text() == '按 ID 查看复盘')
                button.click()
                dialog = window.findChild(OnlineReplayDialog)
                raw = {'overall': {'playerID': '测试队员', 'edition': '灵素复盘pro', 'boss': '田承嗣', 'mask': 1},
                       'skill': {'dgsn': {'num': 3}}, 'equip': {'score': 1234}}
                replies = [{'available': 0, 'text': '数据未公开。'}, {'available': 1, 'raw': raw}]
                def response(*args, **kwargs):
                    return io.BytesIO(json.dumps(replies.pop(0)).encode())
                def wait_for_job():
                    for _ in range(100):
                        if dialog.job is None:
                            return
                        QTest.qWait(10)
                    self.fail('在线复盘读取未完成')
                with patch('window.QtOnlineReplay.get_api_url', return_value='http://offline.invalid'), \
                        patch('window.QtOnlineReplay.urlopen', side_effect=response) as fetch:
                    dialog.identifier.setText('无效')
                    dialog.load_button.click()
                    fetch.assert_not_called()
                    dialog.identifier.setText('42')
                    dialog.load_button.click()
                    wait_for_job()
                    self.assertIn('未公开', dialog.status.text())
                    self.assertIsNone(dialog.view)
                    dialog.load_button.click()
                    wait_for_job()
                self.assertEqual(dialog.view.current_player, '测试队员')
                self.assertFalse(hasattr(dialog.view, 'tabs'))
                self.assertEqual(dialog.view.result['equip']['score'], 1234)
                self.assertIn('测试队员', dialog.view.player_selector.currentText())
                window.nameMaskChanged.emit(True)
                self.assertNotIn('测试队员', dialog.view.player_selector.currentText())
                self.assertEqual(dialog.view.current_player, '测试队员')
                window.nameMaskChanged.emit(False)
                self.assertIn('测试队员', dialog.view.player_selector.currentText())
                self.assertEqual(window.paths, [])
                self.assertEqual(window.session.uploadData, [])
                dialog.close()
            finally:
                window.close()
