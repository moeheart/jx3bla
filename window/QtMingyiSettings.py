"""Main-window controls for checking a recorder and configuring the local game roles."""
from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, Slot
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget

from data.MingyiSettings import apply_all, check_role
from data.ReplayLibrary import find_recorder_root
from tools.ResourcePath import get_writable_path
from window.QtSettings import RequestJob, _confirm_recount_write


INCORRECT = ('当前角色的茗伊插件集设置不正确，会导致无法正常复盘，请正确设置。'
             '如果使用一键设置功能，则必须小退后再上线才可生效。')


class MingyiSettingsRow(QWidget):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.role = None
        self.context = None
        self.check_generation = 0
        self.jobs = {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.apply_btn = QPushButton('一键设置茗伊相关选项')
        self.apply_btn.clicked.connect(self.configure_all)
        row.addWidget(self.apply_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.warning = QLabel()
        self.warning.setStyleSheet('color: #a2261c;')
        self.warning.setWordWrap(True)
        self.warning.setTextFormat(Qt.TextFormat.PlainText)
        self.warning.hide()
        row.addWidget(self.warning, 1)
        self.refresh_btn = QPushButton('刷新')
        self.refresh_btn.setToolTip('重新检查当前角色保存在磁盘上的茗伊设置')
        self.refresh_btn.setAccessibleName('刷新当前角色的茗伊设置状态')
        self.refresh_btn.clicked.connect(self.refresh)
        self.refresh_btn.hide()
        row.addWidget(self.refresh_btn)

    def set_role(self, role):
        general = self.config.item['general']
        context = (role, general.get('jx3path', ''), bool(general.get('recountwriteback', 0)))
        if self.context != context:
            self.role = role
            self.context = context
            self.warning.hide()
            self.refresh_btn.hide()
            self.refresh()

    def refresh(self):
        self.check_generation += 1
        if self.role is None:
            return
        role, installation, writeback = self.context
        def read():
            root = find_recorder_root(installation)
            if root is None:
                raise ValueError('请在警长设置中选择正确的正式服目录。')
            return check_role(root, role, writeback=writeback)
        self.refresh_btn.setEnabled(False)
        self._start(str(self.check_generation), read)

    def configure_all(self):
        if self.applying:
            return
        general = self.config.item['general']
        root = find_recorder_root(general.get('jx3path', ''))
        if root is None:
            QMessageBox.warning(self, '未找到茗伊数据目录', '请在警长设置中选择正确的正式服目录。')
            return
        writeback = bool(general.get('recountwriteback', 0))
        saving = ('已开启解析结果回填，还将开启「脱离战斗时保存数据」。' if writeback else
                  '当前未开启解析结果回填，「脱离战斗时保存数据」沿用各角色的原设置。')
        details = (f'<p>将检查以下目录中所有本地账号和角色的配置，包括尚无战斗记录的角色。'
                   f'使用同一共享方案的角色也会受到影响。</p><p>{escape(str(root))}</p>'
                   '<p>将开启「战斗事件记录」「在秘境地图中启用」「保存所有角色记录」'
                   f'和「记录战斗统计数据」。{saving}</p>'
                   '<p>警长会先备份需要修改的配置。如果角色在线，请先小退到角色选择界面，'
                   '完成设置后再上线。登出时，茗伊可能写回本次登录期间手动改过的选项。</p>')
        if not _confirm_recount_write(self, '为所有本地角色设置茗伊插件集？', details,
                                      '备份并设置', title='一键设置茗伊相关选项'):
            return
        self.apply_btn.setEnabled(False)
        self.apply_btn.setText('正在设置茗伊选项…')
        config_file = getattr(self.config, 'filename', None) or get_writable_path('config.ini')
        backups = Path(config_file).parent / 'backups' / '茗伊设置'
        self._start('apply', lambda: apply_all(root, writeback=writeback, backup_root=backups))

    @property
    def applying(self):
        return 'apply' in self.jobs

    def _start(self, name, work):
        job = RequestJob(name, work)
        self.jobs[name] = job
        job.signals.completed.connect(self._complete, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    @Slot(str, object, str)
    def _complete(self, name, result, error):
        self.jobs.pop(name, None)
        if name == 'apply':
            self.apply_btn.setText('一键设置茗伊相关选项')
            self.apply_btn.setEnabled(True)
            self.refresh()
            if error:
                QMessageBox.warning(self, '茗伊设置未完成', error)
                return
            box = QMessageBox(self)
            box.setWindowTitle('茗伊设置结果')
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setIcon(QMessageBox.Icon.Warning if result.errors else QMessageBox.Icon.Information)
            if result.errors:
                box.setText(f'有 {len(result.errors)} 项未能完成，请查看详细信息。')
                box.setDetailedText('\n'.join(result.errors))
            elif not result.roles:
                box.setText('未找到可设置的本地角色。')
            elif result.updated_files:
                box.setText('已写入茗伊配置。在线角色需小退后再上线才可生效。')
            else:
                box.setText('所有角色的配置均已符合当前复盘要求。')
            details = f'检查了 {result.roles} 个角色，写入 {result.updated_files} 份配置，共 {result.changed_keys} 项。'
            if result.backup_dir:
                details += f'\n备份目录：{result.backup_dir}'
            box.setInformativeText(details)
            box.exec()
            return
        if name != str(self.check_generation):
            return
        issue = error or result.error
        if issue:
            self.warning.setText(f'无法检查当前角色的茗伊插件集设置。{issue}')
            self.warning.setToolTip('')
        elif not result.ok:
            self.warning.setText(INCORRECT)
            self.warning.setToolTip('需要开启：' + '、'.join(result.missing))
        self.refresh_btn.setEnabled(True)
        needs_attention = bool(issue) or not result.ok
        self.warning.setVisible(needs_attention)
        self.refresh_btn.setVisible(needs_attention)
