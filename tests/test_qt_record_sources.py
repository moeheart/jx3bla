"""Recorder selection, opening its directory and the challenge reminder."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox

from data.RecorderProfiles import RecorderProfile, has_futu_record
from data.ReplayLibrary import signature
from window.QtDesktop import DesktopWindow
from window.QtSettings import SettingsDialog, load_desktop_config


def log_name(zone):
    return f'2026-12-10-20-05-01-{zone}-首领(123).JCL'


class RecordSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ini = self.root / 'config.ini'
        self.roles = [RecorderProfile(str(i), self.root / f'角色 {i}#%', str(i), '测试', None, ())
                      for i in (1, 2, 3)]
        for role in self.roles[:2]:
            role.folder.mkdir()
        (self.roles[0].folder / log_name('25人英雄洛阳之战(836)')).touch()
        (self.roles[1].folder / log_name('25人挑战浮屠寂庐(868)')).touch()
        discover = patch('window.QtDesktop.discover_recorder_profiles', return_value=self.roles)
        discover.start()
        self.addCleanup(discover.stop)
        self.ui = DesktopWindow(load_desktop_config(self.ini), services=False)
        self.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.ui.show()
        self.addCleanup(self.ui.close)
        self.assertFalse(self.ui.open_folder_btn.isEnabled())
        self.ui.discover_library()
        self.wait_scan()
        self.assertEqual(self.ui.folder, self.roles[0].folder)
        self.assertIsNone(self.app.activeModalWidget())

    def wait_scan(self):
        for _ in range(250):
            QTest.qWait(10)
            if not self.ui.discovering:
                self.app.processEvents()
                return
        self.fail('目录扫描超时')

    def select(self, index):
        self.ui.recorder.setCurrentIndex(index)
        self.ui.recorder.activated.emit(index)
        self.assertFalse(self.ui.open_folder_btn.isEnabled())
        self.wait_scan()
        self.assertEqual(self.ui.folder, self.roles[index].folder)

    def prompt(self):
        box = self.app.activeModalWidget()
        self.assertIsInstance(box, QMessageBox)
        self.assertEqual(box.windowTitle(), '挑战提示')
        self.assertEqual(box.text(), '检测到挑战副本的记录，但你还没有设置团队名。是否进行设置以激活名人堂功能？')
        return {button.text(): button for button in box.buttons()}

    def test_map_field_only(self):
        for zone in ('浮屠寂庐', '25人挑戰浮屠寂廬', '洛阳之战_浮屠寂庐(868)', '新名称(868)'):
            self.assertTrue(has_futu_record([Path(log_name(zone))]))
        self.assertFalse(has_futu_record([
            Path('浮屠寂庐(868)') / log_name('25人英雄洛阳之战(836)'),
            Path('2026-12-10-20-05-01-其他(1868)-浮屠寂庐(868).jcl'),
            Path(log_name('浮屠寂庐(868)') + '.bak'), Path('浮屠寂庐.jcl')]))

    def test_open_recorder_and_manual_folder_even_with_pending_watcher(self):
        ui = self.ui
        with patch('window.QtDesktop.QDesktopServices.openUrl', return_value=True) as open_url:
            ui.open_folder_btn.click()
            url = open_url.call_args.args[0]
            self.assertTrue(url.isLocalFile())
            self.assertEqual(Path(url.toLocalFile()), self.roles[0].folder)
            manual = self.root / '手动 日志#%'
            manual.mkdir()
            (manual / log_name('浮屠寂庐(868)')).touch()
            with patch('window.QtDesktop.QFileDialog.getExistingDirectory', return_value=str(manual)):
                ui.folder_btn.click()
            ui.refresh_folder()
            self.wait_scan()
            self.assertIsNone(self.app.activeModalWidget())
            ui.open_folder_btn.click()
            self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), manual)
            with patch.object(Path, 'is_dir', return_value=False):
                ui.open_folder_btn.click()
            self.assertIn('目录不存在', ui.status_label.text())
            self.select(2)
            self.assertFalse(ui.open_folder_btn.isEnabled())
            self.assertFalse(self.roles[2].folder.exists())
            self.assertEqual(open_url.call_count, 2)

    def test_no_is_persistent_across_roles_and_reload(self):
        before = signature(self.ui.config)
        self.select(1)
        self.prompt()['否'].click()
        self.ui.config = load_desktop_config(self.ini)
        self.assertEqual(signature(self.ui.config), before)
        self.assertEqual(self.ui.config.item['general']['challenge868dismissed'], 1)
        self.select(0)
        self.select(1)
        self.assertIsNone(self.app.activeModalWidget())

    def test_yes_opens_team_field_and_saving_suppresses_reminders(self):
        self.select(1)
        focused = []

        def save():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, SettingsDialog):
                focused.append(dialog.focusWidget() is dialog.team_name)
                dialog.team_name.setText('测试团队')
                dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
                if dialog.isVisible():
                    dialog.reject()
            elif dialog:
                dialog.reject()

        QTimer.singleShot(20, save)
        self.prompt()['是'].click()
        self.wait_scan()
        self.assertEqual(focused, [True])
        general = load_desktop_config(self.ini).item['general']
        self.assertEqual(general['team'], '测试团队')
        self.assertEqual(general['challenge868dismissed'], 0)
        self.select(1)
        self.assertIsNone(self.app.activeModalWidget())

    def test_switching_role_cancels_deferred_prompt(self):
        other = QDialog(self.ui)
        other.open()
        self.select(1)
        self.assertTrue(self.ui.challenge_timer.isActive())
        other.reject()
        self.select(0)
        self.assertFalse(self.ui.challenge_timer.isActive())
        self.assertIsNone(self.app.activeModalWidget())

    def test_imported_record_with_other_recorder_does_not_prompt(self):
        path = self.roles[1].folder / log_name('25人挑战浮屠寂庐(868)')
        path.write_bytes(b'0\t1\t{true,"zhcn_hd::server::1796109466::0::42/1::U1/42"}')
        self.assertTrue(has_futu_record([path], '1'))
        self.select(1)
        self.assertIsNone(self.app.activeModalWidget())
