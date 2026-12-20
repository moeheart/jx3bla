"""Qt desktop shell. All widget changes happen on the QApplication thread."""
import json
import threading
import time
import urllib.request
from collections import Counter, defaultdict, deque
from pathlib import Path

from PySide6.QtCore import QEvent, QFileSystemWatcher, QItemSelection, QItemSelectionModel, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout,
    QGridLayout, QHeaderView, QLabel, QMainWindow, QMessageBox, QProgressBar, QPushButton, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from Constants import ANNOUNCEMENT, EDITION, get_api_url, get_logs_url
from data.RecorderProfiles import has_futu_record
from data.ReplayLibrary import ReplayLibrary, discover_recorder_profiles, fingerprint, list_logs, log_labels, same_raid, signature
from data.ReplaySession import AnalysisCancelled, REPLAY_STAGES, ReplaySession, display_result
from data.RecountWriteback import RecountWriteback, encounter_identity, scope_allowed
from tools.ResourcePath import get_resource_path, get_writable_path
from window.QtMingyiSettings import MingyiSettingsRow


STYLE = """
QMainWindow, QDialog, QWidget#workspace { background: #f4f7f7; color: #21343b; }
QLabel { color: #21343b; }
QWidget#rail { background: #193538; }
QLabel#brand { color: white; font-size: 22px; font-weight: 650; }
QLabel#version { color: #b4ceca; font-size: 12px; }
QPushButton { min-height: 26px; padding: 3px 12px; border: 1px solid #bdcecb;
              background: white; color: #243d40; border-radius: 5px; }
QPushButton:hover { border-color: #48948a; background: #edf7f3; }
QPushButton:disabled { color: #657573; background: #ecf0ef; border-color: #d7dfdc; }
QPushButton#primary { background: #14695f; color: white; border-color: #14695f; font-weight: 600; }
QPushButton#primary:hover { background: #12594f; }
QPushButton#liveWatch { border-color: #438475; color: #12594f; font-weight: 600; }
QPushButton#liveWatch:checked { background: #14695f; color: white; border-color: #14695f; }
QLabel#watchIndicator { background: #16845b; border-radius: 5px; }
QLabel#updateIndicator { background: #ff5b62; border-radius: 4px; }
QPushButton#nav { text-align: left; padding: 7px 12px; background: transparent; color: #d4e2df; border: 0; }
QPushButton#nav:hover, QPushButton#nav:checked { background: #30544f; color: white; }
QLabel#heading { font-size: 25px; font-weight: 650; }
QLabel#muted { color: #4c6666; }
QTableWidget, QTableView, QTreeView { background: white; alternate-background-color: #f6f9f8;
   selection-background-color: #d0eae2; selection-color: #153c33; gridline-color: #e3eae6; }
QHeaderView::section { background: #eaf1ee; color: #3d5753; border: 0;
   border-bottom: 1px solid #cbdad4; padding: 5px; }
QToolTip { background: #fffef8; color: #1c3332; }
"""


class _WindowPlacement(QObject):
    """Keep initial top-level windows inside the current monitor's work area."""
    def eventFilter(self, window, event):
        if (event.type() == QEvent.Type.Show and isinstance(window, (QDialog, QMainWindow))
                and not window.isMaximized() and not window.isFullScreen()):
            screen = window.parentWidget().screen() if window.parentWidget() else window.screen()
            if screen:
                available = screen.availableGeometry()
                window.resize(min(window.width(), max(240, available.width() - 20)),
                              min(window.height(), max(200, available.height() - 54)))
        return False


def configure_application(app):
    if app.findChild(_WindowPlacement) is None:
        app.installEventFilter(_WindowPlacement(app))
    app.setStyle('Fusion')
    palette = app.style().standardPalette()
    for role, color in ((QPalette.ColorRole.Window, '#f4f7f7'), (QPalette.ColorRole.Base, '#ffffff'),
                        (QPalette.ColorRole.Text, '#21343b'), (QPalette.ColorRole.WindowText, '#21343b'),
                        (QPalette.ColorRole.ButtonText, '#21343b')):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    font = QFont('Microsoft YaHei UI')
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(STYLE)
    icon = QIcon(get_resource_path('jx3bla.ico'))
    if not icon.isNull():
        app.setWindowIcon(icon)


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.setShowGrid(False)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


def set_row(widget, index, values):
    if index >= widget.rowCount():
        widget.insertRow(index)
    for col, value in enumerate(values):
        widget.setItem(index, col, QTableWidgetItem(str(value)))


def _saved_recorder(profiles, general):
    """Prefer a saved identity; older configurations contain only a folder and a display name."""
    uid, name = general.get('recorderuid', ''), general.get('playername', '')
    folder = Path(general['basepath']) if general.get('basepath') else None
    local = [p for p in profiles if p.folder == folder]
    if uid:
        return next((p for p in [*local, *profiles] if p.uid == uid), None)
    if name:
        for candidates in (local, profiles):
            exact = next((p for p in candidates if p.name == name), None)
            if exact is not None:
                return exact
            alias = next((p for p in candidates if name in p.aliases), None)
            if alias is not None:
                return alias
    return None


class StableLogs:
    """Report every changed file once, after its size and timestamp settle."""
    def __init__(self, folder, suffix, *, wait_for_folder=False):
        self.folder, self.suffix = Path(folder), suffix
        self.wait_for_folder = wait_for_folder
        self.previous = {} if wait_for_folder else self.scan()
        self.delivered = self.previous.copy()

    def scan(self):
        entries = {}
        if self.wait_for_folder and not self.folder.exists():
            return entries
        for path in self.folder.iterdir():
            if path.name.lower().endswith(self.suffix) and path.is_file():
                try:
                    st = path.stat()
                except FileNotFoundError:
                    continue
                entries[path] = (st.st_size, st.st_mtime_ns)
        return entries

    def ready(self):
        current = self.scan()
        ready = [p for p, stamp in current.items() if stamp[0] and
                 self.previous.get(p) == stamp and self.delivered.get(p) != stamp]
        self.delivered = {p: v for p, v in self.delivered.items() if p in current}
        self.delivered.update((p, current[p]) for p in ready)
        self.previous = current
        return sorted(ready, key=lambda p: p.name)


class DesktopSignals(QObject):
    notice = Signal(dict)
    fileProcessed = Signal()
    result = Signal(object, object, object)
    error = Signal(str, str)
    finished = Signal()
    readyFiles = Signal(int, object)
    watchError = Signal(int, str)
    catalog = Signal(int, object, bool)
    service = Signal(object)
    step = Signal(str)


