import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from window.QtDesktop import DesktopWindow, configure_application
from window.QtMingyiSettings import INCORRECT
from window.QtSettings import load_desktop_config


class MingyiDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        self.data = self.base / 'MY#DATA'
        for uid in ('123', '456'):
            directory = self.data / (uid + '@zhcn_hd')
            directory.mkdir(parents=True)
            (directory / 'info.jx3dat').write_bytes(
                f'return {{uid="{uid}",name="同名",server="区服{uid}"}}'.encode('gb18030'))
        self.config = load_desktop_config(self.base / 'config.ini')
        self.config.saveSettings({'general': {'jx3path': str(self.data)}})
        self.window = DesktopWindow(self.config, services=False)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.window.show()
        self.addCleanup(self.window.close)
        self.row = self.window.mingyi
        self.window.discover_library()
        self.wait(lambda: self.window.recorder.count() == 2 and self.row.warning.isVisible())

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not predicate():
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate())

    def db_path(self, uid):
        return self.data / (uid + '@zhcn_hd') / 'config' / 'settings.db'

    def operate(self, accept):
        prompts = []
        real_exec = QMessageBox.exec
        def respond(box):
            prompts.append((box.windowTitle(), box.text(), box.informativeText()))
            if box.windowTitle() == '一键设置茗伊相关选项':
                requested = '备份并设置' if accept else '取消'
                button = next(b for b in box.buttons() if b.text() == requested)
                QTimer.singleShot(0, button.click)
                return real_exec(box)
            return 0
        with patch.object(QMessageBox, 'exec', respond):
            self.row.apply_btn.click()
            if accept:
                self.wait(lambda: len(prompts) == 2 and not self.row.jobs)
        return prompts

    def test_blank_roles_and_all_role_confirmation_refresh_and_writeback(self):
        self.assertFalse((self.data / '123@zhcn_hd/userdata/combat_logs').exists())
        self.assertEqual(self.row.warning.text(), INCORRECT)
        self.assertTrue(self.row.refresh_btn.isVisible())
        cancel, = self.operate(False)
        self.assertIn('所有本地账号和角色', cancel[2])
        self.assertIn('#b42318', cancel[2])
        self.assertIn('写操作', cancel[2])
        self.assertIn('当前未开启解析结果回填', cancel[2])
        self.assertFalse(self.db_path('123').exists())
        self.assertFalse(self.db_path('456').exists())

        self.operate(True)
        self.assertFalse(self.row.warning.isVisible())
        self.assertFalse(self.row.refresh_btn.isVisible())
        key = 'MY_Recount.bSaveHistoryOnExFi'
        for uid in ('123', '456'):
            with closing(sqlite3.connect(self.db_path(uid))) as db:
                self.assertIsNone(db.execute('SELECT value FROM data WHERE key=?', (key,)).fetchone())

        self.config.saveSettings({'general': {'recountwriteback': 1}})
        with patch('window.QtSettings.SettingsDialog.exec', return_value=1):
            self.window.settings()
        self.wait(lambda: self.row.refresh_btn.isVisible() and not self.row.jobs)
        self.assertIn('脱离战斗时保存数据', self.row.warning.toolTip())
        confirmation, complete = self.operate(True)
        self.assertIn('还将开启「脱离战斗时保存数据」', confirmation[2])
        self.assertIn('小退后再上线', complete[1])
        self.assertIn('备份目录', complete[2])
        self.assertTrue((self.base / 'backups' / '茗伊设置').is_dir())
        self.assertFalse(self.row.warning.isVisible())

    def test_new_selection_and_manual_refresh_use_exact_role(self):
        _, complete = self.operate(True)
        self.assertIn('2 个角色', complete[2])
        selected = self.window.recorder.itemData(1)
        with closing(sqlite3.connect(self.db_path(selected.uid))) as db, db:
            db.execute('DELETE FROM data WHERE key=?', ('MY_Recount.bEnable',))
        self.window.select_recorder(1)
        self.wait(lambda: self.row.warning.isVisible() and self.window.folder == selected.folder)
        self.assertIn('记录战斗统计数据', self.row.warning.toolTip())
        with closing(sqlite3.connect(self.db_path(selected.uid))) as db, db:
            db.execute("INSERT INTO data SELECT 'MY_Recount.bEnable', value FROM data WHERE key='MY_CombatLogs.bEnable'")
        self.row.refresh_btn.click()
        self.wait(lambda: not self.row.warning.isVisible())
        self.assertFalse(self.row.refresh_btn.isVisible())

    def test_warning_and_refresh_fit_compact_window(self):
        self.window.resize(1080, 700)
        self.app.processEvents()
        self.window.resize(670, 415)
        self.app.processEvents()
        self.assertEqual(self.window.size().toTuple(), (670, 415))
        label = self.row.warning
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        self.assertLess(self.row.apply_btn.geometry().right(), label.x())
        self.assertLess(label.geometry().right(), self.row.refresh_btn.x())
