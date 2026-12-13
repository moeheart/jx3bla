"""Qt dialogs for local analysis preferences, account operations and desktop help."""
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QUrl, Signal, Slot, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ConfigTools import Config, ensure_user_uuid, parse_thps_parameters
from data.UploadTransport import upload_request
from tools.Functions import calculFramesAfterHaste, healer_gcd_thresholds
from Constants import CHANGELOG_URL, get_api_url
from window.LicenseText import LICENSE_TEXT


HEALERS = (("xiangzhi", "相知"), ("lingsu", "灵素"), ("lijing", "离经易道"),
           ("butian", "补天诀"), ("yunchang", "云裳心经"))
LINKS = (("复盘指南", "https://www.jx3box.com/bps/31349"),
         ("帮助文档", "https://wwe.lanzouy.com/iKY8Ayggt4j"),
         ("更新记录", CHANGELOG_URL))
RECOUNT_WRITE_WARNING = (
    '<p style="color: #b42318"><b>这是一个写操作，存在被认定为“修改客户端”的可能性，请自行评估风险。'
    '如果官方认定此功能违规，本工具会在第一时间将此功能移除。</b></p>'
)


def load_desktop_config(path):
    """Load offline, creating defaults only after the caller obtained first-use consent."""
    path = Path(path)
    config = Config(path, offline=True)
    if not path.exists():
        config.printSettings()
    return config


