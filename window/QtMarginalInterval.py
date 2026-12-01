"""区间内边际使用同一条有效伤害轴和整场有效时长。"""
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHeaderView, QLabel, QVBoxLayout,
)

from Constants import OCC_NAME_DICT
from replayer.MarginalStats import interval_losses
from window.QtResults import _dps_guide_button, _fill, _table


class IntervalMarginalDialog(QDialog):
    def __init__(self, parent, marginal):
        super().__init__(parent)
        self.setWindowTitle("区间内边际 DPS")
        self.resize(640, 540)
        self.data = marginal
        self.redact = parent._redact
        layout = QVBoxLayout(self)
        note = QLabel("按少打伤害从低到高排列。区间内按本人和团辅均缺席估算。"
                      "阵亡后仍生效的持续伤害、气劲和复活后的变化需另行判断。")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.start = QDoubleSpinBox()
        self.end = QDoubleSpinBox()
        for label, control in (("开始", self.start), ("结束", self.end)):
            control.setDecimals(3)
            control.setRange(0, marginal["durationMs"] / 1000)
            control.setSuffix(" 秒")
            control.setKeyboardTracking(False)
            form.addRow(label, control)
        self.end.setValue(marginal["durationMs"] / 1000)
        layout.addLayout(form)
        self.table = _table()
        layout.addWidget(self.table)
        self.status = QLabel()
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton(_dps_guide_button(), QDialogButtonBox.ButtonRole.HelpRole)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.start.valueChanged.connect(self.refresh)
        self.end.valueChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        start, end = round(self.start.value() * 1000), round(self.end.value() * 1000)
        rows, occs = [], []
        if start < end:
            seconds = self.data["seconds"]
            losses = interval_losses(self.data, start, end)
            players = self.data["players"]
            for pid in sorted(players, key=lambda p: losses[p]):
                row = players[pid]
                occ = row["occ"]
                rows.append([self.redact(row["name"]), OCC_NAME_DICT.get(occ, occ),
                             round(losses[pid]), round(losses[pid] / seconds, 2)])
                occs.append(occ)
            self.status.setText(f"折合 DPS 按全团共同有效时长 {seconds:.3f} 秒计算。")
        else:
            self.status.setText("结束时间须晚于开始时间。")
        _fill(self.table, ["玩家", "心法", "区间少打伤害", "折合全场 DPS"], rows, occs)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)


def show_interval(parent, marginal):
    IntervalMarginalDialog(parent, marginal).exec()
