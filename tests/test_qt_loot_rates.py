import time
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from ConfigTools import Config
from window.QtLootRates import LootDialog, PRIVACY, offer_loot
from test_loot_rates import TIME, app_for, make_logs


def await_job(app, dialog):
    deadline = time.monotonic() + 15
    while dialog.job is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert dialog.job is None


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
        assert window.send_button.isEnabled() and config.item['general']['lootscanneduntil'] == 0
        assert '突利和顺' in window.local.toPlainText() and '镇渊石' in window.local.toPlainText()
        with patch('data.LootClient.post', side_effect=OSError('暂时断网')):
            window.send_button.click()
            await_job(app, window)
        assert '断网' in window.status.text() and window.send_button.isEnabled()
        assert config.item['general']['lootscanneduntil'] == 0
        with patch('data.LootClient.post', side_effect=deliver):
            window.send_button.click()
            await_job(app, window)
        assert sent == [preview] and window.json.toPlainText().encode('utf8') == preview
        assert config.item['general']['lootscanneduntil'] > TIME and not window.send_button.isEnabled()
        window.scan_button.click()
        await_job(app, window)
        assert not window.send_button.isEnabled() and '没有新的' in window.status.text()
    window.close()
    parent.close()
