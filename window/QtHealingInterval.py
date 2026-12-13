"""Desktop interval filter for the recorded healing ledger."""
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QVBoxLayout, QWidget,
)

from Constants import OCC_NAME_DICT
from replayer.HealingIntervals import interval_stats
from tools.HealingSegments import comparable_ledger_metrics, ranked_presets
from window.QtResults import _fill, _healing_guide_button, _table


def _time_label(ms):
    seconds, millis = divmod(abs(int(ms)), 1000)
    return ('−' if ms < 0 else '') + f'{seconds // 60}:{seconds % 60:02d}.{millis:03d}'


class HealingIntervalDialog(QDialog):
    def __init__(self, parent, data, detail):
        super().__init__(parent)
        self.data = data
        self.origin = data['combatRange'][0]
        self.redact = parent._redact
        self.setWindowTitle('区间治疗统计')
        self.resize(860, 530)
        layout = QVBoxLayout(self)
        scope = QLabel('这里统计全团的 rHPS 和标准 tHPS，沿用整场逐笔得分。'
                       '治疗按落点计入，化解和减伤按挡下伤害的时刻计入，短区间内可能集中出现。')
        scope.setWordWrap(True)
        layout.addWidget(scope)
        self.selector = QComboBox()
        self.selector.addItem('自定义区间')
        self.selector.addItem('全场', [[0, data['durationMs']]])
        tracker = getattr(parent, 'tracker', {})
        self.comparable = comparable_ledger_metrics(data, tracker if isinstance(tracker,dict) else vars(tracker))
        self.rank_parts = [None,None]
        for part, name, spans in ranked_presets(data, detail or {}):
            self.rank_parts.append(part if getattr(parent,'boss',None) == '田承嗣' else None)
            label = (f'{name} · {_time_label(spans[0][0] - self.origin)} – '
                     f'{_time_label(spans[0][1] - self.origin)}') if len(spans) == 1 else name
            self.selector.addItem(label, spans)
        self.start, self.end = QDoubleSpinBox(), QDoubleSpinBox()
        form = QFormLayout()
        form.addRow('选择区间', self.selector)
        self.bounds = QWidget()
        bounds = QHBoxLayout(self.bounds)
        bounds.setContentsMargins(0, 0, 0, 0)
        for label, control in (('开始', self.start), ('结束', self.end)):
            bounds.addWidget(QLabel(label))
            control.setDecimals(3)
            control.setRange(-self.origin / 1000., (data['durationMs'] - self.origin) / 1000.)
            control.setSuffix(' 秒')
            control.setKeyboardTracking(False)
            bounds.addWidget(control)
        self.start.setValue(-self.origin / 1000.)
        self.end.setValue((data['durationMs'] - self.origin) / 1000.)
        form.addRow(self.bounds)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = _table()
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(_healing_guide_button(), QDialogButtonBox.ButtonRole.HelpRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.selector.currentIndexChanged.connect(self.refresh)
        self.start.valueChanged.connect(self.refresh)
        self.end.valueChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        custom = self.selector.currentIndex() == 0
        self.bounds.setVisible(custom)
        if custom:
            ranges = [[round(self.start.value() * 1000) + self.origin, round(self.end.value() * 1000) + self.origin]]
        else:
            ranges = self.selector.currentData()
        result = interval_stats(self.data, ranges)
        elapsed, effective = result['elapsedMs'], result['effectiveMs']
        rows, occs, tips = [], [], {}
        part = self.rank_parts[self.selector.currentIndex()]
        if elapsed:
            messages = [f'区间共 {elapsed / 1000:g} 秒，治疗有效时长 {effective / 1000:g} 秒。']
            if abs(result['panelTimeMs'] - elapsed) >= 1:
                messages.append(f"面板HPS 采用日志记录的战斗时长 {result['panelTimeMs'] / 1000:g} 秒。")
            if self.selector.currentText().startswith(('首领关键段', '关键段')):
                messages.append(self.data['criticalDescription'])
            if not self.data['rhpsAvailable']:
                messages.append('本场缺少计算致死窗口的血量记录。')
            if not self.data['thpsAvailable']:
                messages.append('本场尚未配置标准 tHPS 参数。')
            if any(p['panelMismatch'] for p in result['players'].values()):
                messages.append('带 * 的区间面板HPS 与有效治疗量按 JCL 计算，游戏面板中的技能差额缺少事件时间。')
            self.status.setText(' '.join(filter(None, messages)))
            ordered = sorted(result['players'].items(), key=lambda item: (
                item[1]['sum']['rhps'] or 0, item[1]['sum']['thps'] or 0, item[1]['sum']['hps']), reverse=True)
            for pid, stats in ordered:
                person = self.data['players'][pid]
                occ = person['occ']
                row = [self.redact(person['name']), OCC_NAME_DICT.get(occ, occ)]
                for metric in ('rhps', 'thps', 'hps'):
                    for field in ('perSecond', 'sum'):
                        value = stats[field][metric]
                        cell = f'{value:,.1f}' if value is not None else None
                        if metric == 'hps' and stats['panelMismatch'] and cell is not None:
                            cell += ' *'
                        row.append(cell)
                if part:
                    for col,metric in ((2,'rhps'),(4,'thps')):
                        if stats['perSecond'][metric] is not None:
                            tips[len(rows),col] = (self.parentWidget()._segment_tip(person['name'],part,metric)
                                if metric in self.comparable else '旧区间账本缺少匹配的计算版本。重新解析 JCL 后可查看百分位。')
                rows.append(row)
                occs.append(occ)
        else:
            self.status.setText('结束时间须晚于开始时间。')
        _fill(self.table, ['玩家', '心法', 'rHPS', '贡献量', '标准 tHPS', '轴疗得分', '面板HPS', '有效治疗量'],
              rows, occs, tips=tips)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)


def show_interval(parent, data, detail):
    HealingIntervalDialog(parent, data, detail).exec()