class DesktopWindow(QMainWindow):
    batchFinished = Signal()
    nameMaskChanged = Signal(bool)

    def __init__(self, config, parent=None, *, services=True, session=None, discover=None, cache_path=None,
                 upload_replays=True):
        super().__init__(parent)
        self.config = config
        self.services = services
        self.upload_replays = upload_replays
        self.signals = DesktopSignals()
        self.session = session or ReplaySession()
        self.session.notice = self.signals.notice.emit
        config_file = getattr(config, 'filename', None)
        default_cache = Path(config_file).parent / 'cache' / 'replays.sqlite3' if config_file else None
        self.library = ReplayLibrary(cache_path or default_cache) if (cache_path or default_cache) else None
        self.library_version = signature(config)
        self.recount_writer = RecountWriteback(self.library.path.with_name('recount-writeback.sqlite3')) if self.library else None
        self.session.recount_requested = self._collect_recount
        self.recount_thread = None
        self.folder = None
        self.files = {}
        self.saved = {}
        self.catalog_rows = {}
        self.open_when_ready = set()
        self.current_stamps = {}
        self.last_input = None
        self.catalog_generation = 0
        self.discovering = False
        self.challenge_prompted = False
        self.challenge_timer = QTimer(self)
        self.challenge_timer.setSingleShot(True)
        self.challenge_timer.timeout.connect(self._offer_challenge)
        self.results = []
        self.paths = []
        self.dialogs = {}
        self.failures = []
        self.pending = []
        self.active_paths = set()
        self.progress_total = 0
        self.progress_done = 0
        self.file_progress = 0
        self.progress_stage = ''
        self.busy = False
        self.cancel = threading.Event()
        self.session.cancel_requested = lambda: False
        self.watch_stop = None
        self.watch_generation = 0
        self.closing = False
        self.announcement = ANNOUNCEMENT
        self.update_url = ''
        self.update_version = ''
        self.update_prompted = False
        self.update_prompt_timer = QTimer(self)
        self.update_prompt_timer.setSingleShot(True)
        self.update_prompt_timer.timeout.connect(self._offer_update)
        self.logs_url = None
        self.rates = None
        self.rate_edition = -1
        self._build()
        for signal, slot in ((self.signals.notice, self._notice),
                             (self.signals.fileProcessed, self._file_processed),
                             (self.signals.result, self._result),
                             (self.signals.error, self._error),
                             (self.signals.finished, self._finished),
                             (self.signals.readyFiles, self._watch_files),
                             (self.signals.watchError, self._watch_error),
                             (self.signals.service, self._service),
                             (self.signals.catalog, self._catalog_ready),
                             (self.signals.step, self.status_label.setText)):
            signal.connect(slot, Qt.ConnectionType.QueuedConnection)
        self.folder_watch = QFileSystemWatcher(self)
        self.rescan = QTimer(self)
        self.rescan.setSingleShot(True)
        self.rescan.setInterval(600)
        self.rescan.timeout.connect(self.refresh_folder)
        self.folder_watch.directoryChanged.connect(lambda _: self.rescan.start())
        self.recount_timer = QTimer(self)
        self.recount_timer.setInterval(5000)
        self.recount_timer.timeout.connect(self._retry_recount)
        self.recount_timer.start()
        if discover is None:
            discover = services
        if discover:
            QTimer.singleShot(0, self, self.discover_library)
        if services:
            QTimer.singleShot(0, self, self._startup)

    def _button(self, label, action, role=''):
        button = QPushButton(label)
        button.setObjectName(role)
        button.clicked.connect(action)
        return button

    def _build(self):
        self.setWindowTitle('剑三警长 · 战斗复盘')
        self.resize(1080, 700)
        body = QWidget()
        body.setObjectName('workspace')
        self.setCentralWidget(body)
        columns = QHBoxLayout(body)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        rail = QWidget()
        rail.setObjectName('rail')
        self.rail = rail
        rail.setMinimumWidth(136)
        sidebar = QVBoxLayout(rail)
        sidebar.setContentsMargins(14, 22, 14, 12)
        sidebar.setSpacing(4)
        brand = QLabel('剑三警长')
        brand.setObjectName('brand')
        sidebar.addWidget(brand)
        version = QLabel(EDITION)
        version.setObjectName('version')
        sidebar.addWidget(version)
        sidebar.addSpacing(17)
        self.nav = []
        for index, name in enumerate(('战斗记录', '团队总结')):
            btn = self._button(name, lambda checked=False, i=index: self._page(i), 'nav')
            btn.setCheckable(True)
            sidebar.addWidget(btn)
            self.nav.append(btn)
        sidebar.addStretch()
        sidebar.addWidget(self._button('按 ID 查看复盘', self.open_online_replay, 'nav'))
        self.loot_btn = self._button('掉率推算', self.open_loot_rates, 'nav')
        sidebar.addWidget(self.loot_btn)
        self.settings_btn = self._button('设置', self.settings, 'nav')
        sidebar.addWidget(self.settings_btn)
        self.announce_btn = self._button('公告与更新', self.announce, 'nav')
        self.update_indicator = QLabel(self.announce_btn)
        self.update_indicator.setObjectName('updateIndicator')
        self.update_indicator.setFixedSize(8, 8)
        self.update_indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        badge_layout = QHBoxLayout(self.announce_btn)
        badge_layout.setContentsMargins(0, 0, 8, 0)
        badge_layout.addStretch()
        badge_layout.addWidget(self.update_indicator)
        self.update_indicator.hide()
        sidebar.addWidget(self.announce_btn)
        sidebar.addWidget(self._button('在线排行榜 ↗', self.open_logs, 'nav'))
        columns.addWidget(rail)
        content = QVBoxLayout()
        self.content_layout = content
        columns.addLayout(content, 1)
        self.title = QLabel()
        self.title.setObjectName('heading')
        content.addWidget(self.title)
        self.pages = QStackedWidget()
        content.addWidget(self.pages, 1)
        history = QWidget()
        hist = QVBoxLayout(history)
        self.history_layout = hist
        hist.setContentsMargins(0, 0, 0, 0)
        source = QHBoxLayout()
        source.addWidget(QLabel('记录角色'))
        self.recorder = QComboBox()
        self.recorder.setEditable(True)
        self.recorder.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.recorder.setMinimumContentsLength(8)
        self.recorder.lineEdit().setPlaceholderText('查找角色名')
        self.recorder.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.recorder.activated.connect(self.select_recorder)
        source.addWidget(self.recorder, 1)
        self.folder_btn = self._button('选择目录…', self.choose_folder)
        source.addWidget(self.folder_btn)
        self.open_folder_btn = self._button('打开目录', self.open_folder)
        self.open_folder_btn.setEnabled(False)
        source.addWidget(self.open_folder_btn)
        hist.addLayout(source)
        self.folder_label = QLabel()
        self.folder_label.setObjectName('muted')
        self.folder_label.setTextFormat(Qt.TextFormat.PlainText)
        self.folder_label.setWordWrap(True)
        self.folder_label.setMinimumWidth(1)
        hist.addWidget(self.folder_label)
        self.mingyi = MingyiSettingsRow(self.config, self)
        hist.addWidget(self.mingyi)
        self.toolbar = QGridLayout()
        self.detail_btn = self._button('解析选中战斗', self.open_selected, 'primary')
        self.detail_btn.setEnabled(False)
        self.refresh_btn = self._button('刷新目录', self.discover_library)
        self.watch_controls = QWidget()
        watch_layout = QHBoxLayout(self.watch_controls)
        watch_layout.setContentsMargins(0, 0, 0, 0)
        watch_layout.setSpacing(5)
        self.watch_btn = self._button('开启实时模式', self.toggle_watch, 'liveWatch')
        self.watch_btn.setCheckable(True)
        self.watch_btn.setToolTip('自动解析当前目录中的新战斗记录')
        watch_layout.addWidget(self.watch_btn, 1)
        self.watch_indicator = QLabel()
        self.watch_indicator.setObjectName('watchIndicator')
        self.watch_indicator.setFixedSize(10, 10)
        self.watch_indicator.setAccessibleName('实时模式已开启')
        self.watch_indicator.setToolTip('正在监听新战斗记录')
        indicator_policy = self.watch_indicator.sizePolicy()
        indicator_policy.setRetainSizeWhenHidden(True)
        self.watch_indicator.setSizePolicy(indicator_policy)
        watch_layout.addWidget(self.watch_indicator)
        self.watch_indicator.hide()
        self.cancel_btn = self._button('停止分析', self.cancel_batch)
        self.cancel_btn.setEnabled(False)
        self.compact = None
        self._arrange_toolbar()
        hist.addLayout(self.toolbar)
        self.record_stack = QStackedWidget()
        self.empty = QLabel('此目录暂无战斗记录。可切换记录角色或选择日志目录。')
        self.empty.setObjectName('muted')
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.record_stack.addWidget(self.empty)
        self.history = table(('开战时间（本机）', '首领', '地图', '解析状态', '结果', '时长', '人数'))
        self.history.horizontalHeader().setStretchLastSection(False)
        self.history.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.history.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.history.cellDoubleClicked.connect(lambda row, col: self.open_path(self.row_path(row)))
        self.history.itemSelectionChanged.connect(self._selection_changed)
        self.record_stack.addWidget(self.history)
        hist.addWidget(self.record_stack, 1)
        actions = QHBoxLayout()
        self.multi_select = QCheckBox('多选战斗')
        self.multi_select.setToolTip('勾选后，单击战斗可选中或取消。平时也可以用 Ctrl 或 Shift 多选。')
        self.multi_select.toggled.connect(self._toggle_multi_select)
        actions.addWidget(self.multi_select)
        self.reanalyse_btn = self._button('重新解析', self.reanalyse_selected)
        self.reanalyse_btn.setEnabled(False)
        actions.addWidget(self.reanalyse_btn)
        actions.addStretch()
        self.upload_btn = self._button('上传待传记录', self.upload)
        actions.addWidget(self.upload_btn)
        hist.addLayout(actions)
        self.pages.addWidget(history)
        summary = QWidget()
        layout = QVBoxLayout(summary)
        layout.setContentsMargins(0, 0, 0, 0)
        self.summary = table(('角色', '参与场次', '正分', '负分', '战斗记录'))
        self.summary.cellDoubleClicked.connect(self.summary_detail)
        layout.addWidget(self.summary)
        self.pages.addWidget(summary)
        self.status_label = QLabel('就绪')
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        content.addWidget(self.status_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName('战斗解析进度')
        self.progress_bar.setToolTip('按所选日志的解析阶段显示总进度。读取阶段按已读取的内容更新。')
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat('等待解析')
        content.addWidget(self.progress_bar)
        bottom = QHBoxLayout()
        self.online_label = QLabel()
        self.online_label.setObjectName('muted')
        bottom.addWidget(self.online_label)
        bottom.addStretch()
        self.error_btn = self._button('查看错误', self.show_errors)
        self.error_btn.hide()
        bottom.addWidget(self.error_btn)
        content.addLayout(bottom)
        self._page(0)
        self._upload_state()
        shortcut = QAction('导入日志', self)
        shortcut.setShortcut('Ctrl+O')
        shortcut.triggered.connect(self.choose_files)
        self.addAction(shortcut)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'cancel_btn'):
            self._arrange_toolbar()

    def _arrange_toolbar(self):
        compact = self.width() < 805
        if self.compact == compact:
            return
        self.compact = compact
        if compact:
            self.content_layout.setContentsMargins(12, 8, 12, 8)
        else:
            self.content_layout.setContentsMargins(22, 18, 22, 14)
        self.content_layout.setSpacing(4 if compact else 10)
        self.history_layout.setSpacing(3 if compact else 6)
        buttons = (self.detail_btn, self.refresh_btn, self.watch_controls, self.cancel_btn)
        for button in buttons:
            self.toolbar.removeWidget(button)
        columns = 2 if compact else 4
        for i, button in enumerate(buttons):
            self.toolbar.addWidget(button, i // columns, i % columns)
        self.toolbar.setColumnStretch(4, 0 if compact else 1)

    def _page(self, index):
        self.pages.setCurrentIndex(index)
        self.title.setText(('战斗记录', '团队总结')[index])
        for i, btn in enumerate(self.nav):
            btn.setChecked(i == index)
        if index == 1:
            self.refresh_summary()

    def choose_files(self):
        folder = str(self.folder or '')
        files, _ = QFileDialog.getOpenFileNames(self, '导入战斗记录', folder,
                    'JCL 战斗记录 (*.jcl)')
        if files:
            self.enqueue_files(files)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, '选择战斗日志目录', str(self.folder or ''))
        if folder:
            self.config.saveSettings({'general': {'basepath':folder, 'playername':'', 'recorderuid':''}})
            self.mingyi.set_role(None)
            self.discover_library()

    def open_folder(self):
        folder = self.folder
        if self.discovering or folder is None or not self.open_folder_btn.isEnabled():
            return
        if not folder.is_dir():
            self.open_folder_btn.setEnabled(False)
            self._error('打开目录', '日志目录不存在，请刷新目录或重新选择。')
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self._error('打开目录', f'无法在资源管理器中打开 {folder}')

    def select_recorder(self, index):
        choice = self.recorder.itemData(index)
        if choice is None:
            return
        self.config.saveSettings({'general': {'playername':choice.name, 'basepath':str(choice.folder),
                                               'recorderuid':choice.uid}})
        self.challenge_prompted = False
        self.mingyi.set_role(choice)
        self.discover_library()

    def discover_library(self):
        self._scan_library(True)

    def refresh_folder(self):
        self._scan_library(False)

    def _scan_library(self, discover):
        # A pending watcher rescan must not restore the previous role's folder.
        discover = discover or self.discovering
        if discover:
            self.discovering = True
            self.open_folder_btn.setEnabled(False)
            self.challenge_timer.stop()
        self.catalog_generation += 1
        generation = self.catalog_generation
        general = self.config.item['general'].copy()
        current, version, library = self.folder, self.library_version, self.library
        current_role = self.recorder.currentData()
        signal = self.signals.catalog
        def scan():
            try:
                roles = None
                folder = current
                if discover or folder is None:
                    roles = discover_recorder_profiles(general.get('jx3path',''), include_missing=True)
                    explicit = general.get('basepath', '')
                    selected = _saved_recorder(roles, general)
                    if explicit and Path(explicit).is_dir() and not (general.get('recorderuid') and selected):
                        folder = Path(explicit)
                    elif selected is not None:
                        folder = selected.folder
                    else:
                        folder = roles[0].folder if roles else Path.cwd()
                folder = folder.resolve()
                try:
                    files = list_logs(folder)
                except FileNotFoundError:
                    # Before the first recording, a known role may not have a log directory yet.
                    profiles = roles if roles is not None else [current_role]
                    if not any(role and role.uid and role.folder == folder for role in profiles):
                        raise
                    files = {}
                warning = None
                try:
                    saved = library.summaries(folder, files, version) if library else {}
                except Exception as exc:
                    warning = str(exc)
                    saved = {}
                challenge = False
                if (roles and not general.get('challenge868dismissed')
                        and not general.get('team', '').strip()):
                    role = selected or (roles[0] if not explicit else None)
                    if role and role.folder == folder:
                        challenge = has_futu_record(files, role.uid)
                signal.emit(generation, (roles, folder, files, saved, warning), challenge)
            except Exception as exc:
                signal.emit(generation, (None, None, {}, {}, str(exc)), False)
        threading.Thread(target=scan, daemon=True, name='replay-directory').start()

    def _catalog_ready(self, generation, data, challenge=False):
        if generation != self.catalog_generation or self.closing:
            return
        self.discovering = False
        roles, folder, files, saved, error = data
        if error:
            self._error('读取战斗目录' if folder is None else '读取已存复盘', error)
            if folder is None:
                self.mingyi.set_role(None)
                self.open_folder_btn.setEnabled(False)
                return
        previous = self.row_path(self.history.currentRow())
        selected_paths = self.selected_paths()
        initial_selection = folder != self.folder or not self.catalog_rows
        if folder != self.folder:
            self._stop_watch()
        watch_folder = next((p for p in (folder, folder.parent, folder.parent.parent) if p.is_dir()), None)
        if watch_folder and watch_folder not in map(Path, self.folder_watch.directories()):
            if self.folder_watch.directories():
                self.folder_watch.removePaths(self.folder_watch.directories())
            self.folder_watch.addPath(str(watch_folder))
        self.folder = folder
        if roles is not None:
            general = self.config.item['general']
            local = [p for p in roles if p.folder == folder]
            selected = _saved_recorder(local, general)
            visible = selected or (local[0] if local else None)
            self.recorder.clear()
            names = Counter(p.name for p in roles)
            servers = Counter((p.name, p.server) for p in roles)
            for i, profile in enumerate(roles):
                label = profile.name
                if names[label] > 1:
                    detail = profile.server if profile.server and servers[label, profile.server] == 1 else (
                        profile.uid or profile.folder.parent.parent.name)
                    label += f'（{detail}）'
                self.recorder.addItem(label, profile)
                recent = (time.strftime('%Y-%m-%d %H:%M', time.localtime(profile.last_battle))
                          if profile.last_battle is not None else '暂无记录')
                self.recorder.setItemData(i, '最近战斗 · ' + recent, Qt.ItemDataRole.ToolTipRole)
            if visible is None:
                self.recorder.addItem('当前目录')
            self.recorder.setCurrentIndex(roles.index(visible) if visible is not None else self.recorder.count() - 1)
            self.mingyi.set_role(visible)
            if selected is not None and (selected.name != general.get('playername') or
                    selected.uid != general.get('recorderuid', '') or str(selected.folder) != general.get('basepath')):
                try:
                    self.config.saveSettings({'general': {'playername': selected.name, 'recorderuid': selected.uid,
                                                          'basepath': str(selected.folder)}})
                except (OSError, ValueError) as exc:
                    self._error('保存记录角色', str(exc))
            if challenge:
                self.challenge_timer.start(0)
        self.files, self.saved = files, saved
        explicit = self.config.item['general'].get('basepath')
        source = self.recorder.currentData() or (explicit and Path(explicit).is_dir())
        available = bool(source) and folder.is_dir()
        self.open_folder_btn.setEnabled(available)
        self.open_folder_btn.setToolTip(f'在资源管理器中打开 {folder}' if available
                                        else '请选择已有战斗日志目录的角色或手动选择目录')
        # Windows paths otherwise become one unbreakable word and force the main window wider.
        display_path = str(folder).replace('\\', '\\\u200b').replace('/', '/\u200b')
        self.folder_label.setText(f'{display_path}   ·   {len(files)} 份日志')
        self.folder_label.setToolTip(str(folder))
        self.history.setUpdatesEnabled(False)
        try:
            self.history.setRowCount(0)
            self.catalog_rows.clear()
            for path in files:
                self._record_row(path, saved.get(path))
            selection = QItemSelection()
            model = self.history.model()
            remaining = [path for path in selected_paths if path in self.catalog_rows]
            if not remaining and files and initial_selection and not self.multi_select.isChecked():
                remaining = [next(iter(files))]
            for path in remaining:
                index = model.index(self.catalog_rows[path], 0)
                selection.select(index, index)
            flags = QItemSelectionModel.SelectionFlag
            self.history.selectionModel().select(selection, flags.ClearAndSelect | flags.Rows)
            focus = previous if previous in self.catalog_rows else next(iter(remaining), None)
            if focus is not None:
                self.history.selectionModel().setCurrentIndex(model.index(self.catalog_rows[focus], 0), flags.NoUpdate)
        finally:
            self.history.setUpdatesEnabled(True)
        self.record_stack.setCurrentWidget(self.history if files else self.empty)
        self._selection_changed()
        if self.pages.currentIndex() == 1:
            self.refresh_summary()

    def _record_row(self, path, result):
        row = self.catalog_rows.setdefault(path, len(self.catalog_rows))
        if result is None:
            labels = log_labels(path, self.files[path])
            values = (*labels, '未解析', '—', '—', '—')
        else:
            seconds = int(round(result.battleTime)) // 1000
            inferred = getattr(result, 'winInferred', False) or getattr(result, 'detail', {}).get('winInferred')
            verdict = ('推定通关' if inferred else '通关') if result.win else '未通关'
            values = (time.strftime('%Y-%m-%d %H:%M',time.localtime(result.timestamp)), result.bossAnalyseName,
                      result.mapDetail, '已解析', verdict,
                      f'{seconds//60}:{seconds%60:02}', len(result.statDict))
        set_row(self.history, row, values)
        first = self.history.item(row, 0)
        first.setData(Qt.ItemDataRole.UserRole, str(path))
        first.setToolTip(path.name)

    def row_path(self, index):
        item = self.history.item(index, 0) if index >= 0 else None
        name = item.data(Qt.ItemDataRole.UserRole) if item else None
        return Path(name) if name else None

    def selected_paths(self):
        return [p for index in self.history.selectionModel().selectedRows()
                if (p := self.row_path(index.row())) is not None]

    def _toggle_multi_select(self, enabled):
        if enabled:
            self.history.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
            if len(self.selected_paths()) == 1:
                self.history.clearSelection()
        else:
            self.history.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            rows = sorted(index.row() for index in self.history.selectionModel().selectedRows())
            if rows:
                current = self.history.currentRow()
                self.history.selectRow(current if current in rows else rows[0])

    def _selection_changed(self):
        selected = self.selected_paths()
        ready = len(selected) == 1 and selected[0] in self.saved
        self.detail_btn.setEnabled(bool(selected))
        self.detail_btn.setText(f'解析所选 {len(selected)} 场' if len(selected) > 1 else
                                '打开复盘' if ready else '解析选中战斗')
        if hasattr(self, 'reanalyse_btn'):
            self.reanalyse_btn.setEnabled(not self.busy and any(p in self.saved for p in selected))

    def reanalyse_selected(self):
        paths = sorted(self.selected_paths())
        if paths and not self.busy:
            self._start_analysis(paths, force=True)

    def open_path(self, path):
        if path is None:
            return
        if self.folder:
            try:
                self.files[path] = fingerprint(path)
            except OSError as error:
                self._error('打开日志', str(error))
                self.refresh_folder()
                return
        if path in self.paths and self.current_stamps.get(path) == (self.files.get(path), self.library_version):
            if self._recount_enabled():
                self._queue_cached_recount(path, self.files.get(path), self.results[self.paths.index(path)])
                self._retry_recount()
            return self.open_result(self.paths.index(path))
        self.open_when_ready.add(path)
        self.enqueue_files([path])

    def enqueue_files(self, files, *, changed=False):
        paths = sorted(dict.fromkeys(Path(p).resolve() for p in files), key=lambda p: (p.name, str(p)))
        if not paths:
            return
        if self.busy:
            if not self.cancel.is_set():
                added = [p for p in paths if p not in self.pending and (changed or p not in self.active_paths)]
                self.pending.extend(added)
                if added and self.progress_total:
                    self.progress_total += len(added)
                    self._update_progress()
            return
        self._start_analysis(paths)

    def _start_analysis(self, paths, force=False):
        if self.busy or self.closing or not paths:
            return
        continuing = bool(self.progress_total)
        if not continuing:
            self.progress_total = len(paths)
            self.progress_done = self.file_progress = 0
            self.progress_stage = ''
            self._update_progress()
        self.active_paths = set(paths)
        self._start(lambda: self._analyse(paths, force=force), continuing=continuing)

    def _update_progress(self):
        units = len(REPLAY_STAGES) * 100
        self.progress_bar.setRange(0, self.progress_total * units)
        self.progress_bar.setValue(self.progress_done * units + self.file_progress)
        if self.progress_stage:
            label = f'第 {self.progress_done + 1} / {self.progress_total} 场 · {self.progress_stage}'
        else:
            label = f'已处理 {self.progress_done} / {self.progress_total} 场'
        self.progress_bar.setFormat(label)

    def _file_processed(self):
        self.progress_done += 1
        self.file_progress = 0
        self.progress_stage = ''
        self._update_progress()

    def _start(self, work, *, continuing=False):
        if self.busy or self.closing:
            return
        self.cancel.clear()
        self.busy = True
        if not continuing:
            self.failures_at_start = len(self.failures)
        rates, rate_edition = self.rates, self.rate_edition
        self.recorder.setEnabled(False)
        self.folder_btn.setEnabled(False)
        self.refresh_btn.setEnabled(False)
        self.settings_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.upload_btn.setEnabled(False)
        self.status_label.setText('准备中…')
        def run_work():
            try:
                if self.services and rates is None:
                    from tools.Preload import read_rate_cache
                    self.session.rate_edition, self.session.stat_percent = read_rate_cache()
                else:
                    self.session.rate_edition = rate_edition
                    self.session.stat_percent = rates or {}
                work()
            except Exception as exc:
                self.signals.error.emit('任务', str(exc))
            finally:
                self.signals.finished.emit()
        threading.Thread(target=run_work, name='replay-analysis', daemon=True).start()

    def _recount_enabled(self):
        return self.recount_writer is not None and bool(self.config.item['general'].get('recountwriteback', 0))

    def _collect_recount(self, info):
        if not self._recount_enabled():
            return False
        identity = encounter_identity(info)
        if not identity or not scope_allowed(getattr(info, 'map', None), self.config, identity[1]):
            return False
        try:
            return not self.recount_writer.done(identity[0])
        except Exception as exc:
            self.signals.error.emit('读取茗伊回写记录', str(exc))
            return False

    def _queue_cached_recount(self, path, stamp, snapshot):
        if self._recount_enabled() and stamp:
            try:
                self.recount_writer.remember_cached(path, stamp, snapshot, self.config)
            except Exception as exc:
                self.signals.error.emit('茗伊回写 · ' + path.name, str(exc))

    def _retry_recount(self):
        if (self.busy or self.closing or not self._recount_enabled() or not self.recount_writer.pending_hint
                or (self.recount_thread and self.recount_thread.is_alive())):
            return
        def permitted():
            return not self.closing and self._recount_enabled()
        def recover():
            try:
                self.recount_writer.retry(self.config, self.library, self.library_version, permitted,
                    lambda name, error: self.signals.error.emit('茗伊回写 · ' + name, error))
            except Exception as exc:
                if permitted():
                    self.signals.error.emit('恢复茗伊回写', str(exc))
        self.recount_thread = threading.Thread(target=recover, name='recount-writeback', daemon=True)
        self.recount_thread.start()

    def _analyse(self, paths, force=False):
        # On failure the queue retains every pending record. Reposting it after
        # each subsequent file in the same batch would cause quadratic traffic.
        upload_failed = False
        for path in paths:
            if self.cancel.is_set():
                break
            self.signals.notice.emit({'t1': f'正在分析 · {path.name}', 'replayStage': REPLAY_STAGES[0]})
            interrupted = False
            try:
                try:
                    stamp = fingerprint(path)
                except FileNotFoundError:
                    if self.folder is not None:
                        raise
                    stamp = None
                version = self.library_version
                cached = None
                if self.library and stamp is not None:
                    try:
                        cached = self.library.load(path, stamp, version)
                    except Exception as exc:
                        self.signals.error.emit('读取已存复盘', str(exc))
                if self.last_input and (path.parent != self.last_input.parent or path <= self.last_input
                        or (same_raid(path, path) and not same_raid(self.last_input, path))):
                    self.session.playerEquipment = {}
                    self.session.playerEquipmentAnalysed = {}
                    self.session.playerEquipmentOwners = {}
                    self.session.lastBld = None
                    self.last_input = None
                if cached and not force and self.session.lastBld is None:
                    snapshot, equipment = cached
                    self.session.playerEquipment, self.session.playerEquipmentAnalysed, self.session.playerEquipmentOwners = equipment
                    self.last_input = path
                    self._queue_cached_recount(path, stamp, snapshot)
                    self.signals.result.emit(path, snapshot, (stamp, version))
                    continue
                if self.library and stamp is not None:
                    try:
                        earlier = self.library.previous_equipment(path, version, self.last_input)
                        if earlier:
                            self.session.playerEquipment, self.session.playerEquipmentAnalysed, self.session.playerEquipmentOwners = earlier
                    except Exception as exc:
                        self.signals.error.emit('读取此前装备记录', str(exc))
                self.session.cancel_requested = self.cancel.is_set
                try:
                    actor = self.session.analyse(path, self.config)
                finally:
                    self.session.cancel_requested = lambda: False
                self.last_input = path
                if actor is None:
                    self.signals.step.emit('已保留分段，等待后续战斗记录。')
                    continue
                self.signals.notice.emit({'replayStage': REPLAY_STAGES[-1]})
                snapshot = display_result(actor)
                if stamp is not None and fingerprint(path) != stamp:
                    raise ValueError("日志在解析期间被修改，请稍后重试。")
                if stamp and self._recount_enabled() and getattr(actor, 'collectRecountCredits', False):
                    try:
                        self.recount_writer.complete(path, stamp, actor, self.config)
                    except Exception as exc:
                        self.signals.error.emit('茗伊回写 · ' + path.name, str(exc))
                del actor
                if self._can_upload and not upload_failed:
                    try:
                        self._upload()
                    except Exception as exc:
                        upload_failed = True
                        self.signals.error.emit('上传', str(exc))
                if self.library and stamp is not None:
                    try:
                        previous = self.library.annotations(path, stamp)
                        if previous:
                            self._merge_notes(previous, snapshot)
                        self.library.save(path, stamp, version, snapshot, self.session)
                    except Exception as exc:
                        self.signals.error.emit('保存已解析记录', str(exc))
                self.signals.result.emit(path, snapshot, (stamp, version))
            except AnalysisCancelled:
                interrupted = True
                break
            except Exception as exc:
                self.signals.error.emit(path.name, str(exc))
            finally:
                if not interrupted:
                    self.signals.fileProcessed.emit()

    def _upload(self):
        if not self.session.uploadData:
            return
        from ConfigTools import ensure_user_uuid
        uuid = ensure_user_uuid(self.config)
        for item in self.session.uploadData:
            if not item['data'].get('userid'):
                item['data']['userid'] = uuid
            if item['type'] == 'replay' and not self.config.item['general']['public']:
                item['data']['public'] = 0
        self.session.executeUploadData()
        if self.session.uploadData:
            raise RuntimeError("待上传记录已保留，可在网络恢复后重试。")

    @property
    def _can_upload(self):
        return self.services and self.upload_replays

    def upload(self):
        if self._can_upload:
            def submit():
                self._upload()
                for path, result in zip(self.paths, self.results):
                    stamp, version = self.current_stamps[path]
                    if self.library and stamp:
                        self.library.save_notes(path, stamp, version, result)
            self._start(submit)

    def _upload_state(self):
        count = len(self.session.uploadData)
        mode = '分析后自动上传' if self._can_upload else ('本地实测' if self.services else '离线分析')
        self.online_label.setText(f'{mode}   ·   {count} 份待传记录')
        self.upload_btn.setEnabled(self._can_upload and not self.busy and count > 0)

    def _notice(self, update):
        stage = update.get('replayStage')
        if self.progress_total and stage in REPLAY_STAGES:
            self.file_progress = REPLAY_STAGES.index(stage) * 100
            self.progress_stage = stage
            self._update_progress()
        if self.progress_total and 'readPercent' in update:
            self.file_progress = min(100, max(0, update['readPercent']))
            self.progress_stage = f'读取日志 {self.file_progress}%'
            self._update_progress()
            return
        parts = [str(update[k]) for k in ('t1', 't2') if update.get(k)]
        if parts:
            self.status_label.setText('  '.join(parts))

    @staticmethod
    def _merge_notes(previous, result):
        if (previous.timestamp, previous.server, previous.bossAnalyseName) != (
                result.timestamp, result.server, result.bossAnalyseName):
            return
        for name, short_id in getattr(previous, 'links', {}).items():
            report = getattr(result, 'occResult', {}).get(name)
            if report and not report['result']['overall'].get('shortID'):
                report['result']['overall']['shortID'] = short_id
        scores = defaultdict(deque)
        for pot in previous.potList:
            if str(pot[4]).startswith('[手动] '):
                if pot not in result.potList:
                    result.potList.append(list(pot))
            elif len(pot) >= 7:
                scores[json.dumps(pot[:6], ensure_ascii=False, sort_keys=True)].append(pot[6])
        for pot in result.potList:
            key = json.dumps(pot[:6], ensure_ascii=False, sort_keys=True)
            if scores[key]:
                pot[6] = scores[key].popleft()

    def _result(self, path, result, token=None):
        path = Path(path).resolve()
        stamp, version = token or (None,self.library_version)
        if path in self.paths:
            index = self.paths.index(path)
            if index in self.dialogs:
                self.dialogs[index].close()
            previous = self.results[index]
            self._merge_notes(previous, result)
            self.results[index] = result
        else:
            index = len(self.results)
            self.paths.append(path)
            self.results.append(result)
        self.current_stamps[path] = (stamp,version)
        self.files[path] = stamp
        self.saved[path] = result
        self._record_row(path, result)
        self.record_stack.setCurrentWidget(self.history)
        if self.history.currentRow() < 0 and not self.multi_select.isChecked():
            self.history.selectRow(self.catalog_rows[path])
        self._selection_changed()
        if path in self.open_when_ready:
            self.open_when_ready.discard(path)
            self.open_result(index)
        if self.pages.currentIndex() == 1:
            self.refresh_summary()

    def _error(self, source, message):
        self.failures.append((source, message))
        self.error_btn.setText(f'查看错误（{len(self.failures)}）')
        self.error_btn.show()
        self.status_label.setText(f'{source} · {message}')

    def show_errors(self):
        box = QMessageBox(self)
        box.setWindowTitle('任务错误')
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText('\n\n'.join(f'{source}\n{message}' for source, message in self.failures[-15:]))
        box.exec()

    def _finished(self):
        self.busy = False
        self.recorder.setEnabled(True)
        self.folder_btn.setEnabled(True)
        self.refresh_btn.setEnabled(True)
        self.settings_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self._upload_state()
        for dialog in self.dialogs.values():
            from window.QtResults import BattleView
            view = dialog.findChild(BattleView)
            if view is not None:
                view.refresh_links()
        if self.closing:
            self.close()
            return
        if self.pending and not self.cancel.is_set():
            paths, self.pending = self.pending, []
            self._start_analysis(sorted(paths, key=lambda p: (p.name, str(p))))
            return
        if self.progress_total and self.cancel.is_set():
            self.progress_bar.setFormat(f'已停止 · 已处理 {self.progress_done} / {self.progress_total} 场')
        self.progress_total = 0
        self.active_paths.clear()
        errors = len(self.failures) - self.failures_at_start
        state = '已停止后续分析' if self.cancel.is_set() else '就绪'
        if errors:
            state += f'，本批有 {errors} 项错误'
        self.status_label.setText(f'本次会话共 {len(self.results)} 场战斗 · {state}')
        self._selection_changed()
        self.open_when_ready.clear()
        self.batchFinished.emit()
        self._retry_recount()

    def cancel_batch(self):
        self.cancel.set()
        self.pending.clear()
        self.status_label.setText('正在停止分析，等待当前步骤结束…')

    def toggle_watch(self):
        if self.watch_stop is not None:
            self._stop_watch()
            self.status_label.setText('已停止监听。')
            return
        if not self.folder:
            self.watch_btn.setChecked(False)
            self.status_label.setText('请先选择有日志的角色或目录。')
            return
        folder = self.folder
        waiting = not folder.is_dir() and self.recorder.currentData() is not None
        stop = self.watch_stop = threading.Event()
        self.watch_generation += 1
        generation = self.watch_generation
        self.watch_btn.setChecked(True)
        self.watch_btn.setText('实时模式 · 停止监听')
        self.watch_indicator.show()
        self.status_label.setText('正在监听新战斗记录…')
        def listen():
            try:
                watcher = StableLogs(folder, '.jcl', wait_for_folder=waiting)
                while not stop.wait(1.5):
                    files = watcher.ready()
                    if files:
                        self.signals.readyFiles.emit(generation, files)
            except Exception as exc:
                if not stop.is_set():
                    self.signals.watchError.emit(generation, str(exc))
        threading.Thread(target=listen, name='log-monitor', daemon=True).start()

    def _watch_files(self, generation, paths):
        if generation == self.watch_generation and self.watch_stop and not self.closing:
            self.enqueue_files(paths, changed=True)

    def _watch_error(self, generation, message):
        if generation == self.watch_generation:
            self._stop_watch()
            self._error('实时监听', message)

    def _stop_watch(self):
        if self.watch_stop is not None:
            self.watch_stop.set()
        self.watch_stop = None
        self.watch_generation += 1
        self.watch_btn.setChecked(False)
        self.watch_btn.setText('开启实时模式')
        self.watch_indicator.hide()

    def open_selected(self):
        paths = self.selected_paths()
        if len(paths) == 1:
            self.open_path(paths[0])
        elif paths:
            self.enqueue_files(paths)

    def open_result(self, index):
        if not 0 <= index < len(self.results):
            return
        if index in self.dialogs:
            self.dialogs[index].raise_()
            self.dialogs[index].activateWindow()
            return self.dialogs[index]
        from window.QtResults import BattleView
        result = self.results[index]
        self._refresh_ranks(result)
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.setWindowTitle(f'{result.bossAnalyseName} · {result.mapDetail}')
        dialog.resize(1080, 760)
        layout = QVBoxLayout(dialog)
        view = BattleView(result, dialog, mask=bool(self.config.item['general'].get('mask')))
        self.nameMaskChanged.connect(view.set_name_mask)
        view.notesChanged.connect(lambda: self._persist_notes(index))
        layout.addWidget(view)
        dialog.finished.connect(lambda _: self._close_result(index, dialog))
        self.dialogs[index] = dialog
        dialog.show()
        return dialog

    def _close_result(self, index, dialog):
        if self.dialogs.get(index) is dialog:
            self.dialogs.pop(index)
        self.refresh_summary()

    def _persist_notes(self, index):
        path = self.paths[index]
        stamp, version = self.current_stamps.get(path, (None,None))
        if stamp and self.library:
            try:
                self.library.save_notes(path, stamp, version, self.results[index])
            except Exception as exc:
                self._error('保存批注', str(exc))
        self.refresh_summary()

    def refresh_summary(self):
        masked = bool(self.config.item['general'].get('mask'))
        people = {}
        for path, result in self.saved.items():
            for row in result.statDict:
                name = row['name'].strip('"')
                key = (result.server, name)
                person = people.setdefault(key, [[], 0, 0, [], row.get('occ','0')])
                person[0].append(path)
            for pot in result.potList:
                if len(pot) < 7:
                    continue
                key = (result.server, str(pot[0]).strip('"'))
                if key in people:
                    score = int(pot[6])
                    people[key][1] += max(0, score)
                    people[key][2] += min(0, score)
                    people[key][3].append(str(pot[4]))
        self.members = []
        self.summary.setRowCount(0)
        for i, ((_, name), (paths, plus, minus, notes, occ)) in enumerate(people.items()):
            label = f'队员{i + 1:02}' if masked and name else name
            self.members.append(paths)
            set_row(self.summary, i, (label, len(paths), plus, minus,
                    '、'.join(self.saved[p].bossAnalyseName for p in paths)))
            from window.QtOccupation import style_player_item
            style_player_item(self.summary.item(i, 0), occ)
            if masked or notes:
                self.summary.item(i, 0).setToolTip(name if masked else '\n'.join(notes))

    def summary_detail(self, row, col):
        if row < 0 or row >= len(self.members):
            return
        menu = QDialog(self)
        menu.setWindowTitle('参与的战斗')
        layout = QVBoxLayout(menu)
        choices = table(('首领', '开战时间', '地图'))
        indices = self.members[row]
        for i, idx in enumerate(indices):
            battle = self.saved[idx]
            set_row(choices, i, (battle.bossAnalyseName,
                    time.strftime('%m-%d %H:%M', time.localtime(battle.timestamp)), battle.mapDetail))
        choices.selectRow(0)
        choices.cellDoubleClicked.connect(lambda *_: menu.accept())
        layout.addWidget(choices)
        layout.addWidget(self._button('打开战斗', menu.accept))
        menu.resize(520, 340)
        if menu.exec() == QDialog.DialogCode.Accepted and choices.currentRow() >= 0:
            self.open_path(indices[choices.currentRow()])

    def _offer_challenge(self):
        general = self.config.item['general']
        if (self.closing or self.challenge_prompted or general.get('challenge868dismissed')
                or general.get('team', '').strip() or self.recorder.currentData() is None):
            return
        if self.busy or QApplication.activeModalWidget() is not None:
            self.challenge_timer.start(250)
            return
        self.challenge_prompted = True
        box = QMessageBox(self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setOption(QMessageBox.Option.DontUseNativeDialog)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle('挑战提示')
        box.setText('检测到挑战副本的记录，但你还没有设置团队名。是否进行设置以激活名人堂功能？')
        box.setInformativeText('已发现「浮屠寂庐」的记录。选择「否」后，此副本不再提示。')
        yes = box.addButton('是', QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton('否', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(yes)
        box.setEscapeButton(no)
        yes.clicked.connect(lambda: self.settings(focus_team=True))
        no.clicked.connect(self._dismiss_challenge)
        box.open()

    def _dismiss_challenge(self):
        try:
            self.config.saveSettings({'general': {'challenge868dismissed': 1}})
        except (OSError, ValueError) as exc:
            self._error('保存挑战提示偏好', str(exc))

    def settings(self, *, focus_team=False):
        from window.QtSettings import SettingsDialog
        installation = self.config.item['general'].get('jx3path', '')
        masked = bool(self.config.item['general'].get('mask'))
        dialog = SettingsDialog(self.config, self)
        if focus_team:
            dialog.team_name.setFocus()
            dialog.team_name.selectAll()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            version = signature(self.config)
            installation_changed = installation != self.config.item['general'].get('jx3path', '')
            if version != self.library_version or installation_changed:
                self._stop_watch()
            self.mingyi.set_role(None if installation_changed else self.recorder.currentData())
            self.library_version = version
            new_mask = bool(self.config.item['general'].get('mask'))
            if new_mask != masked:
                self.nameMaskChanged.emit(new_mask)
                self.refresh_summary()
            if dialog.saved_changes != {'general': {'mask': int(new_mask)}}:
                self.discover_library()
            self._upload_state()

    def open_loot_rates(self):
        from window.QtLootRates import LootDialog
        if not hasattr(self, 'loot_dialog'):
            self.loot_dialog = LootDialog(self.config, self)
        self.loot_dialog.open()

    def open_online_replay(self):
        from window.QtOnlineReplay import OnlineReplayDialog
        dialog = OnlineReplayDialog(self, mask=bool(self.config.item['general'].get('mask')))
        self.nameMaskChanged.connect(dialog.set_name_mask)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()
        return dialog

    def _startup(self):
        from window.QtLootRates import offer_loot
        self._start_services()
        offer_loot(self)

    def _start_services(self):
        signals = self.signals
        def load():
            from tools.Preload import refresh_rate_cache, read_rate_cache
            try:
                cached = read_rate_cache()
                signals.service.emit({'rates': cached[1], 'rateEdition': cached[0]})
                with urllib.request.urlopen(get_api_url('/getAnnouncement', {'edition': EDITION}),
                                            timeout=6) as response:
                    announcement = json.load(response)
                signals.service.emit({'announcement': announcement, 'logs_url': get_logs_url('/')})
                edition, rates = refresh_rate_cache(announcement['rateEdition'], cached)
                if edition != cached[0]:
                    signals.service.emit({'rates': rates, 'rateEdition': edition})
            except (OSError, ValueError, KeyError, TypeError):
                return
        threading.Thread(target=load, name='replay-metadata', daemon=True).start()

    def _refresh_ranks(self, result):
        from data.DisplayRanks import covers_saved_fight, desktop_percentiles, refresh_personal_percentiles
        # Reopening an older snapshot with the same published generation also
        # rebuilds its former single-metric comparisons from the cached rates.
        previous = getattr(result,'rankEdition', -1)
        if self.rates and (self.rate_edition > previous or
                           self.rate_edition == previous and getattr(result,'rankSchema',0) < 2):
            if not covers_saved_fight(result, self.rates):
                return False
            result.displayRanks = desktop_percentiles(result, self.rates)
            refresh_personal_percentiles(result,self.rates)
            result.rankSchema = 2
            result.rankEdition = self.rate_edition
            return True
        return False

    def _service(self, payload):
        if 'rates' in payload:
            self.rates, self.rate_edition = payload['rates'], payload['rateEdition']
            from window.QtResults import BattleView
            for index, dialog in self.dialogs.items():
                result = self.results[index]
                if self._refresh_ranks(result):
                    dialog.findChild(BattleView).refresh_display_ranks(result.displayRanks)
        if isinstance(payload.get('announcement'), dict):
            self._set_announcement(payload['announcement'])
        if 'logs_url' in payload:
            self.logs_url = payload['logs_url']

    def _set_announcement(self, data):
        from tools.Functions import parseEdition
        self.announcement = data.get('announcement') or ANNOUNCEMENT
        version = str(data.get('version', ''))
        try:
            newer = parseEdition(version) > parseEdition(EDITION)
        except (ValueError, IndexError):
            newer = False
        self.update_version = version if newer else ''
        url = QUrl(str(data.get('url') or ''))
        downloadable = url.isValid() and url.host() and url.scheme() in ('http', 'https')
        self.update_url = url.toString() if newer and downloadable else ''
        hint = f'可更新至 {version}' if newer else ''
        self.announce_btn.setToolTip(hint)
        self.announce_btn.setAccessibleDescription(hint)
        self.update_indicator.setVisible(newer)
        if newer and not self.update_prompted:
            self.update_prompt_timer.start(0)

    def _offer_update(self):
        if not self.update_version or self.update_prompted or self.closing:
            return
        # The loot introduction can open a second modal, and a slow response
        # can arrive while the user already has settings or a file picker open.
        if QApplication.activeModalWidget() is not None:
            self.update_prompt_timer.start(250)
            return
        self.update_prompted = True
        box = QMessageBox(self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setOption(QMessageBox.Option.DontUseNativeDialog)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle('发现新版本')
        box.setTextFormat(Qt.TextFormat.PlainText)
        if self.update_url:
            box.setText(f'剑三警长 {self.update_version} 已发布，是否更新？')
            box.setInformativeText(f'当前版本为 {EDITION}。选择「前往更新」会打开下载页。')
            download = box.addButton('前往更新', QMessageBox.ButtonRole.AcceptRole)
            later = box.addButton('稍后', QMessageBox.ButtonRole.RejectRole)
            url = QUrl(self.update_url)
            download.clicked.connect(lambda: QDesktopServices.openUrl(url))
            box.setDefaultButton(download)
            box.setEscapeButton(later)
        else:
            box.setText(f'剑三警长 {self.update_version} 已发布。')
            box.setInformativeText('更新公告暂未提供可用的下载地址。')
            box.addButton('知道了', QMessageBox.ButtonRole.AcceptRole)
        box.open()

    def announce(self):
        from window.QtSettings import AnnounceDialog, LicenseDialog
        dialog = AnnounceDialog(self.announcement, self)
        dialog.layout().addWidget(self._button('查看使用协议',
                                  lambda: LicenseDialog(dialog, read_only=True).exec()))
        if self.update_url:
            dialog.layout().addWidget(self._button('打开更新下载页',
                                      lambda: QDesktopServices.openUrl(QUrl(self.update_url))))
        dialog.exec()

    def open_logs(self):
        from ServerAddress import FALLBACK_ADDRESS
        url = self.logs_url or 'https://' + FALLBACK_ADDRESS['logs']['host'] + '/'
        QDesktopServices.openUrl(QUrl(url))

    def closeEvent(self, event):
        if self.mingyi.applying:
            self.status_label.setText('正在写入茗伊配置，请在设置完成后退出。')
            event.ignore()
            return
        if self.busy:
            if not self.closing and QMessageBox.question(self, '退出剑三警长',
                    '当前任务结束后退出？后续排队的战斗将停止分析。') == QMessageBox.StandardButton.Yes:
                self.closing = True
                self._stop_watch()
                self.cancel_batch()
            event.ignore()
            return
        self._stop_watch()
        self.closing = True
        self.recount_timer.stop()
        event.accept()


def run(*, upload_replays=True, offline_preview=False):
    import sys
    from window.QtSettings import LicenseDialog, load_desktop_config, offer_recount_writeback
    app = QApplication.instance() or QApplication(sys.argv)
    configure_application(app)
    config_path = Path(get_writable_path('config.ini'))
    if not config_path.is_file():
        if LicenseDialog().exec() != QDialog.DialogCode.Accepted:
            return 0
    try:
        config = load_desktop_config(config_path)
    except (OSError, ValueError) as exc:
        QMessageBox.critical(None, '无法读取配置', str(exc))
        return 1
    if not offline_preview:
        offer_recount_writeback(config, None)
    window = DesktopWindow(config, services=not offline_preview, discover=True,
                           upload_replays=upload_replays and not offline_preview)
    if offline_preview:
        window.setWindowTitle(f'剑三警长 {EDITION} · 本地复测 · 复盘不上传')
    window.show()
    return app.exec()