def _confirm_recount_write(parent, question, description="", accept="确认开启", decline="取消",
                           *, title="在游戏内查看警长复盘"):
    box = QMessageBox(QMessageBox.Icon.Warning, title, question, parent=parent)
    box.setOption(QMessageBox.Option.DontUseNativeDialog)
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setInformativeText(description + RECOUNT_WRITE_WARNING)
    enable = box.addButton(accept, QMessageBox.ButtonRole.AcceptRole)
    later = box.addButton(decline, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(later)
    box.setEscapeButton(later)
    box.exec()
    return box.clickedButton() is enable


def offer_recount_writeback(config, parent):
    """Offer this feature once when launching the desktop with a new or upgraded INI."""
    general = config.item["general"]
    if general["recountwritebackriskseen"]:
        return
    if general["recountwriteback"]:
        enabled = _confirm_recount_write(parent, "是否继续将解析结果写入茗伊战斗统计？",
                                         "<p>你已在旧版中开启回写，请阅读以下风险说明后选择是否继续使用。</p>",
                                         "继续启用", "关闭回写")
    elif general["recountwritebackintro"]:
        return
    else:
        enabled = _confirm_recount_write(parent, "是否将解析结果写入茗伊战斗统计？",
                "<p>开启后，手动解析和实时模式都会查找同场茗伊存档，新增一份「首领名（解析）」。"
                "在游戏里的输出、治疗和化解统计中，可分别查看 rDPS、rHPS 和 tHPS。</p>"
                "<p>默认仅回写当前激活的副本。你可以在「设置 → 日志与上传」中关闭回写，"
                "或勾选「回写非主流副本」以包含其他副本。</p>", "立即开启", "稍后再说")
    try:
        config.saveSettings({"general": {"recountwritebackintro": 1, "recountwritebackriskseen": 1,
                                         "recountwriteback": int(enabled)}})
    except (OSError, ValueError) as exc:
        config.item["general"]["recountwriteback"] = 0
        QMessageBox.warning(parent, "无法保存回写设置", f"本次启动已关闭回写。请在「设置 → 日志与上传」中重试。\n{exc}")


def _account_request(endpoint, **fields):
    data = urlencode(fields).encode("utf-8")
    with urlopen(upload_request(get_api_url(endpoint), data), timeout=10) as response:
        return json.load(response)


class _Signals(QObject):
    completed = Signal(str, object, str)


class RequestJob(QRunnable):
    def __init__(self, name, work):
        super().__init__()
        self.name = name
        self.work = work
        self.signals = _Signals()

    def run(self):
        try:
            value = self.work()
        except Exception as error:
            self.signals.completed.emit(self.name, None, str(error))
        else:
            self.signals.completed.emit(self.name, value, "")


def _button(text, callback):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    return button


def _row(*widgets):
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    return row


class SettingsDialog(QDialog):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(640, 535)
        self.config = config
        self.fields = {}
        self.saved_changes = {}
        self.jobs = {}
        self._closed = False
        self._account_loaded = False
        self._invalid_uuid = None
        self._saving_account = False
        self._registered_name = None
        self.tabs = QTabWidget()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(self.status)
        layout.addWidget(self.buttons)
        self._general()
        display = self._page("本地显示")
        mask = self._check(display, "general", "mask", "名称打码")
        mask.setToolTip("在本机用代称显示玩家。已保存的复盘也会立即切换，悬停团队表中的玩家名称可查看全名。")
        self._actor()
        self._healers()
        self._user()
        self.tabs.currentChanged.connect(self._tab_changed)
        self.finished.connect(self._finished)
        self._initial = {key: read() for key, read in self.fields.items()}

    def _page(self, title):
        body = QWidget()
        form = QFormLayout(body)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        self.tabs.addTab(scroll, title)
        return form

    def _text(self, section, key, default=""):
        entry = QLineEdit(str(self.config.item[section].get(key, default)))
        entry.setObjectName(section + "." + key)
        self.fields[section, key] = entry.text
        return entry

    def _check(self, form, section, key, text):
        box = QCheckBox(text)
        box.setObjectName(section + "." + key)
        box.setChecked(bool(self.config.item[section].get(key, 0)))
        self.fields[section, key] = lambda: int(box.isChecked())
        form.addRow(box)
        return box

    def _number(self, section, key):
        box = QSpinBox()
        box.setRange(0, 2147483647)
        box.setValue(int(self.config.item[section][key]))
        box.setObjectName(section + "." + key)
        self.fields[section, key] = box.value
        return box

    def _healer_haste(self, group):
        rating = self._number(group, "speed")
        presets = QPushButton()
        presets.setAutoDefault(False)
        presets.setObjectName(group + ".hastePresets")
        presets.setToolTip("选择 50 级、无额外加速效果时，基础 24 帧公共调息各档的最低加速等级。")
        menu = QMenu(presets)
        for minimum, frames in healer_gcd_thresholds():
            action = menu.addAction(f"{minimum} 点 · {frames} 帧")
            action.triggered.connect(lambda checked=False, value=minimum: rating.setValue(value))
        presets.setMenu(menu)
        def show_frames(value):
            presets.setText(f"基础公共调息 {calculFramesAfterHaste(value, 24)} 帧")
        rating.valueChanged.connect(show_frames)
        show_frames(rating.value())
        return _row(rating, presets)

    def _general(self):
        form = self._page("日志与上传")
        self.game_path = self._text("general", "jx3path")
        form.addRow("正式服目录", _row(self.game_path, _button("选择…", lambda: self._browse(self.game_path))))
        writeback = self._check(form, "general", "recountwriteback", "将解析结果写入茗伊战斗统计")
        writeback.setToolTip("手动解析和实时模式都会查找同场茗伊存档，默认仅回写当前激活的副本。")
        noncurrent = self._check(form, "general", "recountwritebacknoncurrent", "回写非主流副本")
        noncurrent.setStyleSheet("QCheckBox { margin-left: 20px; }")
        noncurrent.setToolTip("勾选后，当前激活范围以外的副本也会生成解析副本。")
        noncurrent.setEnabled(writeback.isChecked())
        writeback.toggled.connect(noncurrent.setEnabled)
        for option in (writeback, noncurrent):
            option.toggled.connect(self._confirm_writeback_option)
        self.team_name = self._text("general", "team")
        self.team_name.setPlaceholderText("用于名人堂的团队名称")
        form.addRow("团队名", self.team_name)
        self._check(form, "general", "public", "公开所有心法的个人复盘")

    @Slot(bool)
    def _confirm_writeback_option(self, checked):
        option = self.sender()
        if checked and not _confirm_recount_write(self, f"是否开启「{option.text()}」？"):
            option.setChecked(False)

    def _actor(self):
        form = self._page("团队复盘")
        form.addRow("拉脱末尾无效秒数", self._number("actor", "failthreshold"))
        entry = self._text("actor", "filter")
        entry.setPlaceholderText("s6746,b17933,b6131")
        form.addRow("时间轴过滤列表", entry)

    def _healers(self):
        form = self._page("治疗复盘")
        self.thps_custom = self._check(form, "general", "thpscustom", "另算自定义 tHPS（仅本地展示）")
        self.thps_seconds = self._text("general", "thpsseconds", "50")
        self.thps_share = self._text("general", "thpsshare", "0.2")
        for label, field in (("时间半衰期（秒）", self.thps_seconds), ("个人份额 q", self.thps_share)):
            form.addRow(label, field)
            field.setEnabled(self.thps_custom.isChecked())
            self.thps_custom.toggled.connect(field.setEnabled)
        form.addRow(QLabel("排名使用首领与难度的标准参数。"))
        selector = QComboBox()
        pages = QStackedWidget()
        for group, label in HEALERS:
            selector.addItem(label)
            page = QWidget()
            details = QFormLayout(page)
            self._check(details, group, "active", "启用此心法复盘")
            details.addRow("手动加速等级（50 级）", self._healer_haste(group))
            self._check(details, group, "speedforce", "始终使用手动加速")
            pages.addWidget(page)
        selector.currentIndexChanged.connect(pages.setCurrentIndex)
        form.addRow("治疗心法", selector)
        form.addRow(pages)

    def _user(self):
        form = self._page("用户")
        self.account_tab = self.tabs.count() - 1
        self.uuid_label = QLabel(self.config.userUuid or "尚未创建")
        self.uuid_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("用户标识", self.uuid_label)
        self.username = QLineEdit(self.config.userId)
        self.username.setReadOnly(bool(self.config.userId))
        if not self.config.userId:
            self.username.setPlaceholderText("保存时向服务器绑定用户名")
        form.addRow("用户名", self.username)
        self.make_uuid = QCheckBox("保存时创建联网用户标识")
        self.make_uuid.setVisible(not bool(self.config.userUuid))
        form.addRow(self.make_uuid)
        self.refresh = _button("刷新用户信息", self._refresh_user)
        self.refresh.setEnabled(bool(self.config.userUuid))
        form.addRow(self.refresh)
        self.user_status = QLabel()
        self.user_status.setWordWrap(True)
        self.user_status.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(self.user_status)

    def _browse(self, entry):
        path = QFileDialog.getExistingDirectory(self, "选择目录", entry.text())
        if path:
            entry.setText(path)

    def _tab_changed(self, index):
        if index == self.account_tab and self.config.userUuid and not self._account_loaded:
            self._refresh_user()

    def _refresh_user(self):
        identifier = self.config.userUuid
        if not identifier:
            return
        self.user_status.setText("正在读取用户信息…")
        self._start("account", lambda: _account_request("/getUserInfo", uuid=identifier), self._display_user)

    def _display_user(self, data):
        if not data.get("exist"):
            self._invalid_uuid = self.config.userUuid
            self.make_uuid.setText("保存时换发用户标识，并清除旧的本机绑定")
            self.make_uuid.setVisible(True)
            self.user_status.setText("服务端未找到这个用户标识。可以换发，或保留配置并稍后重试。")
            return
        self._invalid_uuid = None
        self.make_uuid.setChecked(False)
        self.make_uuid.setVisible(False)
        self._account_loaded = True
        self.user_status.setText("用户标识有效。")

    def _start(self, name, work, callback):
        if name in self.jobs:
            return
        job = RequestJob(name, work)
        self.jobs[name] = (job, callback)
        job.signals.completed.connect(self._complete)
        QThreadPool.globalInstance().start(job)

    @Slot(str, object, str)
    def _complete(self, name, data, error):
        job, callback = self.jobs.pop(name)
        if self._closed:
            return
        if name == "save_user":
            self._saving_account = False
            self.buttons.setEnabled(True)
            self.tabs.setEnabled(True)
        try:
            if error:
                raise ValueError(error)
            callback(data)
        except (KeyError, ValueError, TypeError, OSError) as exc:
            (self.user_status if name == "account" else self.status).setText(f"操作未完成：{exc}")

    def _save(self, changes):
        if "recountwriteback" in changes.get("general", {}):
            changes["general"]["recountwritebackintro"] = 1
            if changes["general"]["recountwriteback"]:
                changes["general"]["recountwritebackriskseen"] = 1
        if changes:
            self.config.saveSettings(changes)
        self.saved_changes = changes
        super().accept()

    def accept(self):
        if self._saving_account:
            return
        if self.thps_custom.isChecked():
            try:
                parse_thps_parameters(self.thps_seconds.text(), self.thps_share.text())
            except ValueError as error:
                self.status.setText(str(error))
                return
        changes = {}
        for (group, key), read in self.fields.items():
            value = read()
            if value != self._initial[group, key]:
                changes.setdefault(group, {})[key] = value
        name = self.username.text().strip()
        binding = name and name != self.config.userId
        invalid = self._invalid_uuid if self.make_uuid.isChecked() else None
        needs_uuid = self.make_uuid.isChecked() and (not self.config.userUuid or invalid)
        if (binding and self._registered_name != name) or needs_uuid:
            self._saving_account = True
            self.buttons.setEnabled(False)
            self.tabs.setEnabled(False)
            self.status.setText("正在保存联网用户信息…")
            def work():
                identifier = ensure_user_uuid(self.config, invalid_uuid=invalid)
                if binding:
                    response = _account_request("/setUserId", uuid=identifier, id=name)
                    result = response.get("result")
                    if result != "success":
                        raise ValueError({"dupid": "用户名已被使用。", "hasuuid": "用户标识已绑定。",
                                          "nouuid": "用户标识无效。"}.get(result, "服务器未接受绑定。"))
                return identifier
            def saved(identifier):
                self.uuid_label.setText(identifier)
                if binding:
                    self._registered_name = name
                    changes["user"] = {"id": name}
                self._save(changes)
            self._start("save_user", work, saved)
            return
        if binding and name == self._registered_name:
            changes["user"] = {"id": name}
        try:
            self._save(changes)
        except (OSError, ValueError) as exc:
            self.status.setText(f"保存失败：{exc}")

    def reject(self):
        if not self._saving_account:
            super().reject()

    def closeEvent(self, event):
        if self._saving_account:
            event.ignore()
        else:
            super().closeEvent(event)

    def _finished(self):
        self._closed = True


class LicenseDialog(QDialog):
    def __init__(self, parent=None, *, read_only=False):
        super().__init__(parent)
        self.setWindowTitle("使用协议")
        self.resize(620, 480)
        layout = QVBoxLayout(self)
        terms = QTextBrowser()
        terms.setPlainText(LICENSE_TEXT)
        layout.addWidget(terms)
        if read_only:
            close = _button("关闭", self.accept)
            layout.addWidget(close)
        else:
            agree = QCheckBox("我已阅读并同意使用协议")
            layout.addWidget(agree)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            okay = buttons.button(QDialogButtonBox.StandardButton.Ok)
            okay.setText("同意并继续")
            okay.setEnabled(False)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("退出")
            agree.toggled.connect(okay.setEnabled)
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)


class AnnounceDialog(QDialog):
    def __init__(self, announcement, parent=None):
        super().__init__(parent)
        self.setWindowTitle("公告与帮助")
        self.resize(560, 350)
        layout = QVBoxLayout(self)
        text = QTextBrowser()
        text.setPlainText(announcement)
        layout.addWidget(text)
        layout.addWidget(QLabel("反馈 QQ 群　418483739"))
        links = [_button(title, lambda checked=False, url=url: QDesktopServices.openUrl(QUrl(url)))
                 for title, url in LINKS]
        layout.addWidget(_row(*links))
        layout.addWidget(_button("关闭", self.accept))
