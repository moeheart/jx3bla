import os
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from data.ReplaySession import AnalysisCancelled, ReplaySession
from data.RecorderProfiles import RecorderProfile
from window.QtDesktop import DesktopWindow, StableLogs, configure_application
from window.QtSettings import load_desktop_config


class ReplaySessionTests(unittest.TestCase):
    def test_failed_analysis_rolls_back_equipment_and_only_its_uploads(self):
        session = ReplaySession()
        session.playerEquipment['a'] = '上一场'
        session.uploadData.append({'id': 0})
        actor = Mock(available=True, upload=True)
        actor.FirstStageAnalysis.return_value = 0
        def fail():
            session.playerEquipment['a'] = '失败场'
            session.playerEquipmentOwners['b'] = '新角色'
            session.uploadData.append({'id': 1})
            raise ValueError('读取中断')
        actor.OccAnalysis.side_effect = fail
        with patch('data.BattleLogData.BattleLogData', return_value=Mock(log=[1])), \
                patch('replayer.ActorReplayPro.ActorProReplayer', return_value=actor):
            with self.assertRaisesRegex(ValueError, '读取中断'):
                session.analyse(Path('first.jcl'), {})
        self.assertEqual(session.playerEquipment, {'a': '上一场'})
        self.assertEqual(session.playerEquipmentOwners, {})
        self.assertEqual(session.uploadData, [{'id': 0}])
        self.assertIsNone(session.lastBld)

    def test_partial_encounter_is_joined_to_next_completed_file(self):
        session = ReplaySession()
        first, second = Mock(log=[1]), Mock(log=[2])
        partial, complete = Mock(available=False), Mock(available=True, upload=False)
        partial.FirstStageAnalysis.return_value = complete.FirstStageAnalysis.return_value = 0
        with patch('data.BattleLogData.BattleLogData', side_effect=[first, second]), \
                patch('replayer.ActorReplayPro.ActorProReplayer', side_effect=[partial, complete]):
            self.assertIsNone(session.analyse(Path('a.jcl'), {}))
            self.assertIs(session.lastBld, first)
            partial.OccAnalysis.assert_not_called()
            self.assertIs(session.analyse(Path('b.jcl'), {}), complete)
        second.merge.assert_called_once_with(first)
        self.assertIsNone(session.lastBld)


