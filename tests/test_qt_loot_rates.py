import hashlib
import json
import sqlite3
import time
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QMessageBox, QWidget

from ConfigTools import Config
from data import LootClient
from data.LootCatalog import LOOT_REVISION, SEASON_START
from window.QtLootRates import LootDialog, PRIVACY, local_report, offer_loot
from test_loot_rates import TIME, app_for, make_logs


def await_job(app, dialog):
    deadline = time.monotonic() + 15
    while dialog.job is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert dialog.job is None


def test_local_estimate_shows_total_including_confirmed_copy():
    record = {'boss': 5, 'items': {'铸天玄晶': 1}, 'bonus': {}, 'inferred': {'铸天玄晶': 2}}
    session = {'start': TIME, 'map': 835, 'records': [record], 'incomplete': [], 'ranged': [], 'unassigned': {}}
    assert '铸天玄晶 ×2（含已确认 1 件）' in local_report([session], [])


def test_local_distribution_marks_candidates_without_counting_them_twice():
    record = {'boss': 1, 'items': {'隐寥囊': 1, '苍黎护腕·段氏': 1}, 'bonus': {},
              'inferred': {'苍黎护腕·万灵': 1, '猫眼石': 5}}
    distribution = {'count': 6, 'units': 11, 'paired': 6,
                    'stage': {'游刃间': 1}, 'mixed': {'玛瑙': 2},
                    'tails': {1: '苍黎护腕·万灵'}, 'shared': {1: {'隐寥囊': 1}}}
    session = {'start': TIME, 'map': 835, 'records': [record], 'incomplete': [], 'ranged': [],
               'unassigned': {'游刃间': 1, '玛瑙': 2}, 'distribution': distribution}
    report = local_report([session], [])
    assert '系统分配　6 条，共 11 件。其中 6 条已匹配获得记录' in report
    assert '隐寥囊（图鉴多源，按分配批次推定首领）' in report
    assert '来源推定　苍黎护腕·万灵（按链接编号排在批次末位的 1 件为加掉候选）' in report
    assert '阶段箱候选（未归首领，仅本地核对）　游刃间' in report
    assert '混合批次（未归首领，仅本地核对）　玛瑙 ×2' in report
    assert '同场另见' not in report and '猫眼石 ×5' in report
    assert all(report.count(item) == 1 for item in ['隐寥囊', '苍黎护腕·万灵', '游刃间', '玛瑙'])
    assert local_report([session], []) == report


def test_local_distribution_preserves_unassigned_remainder_and_legacy_session():
    session = {'start': TIME, 'map': 828, 'records': [], 'incomplete': [], 'ranged': [],
               'unassigned': {'玛瑙': 3, '上品茶饼·兑': 1}}
    legacy = local_report([session], [])
    assert '系统分配' not in legacy and '玛瑙 ×3、上品茶饼·兑' in legacy
    session['distribution'] = {'count': 3, 'units': 4, 'paired': 2, 'stage': {}, 'mixed': {'玛瑙': 2},
                               'tails': {}, 'shared': {}}
    report = local_report([session], [])
    assert '其中 2 条已匹配获得记录' in report
    assert '同场另见（开拍或分配线索）　玛瑙、上品茶饼·兑' in report
    assert '阶段箱候选' not in report and '加掉候选' not in report


