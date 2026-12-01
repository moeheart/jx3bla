"""Regression coverage for offline first use and Qt settings editing."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ConfigTools import Config, ensure_user_uuid

try:
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtGui import QTextDocument
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QDialogButtonBox, QLineEdit, QPushButton, QSpinBox
    from window.QtSettings import LicenseDialog, SettingsDialog, load_desktop_config, offer_recount_writeback
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    QApplication = None


class OfflineConfigTests(unittest.TestCase):
    def test_old_automatic_haste_default_migrates_once_and_edits_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.ini"
            path.write_text("[LingSuAnalysis]\nSpeed=8780\n[XiangZhiAnalysis]\nspeed=8780\nspeedforce=1\n"
                            "[BuTianAnalysis]\nspeed=928\n", encoding="utf-8")
            config = Config(path, offline=True)
            self.assertEqual([config.item[g]["speed"] for g in ("lingsu", "xiangzhi", "butian", "lijing", "yunchang")],
                             [2024, 8780, 928, 2024, 2024])
            config.saveSettings({"lingsu": {"speedforce": 1}, "lijing": {"speed": 8780}})
            saved = Config(path, offline=True)
            self.assertEqual(saved.item["lingsu"]["speed"], 2024)
            self.assertEqual(saved.item["lijing"]["speed"], 8780)

    def test_migrates_visibility_without_exposing_old_private_replays(self):
        cases = [
            ("", 1),
            ("[General]\nAutoUpload=0\n[XiangZhiAnalysis]\nPublic=1\n", 0),
            ("[General]\nAutoUpload=1\n[LingSuAnalysis]\nPublic=0\n", 0),
            ("[General]\nPublic=1\nAutoUpload=0\n[LingSuAnalysis]\nPublic=0\n", 1),
        ]
        for old, expected in cases:
            with self.subTest(old=old), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.ini"
                path.write_text(old, encoding="utf-8")
                config = Config(path, offline=True)
                self.assertEqual(config.item["general"]["public"], expected)
                config.saveSettings({"general": {"team": "abc"}})
                self.assertNotIn("autoupload", path.read_text("utf-8").lower())
                reloaded = Config(path, offline=True)
                self.assertEqual(reloaded.item["general"]["public"], expected)
                self.assertNotIn("public", reloaded.item["lingsu"])

    def test_legacy_format_and_inactive_options_are_retired(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.ini"
            logs = Path(directory) / 'userdata' / 'combat_logs'
            logs.mkdir(parents=True)
            path.write_text(f"[General]\nDataType=jx3dat\nBasePath={logs.with_name('fight_stat')}\nColor=old\nText=old\nTrivia=1\n"
                            "[ActorAnalysis]\nActive=old\nCheckAll=old\n"
                            "[XiangZhiAnalysis]\nCalTank=1\n[Extension]\nColor=keep\n", encoding="utf-8")
            config = Config(path, offline=True)
            self.assertEqual(config.item["general"]["datatype"], "jcl")
            self.assertEqual(config.item["general"]["basepath"], str(logs))
            self.assertTrue({"color", "text", "trivia"}.isdisjoint(config.item["general"]))
            self.assertTrue({"active", "checkall"}.isdisjoint(config.item["actor"]))
            self.assertNotIn("caltank", config.item["xiangzhi"])
            config.saveSettings({"general": {"datatype": "jx3dat", "trivia": 1, "team": "测试团"}})
            saved = path.read_text("utf-8")
            self.assertNotIn("jx3dat", saved.lower())
            self.assertNotIn("caltank", saved.lower())
            self.assertNotIn("trivia", saved.lower())
            self.assertNotIn("=old", saved)
            self.assertIn("Color=keep", saved)
            self.assertIn("BasePath=" + str(logs), saved)
            self.assertEqual(config.item["general"]["datatype"], "jcl")

    def test_gbk_unicode_percent_and_unknown_settings_survive_incremental_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chosen-settings.ini"
            path.write_bytes("[General]\nteam=原团队\nCaseKey=80%\n[Extension]\nExtra=未知字段\n".encode("gbk"))
            with patch("ConfigTools.request_user_uuid", side_effect=AssertionError("offline")):
                config = Config(path, offline=True)
                self.assertEqual(config.item["general"]["team"], "原团队")
                config.saveSettings({"general": {"team": "新团队"}})
                actual = path.read_text("utf-8")
                self.assertIn("CaseKey=80%", actual)
                self.assertIn("Extra=未知字段", actual)
                self.assertEqual(Config(path, offline=True).item["general"]["team"], "新团队")

    def test_legacy_healer_stacking_setting_is_retired_on_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.ini"
            path.write_text("[LingSuAnalysis]\nStack=3\n[Extension]\nStack=keep\n", encoding="utf-8")
            config = Config(path, offline=True)
            self.assertNotIn("stack", config.item["lingsu"])
            config.saveSettings({"general": {"team": "test"}})
            self.assertNotIn("Stack=3", path.read_text("utf-8"))
            self.assertIn("Stack=keep", path.read_text("utf-8"))

    def test_failed_atomic_replace_keeps_both_config_and_original_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"settings.ini"
            path.write_text("[General]\nteam=before\n", encoding="utf-8")
            config = Config(path, offline=True)
            with patch("ConfigTools.os.replace", side_effect=PermissionError("busy")), self.assertRaises(PermissionError):
                config.saveSettings({"general": {"team": "after"}})
            self.assertEqual(config.item["general"]["team"], "before")
            self.assertEqual(path.read_text("utf-8"), "[General]\nteam=before\n")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_two_config_objects_share_the_online_identity_and_unrelated_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.ini"
            first, second = Config(path, offline=True), Config(path, offline=True)
            with patch("ConfigTools.request_user_uuid", return_value="sample-id") as request:
                self.assertEqual(ensure_user_uuid(first), "sample-id")
                second.saveSettings({"general": {"team": "second"}})
                self.assertEqual(ensure_user_uuid(second), "sample-id")
            request.assert_called_once_with()
            self.assertEqual(Config(path, offline=True).item["general"]["team"], "second")


@unittest.skipUnless(QApplication, "Qt desktop dependencies required")
class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.ini"
        self.config = load_desktop_config(self.path)

    def dialog(self):
        result = SettingsDialog(self.config)
        self.addCleanup(result.deleteLater)
        result.show()
        return result

    def wait_for(self, condition):
        for _ in range(200):
            self.app.processEvents()
            if condition():
                return
            QTest.qWait(5)
        self.fail("Qt worker did not complete")

    def test_license_requires_explicit_check(self):
        dialog = LicenseDialog()
        button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        self.assertFalse(button.isEnabled())
        dialog.findChild(QCheckBox).setChecked(True)
        self.assertTrue(button.isEnabled())
        dialog.reject()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

    def answer_write_warning(self, action):
        prompt = {}
        def answer():
            box = self.app.activeModalWidget()
            prompt["default"] = box.defaultButton().text()
            doc = QTextDocument()
            doc.setHtml(box.informativeText())
            prompt["text"] = doc.toPlainText()
            phrase = doc.find("请自行评估风险")
            prompt["color"] = phrase.charFormat().foreground().color().name()
            if action == "关闭窗口":
                box.close()
            elif action == "Esc":
                QTest.keyClick(box, Qt.Key.Key_Escape)
            else:
                button = next((button for button in box.buttons() if button.text() == action), None)
                if button:
                    button.click()
                else:
                    box.reject()
        QTimer.singleShot(0, answer)
        return prompt

    def test_writeback_offer_once_for_existing_config_and_later_settings_change(self):
        for action in ("立即开启", "稍后再说", "关闭窗口"):
            with self.subTest(action=action):
                self.path.write_text("[General]\nteam=旧版设置\n", encoding="utf-8")
                self.config = load_desktop_config(self.path)
                self.assertEqual(self.config.item["general"]["recountwriteback"], 0)
                prompt = self.answer_write_warning(action)
                offer_recount_writeback(self.config, None)
                self.assertEqual(prompt["default"], "稍后再说")
                self.assertIn("默认仅回写当前激活的副本", prompt["text"])
                self.assertIn("如果官方认定此功能违规", prompt["text"])
                self.assertEqual(prompt["color"], "#b42318")
                self.config = load_desktop_config(self.path)
                general = self.config.item["general"]
                self.assertEqual(general["recountwriteback"], int(action == "立即开启"))
                self.assertEqual(general["recountwritebackintro"], 1)
                self.assertEqual(general["recountwritebackriskseen"], 1)
                self.assertEqual(general["recountwritebacknoncurrent"], 0)
                self.assertEqual(general["team"], "旧版设置")
                with patch("window.QtSettings.QMessageBox", side_effect=AssertionError("重复引导")):
                    offer_recount_writeback(self.config, None)
                dialog = self.dialog()
                option = dialog.findChild(QCheckBox, "general.recountwriteback")
                if not option.isChecked():
                    self.answer_write_warning("确认开启")
                option.click()
                dialog.accept()
                saved = load_desktop_config(self.path).item["general"]
                self.assertEqual(saved["recountwriteback"], int(action != "立即开启"))
                self.assertEqual(saved["recountwritebackintro"], 1)

    def test_previous_writeback_users_choose_once_and_previous_deferrals_are_respected(self):
        old = "[General]\nrecountwritebackintro=1\nrecountwriteback="
        self.path.write_text(old + "0\n", encoding="utf8")
        with patch("window.QtSettings._confirm_recount_write", side_effect=AssertionError("重复提示")):
            offer_recount_writeback(load_desktop_config(self.path), None)
        for action in ("继续启用", "关闭回写", "关闭窗口"):
            with self.subTest(action=action):
                self.path.write_text(old + "1\n", encoding="utf8")
                prompt = self.answer_write_warning(action)
                offer_recount_writeback(load_desktop_config(self.path), None)
                self.assertEqual(prompt["default"], "关闭回写")
                self.assertEqual(prompt["color"], "#b42318")
                saved = load_desktop_config(self.path)
                self.assertEqual(saved.item["general"]["recountwriteback"], int(action == "继续启用"))
                self.assertEqual(saved.item["general"]["recountwritebackriskseen"], 1)
                with patch("window.QtSettings._confirm_recount_write", side_effect=AssertionError("重复提示")):
                    offer_recount_writeback(saved, None)
                    dialog = SettingsDialog(saved)
                    dialog.accept()

    def test_declining_previous_activation_disables_writes_even_if_ini_is_readonly(self):
        self.config.saveSettings({"general": {"recountwriteback": 1, "recountwritebackintro": 1}})
        previous = self.path.read_bytes()
        self.answer_write_warning("Esc")
        with patch.object(self.config, "saveSettings", side_effect=OSError("只读")), \
                patch("window.QtSettings.QMessageBox.warning") as warning:
            offer_recount_writeback(self.config, None)
        warning.assert_called_once()
        self.assertEqual(self.config.item["general"]["recountwriteback"], 0)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_settings_write_warning_can_be_withdrawn_and_requires_saving(self):
        original = self.path.read_bytes()
        dialog = self.dialog()
        main = dialog.findChild(QCheckBox, "general.recountwriteback")
        extra = dialog.findChild(QCheckBox, "general.recountwritebacknoncurrent")
        dialog.findChild(QLineEdit, "general.team").setText("草稿")
        prompt = self.answer_write_warning("取消")
        main.click()
        self.assertEqual(prompt["default"], "取消")
        self.assertIn("存在被认定为“修改客户端”的可能性", prompt["text"])
        self.assertEqual(prompt["color"], "#b42318")
        self.assertFalse(main.isChecked())
        self.assertFalse(extra.isEnabled())
        self.answer_write_warning("确认开启")
        main.click()
        self.assertTrue(main.isChecked())
        self.assertTrue(extra.isEnabled())
        self.answer_write_warning("关闭窗口")
        extra.click()
        self.assertFalse(extra.isChecked())
        dialog.reject()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.config.item["general"]["recountwriteback"], 0)

    def test_noncurrent_writeback_is_optional_and_remembers_choice_when_main_switch_is_off(self):
        def controls():
            dialog = self.dialog()
            return (dialog, dialog.findChild(QCheckBox, "general.recountwriteback"),
                    dialog.findChild(QCheckBox, "general.recountwritebacknoncurrent"))

        dialog, main, extra = controls()
        self.assertFalse(extra.isEnabled())
        self.assertFalse(extra.isChecked())
        self.answer_write_warning("确认开启")
        main.setChecked(True)
        self.assertTrue(extra.isEnabled())
        self.assertFalse(extra.isChecked())
        self.answer_write_warning("确认开启")
        extra.setChecked(True)
        dialog.accept()
        self.config = load_desktop_config(self.path)
        dialog, main, extra = controls()
        self.assertTrue(extra.isChecked())
        main.setChecked(False)
        self.assertFalse(extra.isEnabled())
        dialog.accept()
        self.config = load_desktop_config(self.path)
        dialog, main, extra = controls()
        self.assertFalse(main.isChecked())
        self.assertFalse(extra.isEnabled())
        self.assertTrue(extra.isChecked())
        self.answer_write_warning("确认开启")
        main.setChecked(True)
        self.assertTrue(extra.isEnabled())
        self.assertTrue(extra.isChecked())
        extra.setChecked(False)
        dialog.accept()
        general = load_desktop_config(self.path).item["general"]
        self.assertEqual((general["recountwriteback"], general["recountwritebacknoncurrent"]), (1, 0))

    def test_only_active_analysis_settings_are_offered(self):
        dialog = self.dialog()
        for key in (("general", "datatype"), ("general", "color"), ("general", "text"), ("general", "trivia"),
                    ("actor", "active"), ("actor", "checkall")):
            self.assertNotIn(key, dialog.fields)
        for key in (("actor", "failthreshold"), ("actor", "filter")):
            self.assertIn(key, dialog.fields)
        self.assertNotIn(("xiangzhi", "caltank"), dialog.fields)

    def test_custom_axis_settings_validate_and_round_trip(self):
        from ConfigTools import get_custom_thps
        dialog = self.dialog()
        self.assertFalse(dialog.thps_seconds.isEnabled())
        dialog.thps_custom.setChecked(True)
        dialog.thps_seconds.setText("-1")
        dialog.accept()
        self.assertIn("有限正数", dialog.status.text())
        self.assertIsNone(get_custom_thps(self.config))
        dialog.thps_seconds.setText("8.25")
        dialog.thps_share.setText("1")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(get_custom_thps(Config(self.path, offline=True)), {"halfLifeSeconds": 8.25, "share": 1.})

    def test_level50_haste_menu_sets_rating_and_keeps_custom_entry(self):
        dialog = self.dialog()
        for group in ('xiangzhi', 'lingsu', 'lijing', 'butian', 'yunchang'):
            speed = dialog.findChild(QSpinBox, group + '.speed')
            presets = dialog.findChild(QPushButton, group + '.hastePresets')
            self.assertEqual(speed.value(), 2024)
            self.assertEqual(presets.text(), '基础公共调息 19 帧')
            actions = presets.menu().actions()
            self.assertEqual(len(actions), 6)
            actions[4].trigger()
            self.assertEqual(speed.value(), 1452)
            speed.setValue(2023)
            self.assertEqual(presets.text(), '基础公共调息 20 帧')
        dialog.accept()
        self.assertEqual(Config(self.path, offline=True).item['lijing']['speed'], 2023)

    def test_reject_leaves_inputs_and_saved_file_untouched(self):
        before = self.path.read_bytes()
        dialog = self.dialog()
        dialog.findChild(QLineEdit, "general.team").setText("draft")
        dialog.findChild(QCheckBox, "general.public").setChecked(False)
        dialog.reject()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.config.item["general"]["team"], "")
        self.assertEqual(self.config.item["general"]["public"], 1)

    def test_saved_fields_include_per_healer_settings_and_preserve_external_edits(self):
        dialog = self.dialog()
        self.assertIsNone(dialog.findChild(QCheckBox, "general.autoupload"))
        self.assertIsNone(dialog.findChild(QCheckBox, "lijing.public"))
        dialog.findChild(QCheckBox, "general.public").setChecked(False)
        spin = dialog.findChild(QSpinBox, "lingsu.speed")
        spin.setValue(-20)
        self.assertEqual(spin.value(), 0)
        spin.setValue(18000)
        self.path.write_text(self.path.read_text("utf-8") + "\n[OtherModule]\nMixedCase=100%\n", encoding="utf-8")
        dialog.accept()
        saved = Config(self.path, offline=True)
        self.assertNotIn("autoupload", saved.item["general"])
        self.assertNotIn("public", saved.item["lijing"])
        self.assertEqual(saved.item["general"]["public"], 0)
        self.assertEqual(saved.item["lingsu"]["speed"], 18000)
        self.assertIn("MixedCase=100%", self.path.read_text("utf-8"))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_user_information_is_lazy_and_runs_off_the_gui_thread(self):
        import threading
        self.config.saveSettings({"user": {"uuid": "sample", "id": "name"}})
        gui = threading.get_ident()
        def respond(endpoint, **fields):
            self.assertNotEqual(threading.get_ident(), gui)
            self.assertEqual((endpoint, fields), ("/getUserInfo", {"uuid": "sample"}))
            return {"exist": 1, "exp": 40, "lvl": 0, "score": 7}
        with patch("window.QtSettings._account_request", side_effect=respond) as request:
            dialog = self.dialog()
            request.assert_not_called()
            dialog.tabs.setCurrentIndex(dialog.account_tab)
            self.wait_for(lambda: "account" not in dialog.jobs)
            self.assertEqual(dialog.user_status.text(), "用户标识有效。")
            self.assertFalse(hasattr(dialog, "level_up"))
            dialog.reject()

    def test_binding_is_deferred_until_saved_and_only_persists_accepted_name(self):
        self.config.saveSettings({"user": {"uuid": "sample"}})
        with patch("window.QtSettings._account_request", side_effect=[{"result":"dupid"},{"result":"success"}]) as request:
            dialog = self.dialog()
            dialog.username.setText("bound")
            request.assert_not_called()
            dialog.accept()
            self.wait_for(lambda: "save_user" not in dialog.jobs)
            self.assertIn("已被使用", dialog.status.text())
            self.assertEqual(Config(self.path, offline=True).userId, "")
            dialog.username.setText("available")
            dialog.accept()
            self.wait_for(lambda: "save_user" not in dialog.jobs)
            self.assertEqual(Config(self.path, offline=True).userId, "available")
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_missing_online_identity_is_replaced_only_after_saving(self):
        self.config.saveSettings({"user": {"uuid": "old", "id": "previous"}})
        with patch("window.QtSettings._account_request", return_value={"exist": 0}), \
                patch("ConfigTools.request_user_uuid", return_value="renewed") as create:
            for save in (False, True):
                dialog = self.dialog()
                dialog.tabs.setCurrentIndex(dialog.account_tab)
                self.wait_for(lambda: "account" not in dialog.jobs)
                self.assertTrue(dialog.make_uuid.isVisible())
                dialog.make_uuid.setChecked(True)
                if save:
                    dialog.accept()
                    self.wait_for(lambda: "save_user" not in dialog.jobs)
                else:
                    dialog.reject()
                    create.assert_not_called()
                    self.assertEqual(Config(self.path, offline=True).userUuid, "old")
            self.assertEqual(self.config.userUuid, "renewed")
            self.assertEqual(Config(self.path, offline=True).userId, "")


if __name__ == "__main__":
    unittest.main()
