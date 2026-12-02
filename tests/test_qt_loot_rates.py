import hashlib
import time
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox, QWidget

from ConfigTools import Config
from data import LootClient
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