def test_distribution_details_stay_on_local_tab(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    config = Config(tmp_path / 'settings.ini', offline=True)
    window = LootDialog(config)
    record = {'map': 835, 'boss': 1, 'opened': TIME, 'items': {'隐寥囊': 1},
              'bonus': {}, 'inferred': {'苍黎护腕·万灵': 1}}
    session = {'start': TIME, 'map': 835, 'records': [record], 'incomplete': [], 'ranged': [],
               'unassigned': {'游刃间': 1}, 'distribution': {
                   'count': 3, 'units': 3, 'paired': 3, 'stage': {'游刃间': 1}, 'mixed': {},
                   'tails': {1: '苍黎护腕·万灵'}, 'shared': {1: {'隐寥囊': 1}}}}
    result = {'sessions': [session], 'combat_only': [], 'battles': [record], 'checkpoint': TIME + 100}
    body = LootClient.prepare([record])[0]
    window.job_finished('scan', ('local-test', result), '')
    assert window.tabs.currentIndex() == 0
    assert '阶段箱候选' in window.local.toPlainText() and '加掉候选' in window.local.toPlainText()
    assert window.json.toPlainText().encode('utf8') == body and window.batches == [body]
    assert '游刃间' not in window.json.toPlainText() and 'distribution' not in window.json.toPlainText()
    assert config.item['general'].get('lootscanneduntil', 0) == 0
    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_local_preview_intro_and_empty_scan_leave_settings_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.setenv('JX3BLA_LOOT_PREVIEW', '1')
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.config = Config(tmp_path / 'settings.ini', offline=True)
    opened = []
    parent.open_loot_rates = lambda: opened.append(True)
    def confirm():
        box = app.activeModalWidget()
        assert '本地复测' in box.windowTitle() and '只发往本机' in box.text()
        next(b for b in box.buttons() if b.text() == '打开本地复测').click()
    with patch.object(parent.config, 'saveSettings') as save:
        QTimer.singleShot(0, confirm)
        offer_loot(parent)
        assert opened == [True]
        window = LootDialog(parent.config, parent)
        empty = {'sessions': [], 'combat_only': [], 'battles': [], 'checkpoint': TIME}
        window.job_finished('scan', ('', empty), '')
        assert not window.send_button.isEnabled() and '重新扫描' in window.status.text()
        save.assert_not_called()
    parent.close()
    parent.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_local_preview_rescans_deduplicates_and_opens_local_statistics(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.setenv('JX3BLA_LOOT_PREVIEW', '1')
    origin = 'http://127.0.0.1:19431'
    monkeypatch.setenv('JX3BLA_LOOT_ORIGIN', origin)
    app = QApplication.instance() or QApplication([])
    make_logs(tmp_path)
    settings = tmp_path / 'settings.ini'
    config = Config(settings, offline=True)
    config.saveSettings({'general': {'lootscanneduntil': TIME + 86400, 'lootscanscope': 'official'}})
    baseline = settings.read_bytes()
    class LocalSettings(dict):
        def get(self, key, default=None):
            assert key not in ('lootscanneduntil', 'lootscanscope')
            return super().get(key, default)
    config.item['general'] = LocalSettings(config.item['general'])
    monkeypatch.setattr('window.QtLootRates.find_recorder_root', lambda _: tmp_path)
    monkeypatch.setattr(LootClient, 'identity', lambda _: 'c' * 64)
    http = app_for(tmp_path / 'local.db').test_client()
    sent = []
    def deliver(path, data, key):
        if path == 'upload':
            sent.append(data)
        response = http.post('/loot/' + path, data=data, content_type='application/json',
                             headers={'Authorization': 'Bearer ' + key})
        assert response.status_code == 200
        return response.get_json()
    monkeypatch.setattr(LootClient, 'post', deliver)
    window = LootDialog(config)
    window.show()
    assert '本地复测' in window.windowTitle()
    assert any('本地贡献不计入正式统计' in label.text() for label in window.findChildren(QLabel))
    assert window.send_button.text() == '上传到本机' and window.stats_button.text() == '打开本地统计'
    for attempt in (0, 1):
        with patch.object(LootClient, 'origin') as start_service:
            window.scan_button.click()
            await_job(app, window)
            start_service.assert_not_called()
        assert window.send_button.isEnabled() and '到本机' in window.status.text()
        body = window.json.toPlainText().encode('utf8')
        if not attempt:
            with patch.object(LootClient, 'post', side_effect=ValueError('模拟本机服务启动失败')):
                window.send_button.click()
                await_job(app, window)
            assert '本地复测失败' in window.status.text() and window.send_button.isEnabled()
        window.send_button.click()
        await_job(app, window)
        assert sent == [body] * (attempt + 1) and not window.send_button.isEnabled()
        assert f'去重后新增 {1-attempt} 场，已有 {attempt} 场' in window.status.text()
        assert f'本地首次贡献 {1-attempt} 场' in window.status.text() and '全服' not in window.status.text()
        assert window.json.toPlainText().encode('utf8') == body
    with patch.object(LootClient, 'origin', return_value=origin), \
         patch('window.QtLootRates.QDesktopServices.openUrl', return_value=True) as browser:
        window.stats_button.click()
        await_job(app, window)
        assert browser.call_args.args[0].toString().startswith(origin + '/loot/#')
        assert '已打开本地统计' in window.status.text() and '保持警长客户端运行' in window.status.text()
    assert settings.read_bytes() == baseline
    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_opt_in_preview_retry_and_resume(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    config = Config(tmp_path / 'settings.ini', offline=True)
    parent = QWidget()
    parent.config = config
    opened = []
    parent.open_loot_rates = lambda: opened.append(True)
    def confirm():
        box = app.activeModalWidget()
        assert isinstance(box, QMessageBox) and PRIVACY in box.text()
        next(b for b in box.buttons() if b.text() == '打开掉率推算').click()
    QTimer.singleShot(0, confirm)
    offer_loot(parent)
    offer_loot(parent)
    assert opened == [True] and config.item['general']['lootintro90'] == 1
    make_logs(tmp_path)
    # An existing 9.0.2 install already scanned past these battles.
    legacy_scope = hashlib.sha256((str(tmp_path).casefold() + '\n' + LootClient.origin()).encode()).hexdigest()
    old_checkpoint = TIME + 86400
    config.saveSettings({'general': {'lootscanscope': legacy_scope, 'lootscanneduntil': old_checkpoint}})
    http = app_for(tmp_path / 'stats.db').test_client()
    sent = []
    def deliver(path, data, key):
        sent.append(data)
        response = http.post('/loot/' + path, data=data, content_type='application/json',
                             headers={'Authorization': 'Bearer ' + key})
        assert response.status_code == 200
        return response.get_json()
    window = LootDialog(config)
    assert window.windowTitle() == '掉率推算'
    assert window.send_button.text() == '确认上传' and window.stats_button.text() == '打开统计列表'
    with patch('window.QtLootRates.find_recorder_root', return_value=tmp_path):
        window.scan_button.click()
        await_job(app, window)
        preview = window.json.toPlainText().encode('utf8')
        assert window.send_button.isEnabled() and config.item['general']['lootscanneduntil'] == old_checkpoint
        assert '突利和顺' in window.local.toPlainText() and '镇渊石' in window.local.toPlainText()
        with patch('data.LootClient.post', side_effect=OSError('暂时断网')):
            window.send_button.click()
            await_job(app, window)
        assert '断网' in window.status.text() and window.send_button.isEnabled()
        assert config.item['general']['lootscanscope'] == legacy_scope
        assert config.item['general']['lootscanneduntil'] == old_checkpoint
        with patch('data.LootClient.post', side_effect=deliver):
            window.send_button.click()
            await_job(app, window)
        assert sent == [preview] and window.json.toPlainText().encode('utf8') == preview
        assert config.item['general']['lootscanneduntil'] > TIME and not window.send_button.isEnabled()
        assert Config(config.filename, offline=True).item['general']['lootscanscope'] != legacy_scope
        window.scan_button.click()
        await_job(app, window)
        assert not window.send_button.isEnabled() and '没有新的' in window.status.text()
    window.close()
    parent.close()
    window.deleteLater()
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_upgrade_from_903_reuploads_whole_season_after_interrupted_batch(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    chat_db = make_logs(tmp_path)
    opened = [SEASON_START + 1 + i * 7200 for i in range(257)]
    with sqlite3.connect(chat_db) as db:
        template = db.execute('SELECT time,hash,type,talker,text,msg FROM ChatLog').fetchall()
        db.execute('DELETE FROM ChatLog')
        for stamp in [SEASON_START - 3600, *opened]:
            db.executemany('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)',
                           [(stamp + ts - TIME, *fields) for ts, *fields in template])

    settings = tmp_path / 'settings.ini'
    old_scope = hashlib.sha256(f'{str(tmp_path).casefold()}\n{LootClient.origin()}\n2'.encode()).hexdigest()
    old_checkpoint = opened[-1] + 900
    Config(settings, offline=True).saveSettings({'general': {
        'lootscanscope': old_scope, 'lootscanneduntil': old_checkpoint}})
    stamp = old_checkpoint + 86400
    monkeypatch.setattr('data.LootScanner.time.time', lambda: stamp)
    monkeypatch.setattr('window.QtLootRates.find_recorder_root', lambda _: tmp_path)
    stats_db = tmp_path / 'stats.db'
    client = app_for(stats_db).test_client()
    attempts = []

    def deliver(path, data, key):
        attempts.append(data)
        if len(attempts) == 2:
            raise OSError('模拟第二批中断')
        response = client.post('/loot/' + path, data=data, content_type='application/json',
                               headers={'Authorization': 'Bearer ' + key})
        assert response.status_code == 200
        return response.get_json()

    monkeypatch.setattr('data.LootClient.post', deliver)
    first = LootDialog(Config(settings, offline=True))
    first.scan_button.click()
    await_job(app, first)
    preview = list(first.batches)
    bodies = [json.loads(body) for body in preview]
    assert [len(body['battles']) for body in bodies] == [256, 1]
    assert LOOT_REVISION > 2 and all(body['revision'] == LOOT_REVISION for body in bodies)
    assert [r['opened'] for body in bodies for r in body['battles']] == opened
    headers = {'Authorization': 'Bearer ' + LootClient.identity(first.config)}
    for body in bodies:
        ack = client.post('/loot/upload', json={**body, 'revision': 2}, headers=headers)
        assert ack.get_json()['newBattles'] == len(body['battles'])
    first.send_button.click()
    await_job(app, first)
    assert '第二批中断' in first.status.text()
    with sqlite3.connect(stats_db) as db:
        assert dict(db.execute('SELECT revision,count(*) FROM encounter GROUP BY revision')) == {2: 1, LOOT_REVISION: 256}
    first.close()
    saved = Config(settings, offline=True)
    assert (saved.item['general']['lootscanscope'], saved.item['general']['lootscanneduntil']) == (old_scope, old_checkpoint)

    retry = LootDialog(saved)
    retry.scan_button.click()
    await_job(app, retry)
    assert retry.batches == preview
    retry.send_button.click()
    await_job(app, retry)
    assert '上传完成' in retry.status.text() and attempts == preview + preview
    saved = Config(settings, offline=True).item['general']
    assert saved['lootscanscope'] != old_scope and saved['lootscanneduntil'] == stamp
    with sqlite3.connect(stats_db) as db:
        assert db.execute('SELECT opened,revision FROM encounter ORDER BY opened').fetchall() == [
            (t, LOOT_REVISION) for t in opened]
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (len(opened),)
    retry.scan_button.click()
    await_job(app, retry)
    assert not retry.batches
    retry.close()
    first.deleteLater()
    retry.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_desktop_entry_closes_and_reopens_during_jobs(tmp_path, monkeypatch):
    from window.QtDesktop import DesktopWindow

    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    config = Config(tmp_path / 'settings.ini', offline=True)
    shell = DesktopWindow(config, services=False)
    shell.show()
    app.processEvents()
    loot, settings = shell.loot_btn, shell.settings_btn
    assert loot.parentWidget() is settings.parentWidget()
    assert loot.x() == settings.x() and loot.width() == settings.width()
    assert loot.geometry().bottom() < settings.y()

    def accept_intro():
        box = app.activeModalWidget()
        next(button for button in box.buttons() if button.text() == '打开掉率推算').click()

    QTimer.singleShot(0, accept_intro)
    offer_loot(shell)
    dialog = shell.loot_dialog
    assert app.activeModalWidget() is dialog
    assert dialog.close()
    assert not dialog.isVisible() and app.activeModalWidget() is None
    loot.click()
    assert shell.loot_dialog is dialog
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible()

    make_logs(tmp_path)
    resume_scan = Event()
    def find_root(_):
        assert resume_scan.wait(5)
        return tmp_path

    with patch('window.QtLootRates.find_recorder_root', side_effect=find_root):
        loot.click()
        dialog.scan_button.click()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close).click()
        assert not dialog.isVisible() and dialog.job is not None
        resume_scan.set()
        await_job(app, dialog)

    loot.click()
    assert dialog.send_button.isEnabled()
    preview = dialog.json.toPlainText()
    resume_upload = Event()
    def upload(_config, batches, _step):
        assert resume_upload.wait(5)
        assert len(batches) == 1 and batches[0].decode('utf8') == preview
        return 1, 1, TIME + 7 * 86400

    with patch('data.LootClient.upload', side_effect=upload) as sender:
        dialog.send_button.click()
        assert dialog.close() and not dialog.isVisible()
        loot.click()
        assert dialog.isVisible() and not dialog.send_button.isEnabled()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        resume_upload.set()
        await_job(app, dialog)
        sender.assert_called_once()
    loot.click()
    assert '上传完成' in dialog.status.text() and config.item['general']['lootscanneduntil'] > TIME
    assert dialog.json.toPlainText() == preview and not dialog.send_button.isEnabled()
    resume_stats = Event()
    def ticket(_):
        assert resume_stats.wait(5)
        return 'https://example.invalid/loot/'

    with patch('data.LootClient.statistics_url', side_effect=ticket), \
         patch('window.QtLootRates.QDesktopServices.openUrl') as browser:
        dialog.stats_button.click()
        dialog.close()
        resume_stats.set()
        dialog.finish_pending()
        assert dialog.job is None
        browser.assert_not_called()
    shell.close()