class WatchTests(unittest.TestCase):
    def test_all_new_and_changed_files_are_delivered_once_after_stable_poll(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            old = folder / '00.jcl'
            old.write_bytes(b'old')
            watcher = StableLogs(folder, '.jcl')
            self.assertEqual(watcher.ready(), [])
            older, newer = folder/'01.jcl', folder/'02.JCL'
            newer.write_bytes(b'new')
            older.write_bytes(b'start')
            self.assertEqual(watcher.ready(), [])
            older.write_bytes(b'finished')
            self.assertEqual(watcher.ready(), [newer])
            self.assertEqual(watcher.ready(), [older])
            self.assertEqual(watcher.ready(), [])
            old.write_bytes(b'replaced')
            self.assertEqual(watcher.ready(), [])
            self.assertEqual(watcher.ready(), [old])


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.session = ReplaySession()
        self.window = DesktopWindow(load_desktop_config(Path(self.folder.name)/'config.ini'),
                                    services=False, session=self.session)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.window.show()
        self.addCleanup(self.window.close)

    def wait_for_batch(self):
        loop = QEventLoop()
        self.window.batchFinished.connect(loop.quit)
        QTimer.singleShot(5000, loop, loop.quit)
        loop.exec()
        self.assertFalse(self.window.busy)

    @staticmethod
    def result(name):
        return SimpleNamespace(bossAnalyseName=name, statDict=[{'name':'队员'}],
               potList=[['队员','2d',1,name,'失误',[],-1]], server='测试服', mapDetail='测试地图',
               timestamp=100, battleTime=42000, win=1, mask=True)

    def test_inferred_victory_label_survives_reopening_the_catalog(self):
        from data.ReplayLibrary import header
        path = Path(self.folder.name) / 'test.jcl'
        result = self.result('突利和顺')
        result.detail = {'winInferred': True}
        for entry in (result, SimpleNamespace(**header(result))):
            self.window._record_row(path, entry)
            self.assertEqual(self.window.history.item(0, 4).text(), '推定通关')
        result.detail = {}
        self.window._record_row(path, result)
        self.assertEqual(self.window.history.item(0, 4).text(), '通关')

    def test_startup_update_waits_for_loot_and_keeps_download_available_after_later(self):
        from Constants import EDITION
        window = self.window
        url = 'https://example.test/download'
        metadata = {'version': '99.0.0', 'announcement': '测试公告', 'url': url, 'rateEdition': 1}
        observed = []

        def choose_loot():
            intro = self.app.activeModalWidget()
            for _ in range(100):
                if window.update_indicator.isVisible():
                    break
                QTest.qWait(10)
            observed.append((intro.windowTitle(), self.app.activeModalWidget() is intro,
                             window.update_indicator.isVisible()))
            next(b for b in intro.buttons() if b.text() == '打开掉率推算').click()

        with patch('tools.Preload.read_rate_cache', return_value=(1, {})), \
                patch('window.QtDesktop.get_api_url', return_value='https://example.test/getAnnouncement') as endpoint, \
                patch('window.QtDesktop.get_logs_url', return_value='https://example.test/'), \
                patch('window.QtDesktop.urllib.request.urlopen', return_value=io.BytesIO(json.dumps(metadata).encode())):
            QTimer.singleShot(0, choose_loot)
            window._startup()
        endpoint.assert_called_once_with('/getAnnouncement', {'edition': EDITION})
        self.assertEqual(observed, [('9.0 新功能 · 掉率推算', True, True)])
        QTest.qWait(300)
        self.assertIs(self.app.activeModalWidget(), window.loot_dialog)
        window.loot_dialog.close()
        for _ in range(100):
            if isinstance(self.app.activeModalWidget(), QMessageBox):
                break
            QTest.qWait(10)
        update = self.app.activeModalWidget()
        self.assertEqual(update.windowTitle(), '发现新版本')
        self.assertIn('是否更新', update.text())
        with patch('window.QtDesktop.QDesktopServices.openUrl') as open_url:
            next(b for b in update.buttons() if b.text() == '稍后').click()
            window.signals.service.emit({'announcement': metadata})
            QTest.qWait(50)
            self.assertIsNone(self.app.activeModalWidget())
            self.assertTrue(window.update_indicator.isVisible())
            self.assertIs(window.update_indicator.parentWidget(), window.announce_btn)
            open_url.assert_not_called()

            def download_later():
                dialog = self.app.activeModalWidget()
                next(b for b in dialog.findChildren(QPushButton) if b.text() == '打开更新下载页').click()
                dialog.accept()
            QTimer.singleShot(0, download_later)
            window.announce_btn.click()
            self.assertEqual(open_url.call_args.args[0].toString(), url)

    def test_only_newer_version_prompts_and_confirmation_opens_download(self):
        from Constants import EDITION
        window = self.window
        for version in (EDITION, '8.16.8', 'invalid', ''):
            window.signals.service.emit({'announcement': {'version': version, 'url': 'https://example.test/'}})
            self.app.processEvents()
            self.assertFalse(window.update_indicator.isVisible())
            self.assertFalse(window.update_prompt_timer.isActive())
        with patch('window.QtDesktop.QDesktopServices.openUrl') as open_url:
            window.signals.service.emit({'announcement': {'version': '99.0.0', 'url': 'https://example.test/new'}})
            QTest.qWait(30)
            update = self.app.activeModalWidget()
            self.assertEqual(update.windowTitle(), '发现新版本')
            next(b for b in update.buttons() if b.text() == '前往更新').click()
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].toString(), 'https://example.test/new')

    def test_sequential_results_use_one_worker_and_recover_after_bad_file(self):
        self.window.config.item['general']['mask'] = 1
        calls = []
        def analyse(path, config):
            self.assertNotEqual(threading.current_thread(), threading.main_thread())
            calls.append(path.stem)
            if path.stem=='b':
                raise ValueError('格式错误')
            return self.result(path.stem)
        with patch.object(self.session, 'analyse', side_effect=analyse), \
                patch('window.QtDesktop.display_result',side_effect=lambda actor:actor):
            self.window.enqueue_files(['c.jcl','b.jcl','a.jcl'])
            self.wait_for_batch()
        self.assertEqual(calls, ['a','b','c'])
        self.assertEqual(self.window.history.rowCount(), 2)
        self.assertEqual(len(self.window.failures), 1)
        self.assertEqual(self.window.progress_bar.text(), '已处理 3 / 3 场')
        self.assertEqual(self.window.progress_bar.value(), self.window.progress_bar.maximum())
        self.window.nav[1].click()
        self.assertEqual(self.window.summary.item(0,0).text(), '队员01')
        self.assertEqual(self.window.summary.item(0,0).toolTip(), '队员')
        self.assertEqual(self.window.summary.item(0,3).text(), '-2')

    def test_local_mask_switch_updates_open_fight_and_summary(self):
        from PySide6.QtWidgets import QCheckBox
        from window.QtResults import BattleView

        window = self.window
        result = self.result('测试首领')
        result.statDict[0]['name'] = result.potList[0][0] = '测试玩家'
        window._result(Path('saved.jcl'), result)
        window.nav[1].click()
        view = window.open_result(0).findChild(BattleView)
        self.assertEqual(window.summary.item(0, 0).text(), '测试玩家')
        self.assertEqual(view.team_table.model().index(0, 0).data(), '测试玩家')
        version = window.library_version

        def change_mask():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QCheckBox, 'general.mask').toggle()
            dialog.accept()

        with patch.object(window, 'discover_library') as scan, patch.object(self.session, 'analyse') as analyse:
            for label in ('队员01', '测试玩家'):
                QTimer.singleShot(0, change_mask)
                window.settings()
                self.assertEqual(window.library_version, version)
                self.assertEqual(window.summary.item(0, 0).text(), label)
                cell = view.team_table.model().index(0, 0)
                self.assertEqual(cell.data(), label)
                if label == '队员01':
                    self.assertEqual(cell.data(Qt.ItemDataRole.ToolTipRole), '测试玩家')
                    self.assertEqual(window.summary.item(0, 0).toolTip(), '测试玩家')
            scan.assert_not_called()
            analyse.assert_not_called()
        self.assertEqual(result.potList[0][0], '测试玩家')
        self.assertEqual(self.session.uploadData, [])

    def test_preview_reads_online_services_without_submitting_a_replay(self):
        window = self.window
        window.services, window.upload_replays, window.rates = True, False, {}
        def analyse(path, config):
            self.session.addUploadData({'type': 'replay', 'data': {}, 'anchor': {}})
            return self.result(path.stem)
        with patch.object(self.session, 'analyse', side_effect=analyse), \
                patch('window.QtDesktop.display_result', side_effect=lambda actor: actor), \
                patch.object(window, '_upload') as send:
            window.enqueue_files(['preview.jcl'])
            self.wait_for_batch()
            self.assertEqual(len(self.session.uploadData), 1)
            self.assertFalse(window.upload_btn.isEnabled())
            self.assertIn('本地实测', window.online_label.text())
            window.upload()
            send.assert_not_called()

    def test_fresh_analysis_uploads_and_retry_respects_updated_visibility(self):
        self.window.services = True
        self.window.rates = {}
        self.window.config.item['general']['autoupload'] = 0  # A stale caller cannot disable submission.
        sent = []
        def analyse(path, config):
            self.session.addUploadData({'type': 'replay', 'data': {'public': 1}, 'anchor': {}})
            return self.result(path.stem)
        def submit():
            sent.append(self.session.uploadData[0]['data']['public'])
            if len(sent) == 1:
                raise OSError('offline')
            self.session.uploadData.clear()
        with patch.object(self.session, 'analyse', side_effect=analyse), \
                patch('window.QtDesktop.display_result', side_effect=lambda actor: actor), \
                patch('ConfigTools.ensure_user_uuid', return_value='mock-uuid'), \
                patch.object(self.session, 'executeUploadData', side_effect=submit):
            self.window.enqueue_files(['private.jcl'])
            self.wait_for_batch()
            self.assertEqual(sent, [1])
            self.assertTrue(self.window.upload_btn.isEnabled())
            self.window.config.saveSettings({'general': {'public': 0}})
            self.window.upload_btn.click()
            self.wait_for_batch()
        self.assertEqual(sent, [1, 0])
        self.assertFalse(self.session.uploadData)

    def test_offline_batch_defers_resending_growing_queue_until_retry(self):
        self.window.services, self.window.rates = True, {}
        sizes = []

        def analyse(path, config):
            self.session.addUploadData({'type': 'replay', 'data': {}, 'anchor': {}})
            return self.result(path.stem)

        def submit():
            sizes.append(len(self.session.uploadData))
            if len(sizes) > 1:
                self.session.uploadData.clear()

        with patch.object(self.session, 'analyse', side_effect=analyse), \
                patch('window.QtDesktop.display_result', side_effect=lambda actor: actor), \
                patch('ConfigTools.ensure_user_uuid', return_value='mock-uuid'), \
                patch.object(self.session, 'executeUploadData', side_effect=submit):
            self.window.enqueue_files(['a.jcl', 'b.jcl', 'c.jcl'])
            self.wait_for_batch()
            self.assertEqual(sizes, [1])
            self.assertEqual(len(self.session.uploadData), 3)
            self.window.upload_btn.click()
            self.wait_for_batch()
        self.assertEqual(sizes, [1, 3])
        self.assertFalse(self.session.uploadData)

    def test_manual_writeback_on_enabling_then_memory_cache_and_fresh_analysis(self):
        from PySide6.QtWidgets import QCheckBox
        from time import monotonic, sleep
        from data.PanelHealing import panel_fingerprint
        from data.RecountFile import pack_payload, parsed_recount_path, parsed_uuid, read_payload
        from replayer.RaidHealing import RHPS_MODEL_REVISION
        from replayer.RecountCredits import RecountCredits

        root = Path(self.folder.name)
        now = 1796109466
        current_time = patch('data.RecountWriteback.time.time', return_value=now)
        current_time.start()
        self.addCleanup(current_time.stop)
        game = root / 'MY#DATA'
        userdata = game / 'account' / 'userdata'
        logs, history = userdata / 'combat_logs', userdata / 'fight_stat'
        logs.mkdir(parents=True)
        history.mkdir()
        window = self.window
        window.config.saveSettings({'general': {'basepath': str(logs), 'jx3path': str(game)}})
        self.assertFalse(window.config.item['general']['recountwriteback'])
        fights = {}
        originals = {}
        for i, boss in enumerate(('内存', '缓存', '新场', '旧本')):
            started = now + 60 * i
            uuid = f'123::test_id::{started}'
            prefix = f'2026-12-01-15-{17 + i}-46'
            map_name = '25人英雄冷龙峰' if boss == '旧本' else '25人普通洛阳之战'
            map_id = '670' if boss == '旧本' else '835'
            path = logs / f'{prefix}-{map_name}({map_id})-{boss}(123).jcl'
            path.write_text(f'0\t0\t{started}\t0\t1\t{{true,"{uuid}",0}}\n', encoding='utf8')
            native = history / f'{prefix}_{boss}_10.fstt.jx3dat'
            native.write_bytes(pack_payload(f'return {{"{uuid}","{boss}",[4]={started},[6]=10,[7]=10000}}'.encode()))
            fights[path] = boss, uuid, started, parsed_recount_path(native)
            originals[native] = (native.stat().st_mtime_ns, native.read_bytes())
        memory, cached, fresh, old = fights
        calls = []

        def analyse(session, path, config, *, recount_only=False):
            boss, uuid, started, _ = fights[path]
            markers = [(True, uuid, started, 0, 0, 0), (False, uuid, started + 10, 0, 0, 10000)]
            map_name = '25人英雄冷龙峰' if path == old else '25人普通洛阳之战'
            info = SimpleNamespace(map=map_name, server='测试服', player={}, npc={}, battleTime=started,
                                   recountMarkers=markers, panelFingerprint=panel_fingerprint(path))
            capture = recount_only or session.recount_requested(info)
            calls.append((path, recount_only, capture))
            tracker = SimpleNamespace(rdps={'player': {}}, rhps={'player': {}, 'calculatorRevision': RHPS_MODEL_REVISION},
                                      thps={'status': 'unavailable'}, hps={}, ohps={}, ndps={}, mrdps={}, mndps={},
                                      rdpsStatus={}, recountCredits=RecountCredits() if capture else None)
            return SimpleNamespace(bossAnalyseName=boss, mapDetail=info.map, window=session, config=config,
                                   bld=SimpleNamespace(info=info, log=[]), combatTracker=tracker, collectRecountCredits=capture,
                                   startTime=0, finalTime=10000, battleTime=10000, win=1, statDict=[], occResult={},
                                   attributeStatus={}, potList=[], detail={}, bh=None)

        def wait_until(check):
            deadline = monotonic() + 5
            while not check() and monotonic() < deadline:
                self.app.processEvents()
                sleep(.01)
            self.assertTrue(check(), f'桌面操作超时，已记录错误 {window.failures}')

        def open_and_wait(path):
            window.history.selectRow(window.catalog_rows[path])
            self.assertTrue(window.detail_btn.isEnabled())
            window.detail_btn.click()
            uuid = fights[path][1]
            wait_until(lambda: not window.busy and window.recount_writer.done(uuid)
                       and not (window.recount_thread and window.recount_thread.is_alive()))
            self.assertIn(window.paths.index(path), window.dialogs)
            window.dialogs[window.paths.index(path)].close()

        def enable():
            dialog = self.app.activeModalWidget()
            dialog.findChild(QCheckBox, 'general.recountwriteback').setChecked(True)
            dialog.accept()

        with patch.object(ReplaySession, 'analyse', analyse), patch('window.QtSettings._confirm_recount_write', return_value=True):
            window.enqueue_files([memory, cached])
            self.wait_for_batch()
            self.assertCountEqual(calls, [(memory, False, False), (cached, False, False)])
            self.assertFalse(window.recount_writer.path.exists())
            self.assertFalse(any(row[3].exists() for row in fights.values()))
            QTimer.singleShot(0, enable)
            window.settings_btn.click()
            wait_until(lambda: fresh in window.catalog_rows)
            first_snapshot = window.results[window.paths.index(memory)]
            open_and_wait(memory)
            self.assertIs(window.results[window.paths.index(memory)], first_snapshot)
            self.assertEqual(calls[-1], (memory, True, True))
            self.assertFalse(fights[cached][3].exists())
            window.close()

            window = DesktopWindow(load_desktop_config(root / 'config.ini'), services=False, discover=True)
            self.addCleanup(window.close)
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            window.show()
            wait_until(lambda: cached in window.saved)
            self.assertFalse(window.results)
            self.assertTrue(window.config.item['general']['recountwriteback'])
            open_and_wait(cached)
            open_and_wait(fresh)
            self.assertCountEqual(calls, [(memory, False, False), (cached, False, False), (memory, True, True),
                                          (cached, True, True), (fresh, False, True)])

            # A new real-time result and its cached copy both follow the scope switch.
            window.watch_btn.click()
            self.assertTrue(window.watch_btn.isChecked())
            window._watch_files(window.watch_generation, [old])
            wait_until(lambda: not window.busy and old in window.paths)
            self.assertEqual(calls[-1], (old, False, False))
            window.watch_btn.click()
            window.open_path(old)
            self.assertFalse(fights[old][3].exists())
            self.assertFalse(window.recount_writer.done(fights[old][1]))
            window.dialogs[window.paths.index(old)].close()

            def enable_old_raids():
                dialog = self.app.activeModalWidget()
                option = dialog.findChild(QCheckBox, 'general.recountwritebacknoncurrent')
                self.assertFalse(option.isChecked())
                option.setChecked(True)
                dialog.accept()

            QTimer.singleShot(0, enable_old_raids)
            window.settings_btn.click()
            open_and_wait(old)
            self.assertEqual(calls[-1], (old, True, True))
            outputs = {dest: (dest.stat().st_mtime_ns, dest.read_bytes()) for _,_,_,dest in fights.values()}
            for path, (_, uuid, _, dest) in fights.items():
                self.assertTrue(read_payload(dest).startswith(f'return {{"{parsed_uuid(uuid)}",'.encode()))
                window.history.selectRow(window.catalog_rows[path])
                self.assertTrue(window.reanalyse_btn.isEnabled())
                window.reanalyse_btn.click()
                wait_until(lambda: not window.busy)
                self.assertEqual(calls[-1], (path, False, False))
            for file, (mtime, data) in {**originals, **outputs}.items():
                self.assertEqual((file.stat().st_mtime_ns, file.read_bytes()), (mtime, data))
            self.assertCountEqual(history.iterdir(), [*originals, *outputs])
            self.assertEqual(window.failures, [])

    def test_cancel_interrupts_safe_checkpoint_and_does_not_drain_future_jobs(self):
        started = threading.Event()
        proceed = threading.Event()
        calls = []
        def analyse(path, config):
            calls.append(path.name)
            started.set()
            self.assertTrue(proceed.wait(3))
            self.session.checkpoint()
        with patch.object(self.session, 'analyse', side_effect=analyse):
            self.window.enqueue_files(['a.jcl','b.jcl'])
            self.assertTrue(started.wait(3))
            self.window.enqueue_files(['c.jcl'])
            self.window.cancel_batch()
            self.window.enqueue_files(['d.jcl'])
            proceed.set()
            self.wait_for_batch()
        self.assertEqual(calls, ['a.jcl'])
        self.assertEqual(self.window.pending, [])
        self.assertEqual(self.window.failures, [])
        self.assertEqual(self.window.progress_bar.text(), '已停止 · 已处理 0 / 3 场')
        self.assertLess(self.window.progress_bar.value(), self.window.progress_bar.maximum())
        self.session.checkpoint()

    def test_batch_progress_tracks_stages_and_appended_files(self):
        started, proceed = threading.Event(), threading.Event()
        calls = []
        def analyse(path, config):
            calls.append(path.stem)
            if path.stem == 'a':
                self.session.setNotice({'readPercent': 50})
                started.set()
                if not proceed.wait(3):
                    raise RuntimeError('等待下一份日志超时')
                self.session.setNotice({'replayStage': '分析战斗事件'})
                raise ValueError('损坏的战斗')
            return None  # A partial segment is also a processed input.
        bar = self.window.progress_bar
        values = []
        bar.valueChanged.connect(values.append)
        with patch.object(self.session, 'analyse', side_effect=analyse):
            self.window.enqueue_files(['a.jcl'])
            self.assertTrue(started.wait(3))
            self.app.processEvents()
            self.assertEqual(bar.text(), '第 1 / 1 场 · 读取日志 50%')
            self.assertGreater(bar.value(), 0)
            self.assertLess(bar.value(), bar.maximum())
            self.window.enqueue_files(['a.jcl', 'b.jcl'])
            self.assertEqual(bar.text(), '第 1 / 2 场 · 读取日志 50%')
            proceed.set()
            self.wait_for_batch()
        self.assertEqual(calls, ['a', 'b'])
        self.assertEqual(bar.text(), '已处理 2 / 2 场')
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(values, sorted(values))
        self.assertIn('本批有 1 项错误', self.window.status_label.text())

    def test_reanalysis_preserves_scores_and_manual_notes_only_for_same_encounter(self):
        path = Path('same.jcl')
        old = self.result('首领')
        self.window._result(path, old)
        old.potList[0][6] = 3
        old.potList.append(['队员', '2d', 0, '首领', '[手动] 补救', [], 1])
        self.window._result(path, self.result('首领'))
        self.assertEqual([p[6] for p in self.window.results[0].potList], [3, 1])
        self.window._result(path, self.result('新首领'))
        self.assertEqual([p[6] for p in self.window.results[0].potList], [-1])
        self.assertEqual(self.window.history.rowCount(), 1)

    def test_stale_live_signals_do_not_start_new_work(self):
        with patch.object(self.window, 'enqueue_files') as queue:
            self.window._watch_files(0,['stale.jcl'])
            self.window.watch_stop=threading.Event()
            self.window._stop_watch()
            self.window._watch_files(0,['stale.jcl'])
            queue.assert_not_called()

    def test_real_time_indicator_follows_live_listener_and_settings(self):
        window = self.window
        window.folder = None
        window.watch_btn.click()
        self.assertFalse(window.watch_btn.isChecked())
        self.assertFalse(window.watch_indicator.isVisible())
        window.folder = Path(self.folder.name)
        window.watch_btn.click()
        self.app.processEvents()
        self.assertTrue(window.watch_btn.isChecked())
        self.assertTrue(window.watch_indicator.isVisible())
        self.assertGreater(window.watch_indicator.x(), window.watch_btn.geometry().right())
        self.assertIn('停止监听', window.watch_btn.text())
        from PySide6.QtWidgets import QCheckBox
        def enable_writeback():
            dialog = self.app.activeModalWidget()
            dialog.findChild(QCheckBox, 'general.recountwriteback').setChecked(True)
            dialog.accept()
        with patch.object(window, 'discover_library'), patch('window.QtSettings._confirm_recount_write', return_value=True):
            QTimer.singleShot(0, enable_writeback)
            window.settings()
        self.assertEqual(window.config.item['general']['recountwriteback'], 1)
        self.assertTrue(window.watch_btn.isChecked())
        window._watch_error(window.watch_generation, '测试监听错误')
        self.assertFalse(window.watch_indicator.isVisible())
        self.assertFalse(window.watch_btn.isChecked())
        window.watch_btn.click()
        window.watch_btn.click()
        self.assertFalse(window.watch_indicator.isVisible())
        self.assertFalse(window.watch_btn.isChecked())

    def test_multi_select_clicks_survive_refresh_and_parse_only_marked_fights(self):
        from PySide6.QtTest import QTest
        from data.ReplayLibrary import list_logs

        folder = Path(self.folder.name).resolve()
        self.window.library = None
        def refresh(roles=None):
            self.window._catalog_ready(self.window.catalog_generation, (roles, folder, list_logs(folder), {}, None))
        def click(name, modifier=Qt.KeyboardModifier.NoModifier):
            row = self.window.catalog_rows[folder / name]
            table = self.window.history
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier,
                             table.visualItemRect(table.item(row, 0)).center())

        for name in ('a.jcl', 'b.jcl', 'c.jcl'):
            (folder / name).touch()
        refresh()
        self.app.processEvents()
        self.window.multi_select.click()
        self.assertEqual(self.window.selected_paths(), [])
        for name in ('c.jcl', 'a.jcl', 'b.jcl', 'b.jcl'):
            click(name)
        chosen = {folder / 'a.jcl', folder / 'c.jcl'}
        self.assertEqual(set(self.window.selected_paths()), chosen)
        self.assertEqual(self.window.detail_btn.text(), '解析所选 2 场')

        (folder / 'd.jcl').touch()
        refresh()
        self.assertEqual(set(self.window.selected_paths()), chosen)
        refresh([RecorderProfile('记录角色', folder, '', '', None, ())])
        self.assertEqual(set(self.window.selected_paths()), chosen)
        with patch.object(self.session, 'analyse', side_effect=lambda path, config: self.result(path.stem)) as analyse, \
                patch('window.QtDesktop.display_result', side_effect=lambda actor: actor), \
                patch.object(self.window, 'open_result') as open_result:
            self.window.detail_btn.click()
            self.wait_for_batch()
            self.assertEqual([call.args[0].name for call in analyse.call_args_list], ['a.jcl', 'c.jcl'])
            self.assertEqual(set(self.window.selected_paths()), chosen)
            open_result.assert_not_called()

        self.window.multi_select.click()
        click('a.jcl')
        self.assertEqual(self.window.detail_btn.text(), '打开复盘')
        click('c.jcl', Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(set(self.window.selected_paths()), chosen)

    def test_selecting_main_window_recorder_lists_entire_directory_without_analysis(self):
        folder = Path(self.folder.name)
        for name in ['甲','乙']:
            directory = folder/name
            directory.mkdir()
            (directory/'one.jcl').touch()
            (directory/'two.fstt.jx3dat').touch()
            (directory/'config.jx3dat').touch()
        roles = [RecorderProfile('乙', folder/'乙', '102', '二区', 1796109466, ('曾用名',)),
                 RecorderProfile('甲', folder/'甲', '101', '一区', 1796100000, ())]
        from PySide6.QtTest import QTest
        def wait_for_folder(path):
            for _ in range(100):
                QTest.qWait(10)
                if self.window.folder == path:
                    return
            self.fail('目录扫描未完成')
        with patch('window.QtDesktop.discover_recorder_profiles',return_value=roles), patch.object(self.session,'analyse') as analyse:
            self.window.discover_library()
            wait_for_folder(folder/'乙')
            self.assertEqual([self.window.recorder.itemText(i) for i in range(2)], ['乙', '甲'])
            self.assertIn('最近战斗', self.window.recorder.itemData(0, Qt.ItemDataRole.ToolTipRole))
            self.assertEqual(self.window.history.rowCount(),1)
            self.assertEqual(self.window.row_path(0).name, 'one.jcl')
            self.assertEqual(self.window.history.item(0,3).text(),'未解析')
            self.window.select_recorder(1)
            wait_for_folder(folder/'甲')
            self.assertEqual(self.window.config.item['general']['playername'],'甲')
            self.assertEqual(self.window.config.item['general']['recorderuid'],'101')
            self.assertEqual(self.window.recorder.currentText(),'甲')
            # A renamed role and another role using its old name must stay distinct.
            roles[:] = [RecorderProfile('甲', folder/'乙', '102', '二区', 1796109466, ()),
                        RecorderProfile('新甲', folder/'甲', '101', '一区', 1796100000, ('甲',))]
            self.window._catalog_ready(self.window.catalog_generation, (roles, folder/'甲', {}, {}, None))
            self.assertEqual(self.window.recorder.currentText(), '新甲')
            self.assertEqual(self.window.config.item['general']['playername'], '新甲')
            # The same migration works for a saved selection from before UID was persisted.
            self.window.config.saveSettings({'general': {'playername': '甲', 'recorderuid': ''}})
            self.window._catalog_ready(self.window.catalog_generation, (roles, folder/'甲', {}, {}, None))
            self.assertEqual(self.window.config.item['general']['recorderuid'], '101')
            self.assertEqual(self.window.recorder.currentText(), '新甲')
            analyse.assert_not_called()

    def test_refresh_preserves_saved_ranks_when_new_download_omits_that_stage(self):
        result = self.result('田承嗣')
        result.mapDetail = '25人普通洛阳之战'
        result.timestamp = 1793228399  # test-server stage 160
        result.rankEdition = 10
        result.displayRanks = {'甲': {'thps': {'percent': 91}}}
        self.window.rates = {'lingsu-835-田承嗣-stat-rdps-161': {'num': 2, 'value': '[0]'}}
        self.window.rate_edition = 11
        self.assertFalse(self.window._refresh_ranks(result))
        self.assertEqual(result.rankEdition, 10)
        self.assertEqual(result.displayRanks['甲']['thps']['percent'], 91)

    def test_cached_generation_adds_all_four_cell_percentiles_to_an_open_old_fight(self):
        from tools.HealingRank import axis_group
        from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
        from window.QtResults import BattleView
        result = self.result('田承嗣')
        result.mapDetail = '25人普通洛阳之战'
        result.timestamp = 1795673277
        result.statDict = [{'name': '队员', 'occ': '2h', 'rdps': 60, 'ndps': 30, 'rhps': 45, 'thps': 88}]
        result.occResult = {'队员': {'occ': '2h', 'result': {'overall': {}}}}
        axis = dict(get_thps_config(result.mapDetail, '田承嗣'), modelRevision=THPS_MODEL_REVISION,
                    status='available', player={'1': {'name': '队员', 'hps': 88}})
        result.combatTracker = {'rdps': {'player': {'1': {'name': '队员', 'dps': 60}}}, 'thps': axis}
        result.attributeStatus = {}
        result.rankEdition = 12
        result.displayRanks = {'队员': {'scope': 'logs', 'metric': 'thps', 'num': 2, 'percent': 0}}
        self.window._result(Path('saved.jcl'), result)
        dialog = self.window.open_result(0)
        view = dialog.findChild(BattleView)
        self.assertTrue(view.open_player('队员'))
        self.assertEqual(view.personal_rank.text(), '0%')
        group = axis_group(result.mapDetail, '田承嗣')
        sample = {f'lijingyidao-835-田承嗣-{metric}-161': {'num': 8, 'value': list(range(101))}
                  for metric in ('stat-rdps', 'stat-ndps', 'stat-rhps', f'{group}-thps')}
        with patch.object(self.session, 'analyse') as analyse:
            self.window.signals.service.emit({'rateEdition': 12, 'rates': sample})
            self.app.processEvents()
            self.assertEqual(view.personal_rank.text(), '88%')
            self.assertEqual(view.team_table.model().index(0, 6).data(), '88%')
            for col, (metric, percent) in enumerate([('rDPS', 60), ('nDPS', 30), ('rHPS', 45), ('tHPS', 88)], 2):
                tip = view.team_table.model().index(0, col).data(Qt.ItemDataRole.ToolTipRole)
                self.assertIn(metric, tip)
                self.assertIn(f'第 {percent} 百分位，样本 8 人', tip)
            self.assertIn('样本 8 人', view.personal_rank.toolTip())
            self.assertEqual(result.rankEdition, 12)
            self.window.signals.service.emit({'rateEdition': 13, 'rates': {}})
            self.app.processEvents()
            self.assertEqual(result.rankEdition, 12)
            self.assertEqual(view.current_player, '队员')
            analyse.assert_not_called()
