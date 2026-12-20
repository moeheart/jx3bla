"""浮屠寂庐·东方未暝的单场复盘。所有表格只依赖可保存的快照。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPlainTextEdit, QSplitter, QTabWidget

from replayer.boss.futujilu.Nails import nail_pot
from replayer.boss.futujilu.Names import SKILLS
from window.QtResults import _fill as fill_table, _label, _padded_page, _table


def _fill(table, headers, rows, *args, **kwargs):
    fill_table(table, headers, rows, *args, **kwargs)
    for i in range(len(headers) - 1):
        table.setColumnWidth(i, table.columnWidth(i) + 12)


def clock(ms):
    return "—" if ms is None else f"{ms//60000}:{ms%60000/1000:06.3f}"


def _amount(value):
    return "—" if value is None else f"{value:,}"


def _records(body, title, headers, rows, descriptions):
    """选中摘要后展示完整时间线，长文本不依赖悬浮提示。"""
    if not rows:
        body.addWidget(_label("本场未记录" + title + "。"))
        body.addStretch()
        return
    split = QSplitter(Qt.Orientation.Vertical)
    split.setChildrenCollapsible(False)
    table = _table()
    table.setObjectName(title)
    _fill(table, headers, rows)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setMinimumHeight(90)
    split.addWidget(table)
    split.addWidget(details)
    split.setSizes([340, 180])
    body.addWidget(split)
    table.selectionModel().currentRowChanged.connect(
        lambda index: details.setPlainText(descriptions[index.row()] if index.isValid() else ""))
    table.selectRow(0)


class DongfangView(QTabWidget):
    def __init__(self, view):
        super().__init__()
        self.raid = view.detail["dongfang"]
        self.detail = view.detail
        self.names = view.names_by_id
        self.mask = view._redact
        self.occupations = view.occupations
        for label, factory in (("陨铁去向", self.iron), ("碎钉刺", self.nails), ("工匠转火", self.adds),
                               ("星尘与覆灭", self.collapse), ("机傀索命链", self.chains), ("机制受击", self.hazards)):
            page, body = _padded_page()
            self.addTab(page, label)
            factory(body)

    def name(self, pid):
        return self.mask(self.names.get(str(pid), "未识别队员")) if pid else "—"

    def iron(self, body):
        body.addWidget(_label("每行一块陨铁，选中查看持有与转交过程。上、中、下按星门连线的初始高度推定。"))
        rows, notes = [], []
        for item in self.raid["iron"]:
            steps = item["events"]
            rows.append([item["round"], item["index"] or "—", clock(item["start"]), self.name(item["originID"]),
                         sum(s["action"] == "transfer" for s in steps), self.mask(item["holder"]) or "—",
                         item["stage"] or "—", clock(item["end"]), item["result"]])
            notes.append("\n".join(
                f'{clock(s["time"])}　' + self._step(s)
                + (f'　〔JCL {s["line"]} 行〕' if s.get("line") else "") for s in steps) or item["result"])
        _records(body, "陨铁", ["轮", "块", "首次可见", "最初持有者", "传递次数", "最后持有者", "最终状态", "结束", "去向"], rows, notes)

    def _step(self, step):
        if step["action"] == "transfer":
            return f'{self.name(step["source"])} → {self.name(step["player"])}　传递'
        if step["action"] in ("gain", "inferred"):
            return self.mask(step["text"])
        return f'{self.name(step["player"])}　{self.mask(step["text"])}'

    def nails(self, body):
        body.addWidget(_label("对照分摊时点查看治疗吸收和出铁。实际回血为剩余治疗中的有效部分。战斗记录中也有逐人提示。"))
        rows, notes = [], []
        for n in self.raid["nails"]:
            rows.append([n["round"], self.mask(n["player"]), clock(n["split"]), _amount(n["before"]),
                         _amount(n["after"]), _amount(n["effective"]), n["ironText"],
                         ("推定 · " if n["inferred"] else "") + n["outcome"], self.mask(n["summary"])])
            pot = nail_pot(n, {}, "东方未暝")
            notes.append(self.mask("\n".join([pot[4], *pot[5]])))
        _records(body, "碎钉刺", ["轮", "玩家", "分摊", "分摊前吸收", "分摊后吸收", "实际回血", "陨铁", "结果", "吸收来源"],
                 rows, notes)

    def adds(self, body):
        waves = self.raid["adds"]
        if not waves:
            body.addWidget(_label("本场未记录工匠。"))
            body.addStretch()
            return
        self.wave = QComboBox()
        self.wave.setAccessibleName("工匠轮次")
        for w in waves:
            self.wave.addItem(f'第 {w["round"]} 轮　{w["name"]}　{clock(w["start"])} – {clock(w["end"])}'
                              f'　击杀 {w["kills"]}/{w["expected"]}　{w["result"]}')
        body.addWidget(self.wave)
        summary = _label()
        body.addWidget(summary)
        self.damage = _table()
        body.addWidget(self.damage)
        body.addWidget(_label("首击从本轮最早出现证据起算，反伤计入伤害但不计为主动首击。占比按本轮玩家伤害计算。"))

        def show(index):
            w = waves[index]
            targets = w["targets"]
            info = [f'玩家伤害 {_amount(w["damage"])}　其他伤害 {_amount(w["otherDamage"])}'
                    f'　持续 {(w["end"]-w["start"])/1000:.2f} 秒　{w["enrage"]}']
            for i, npc in enumerate(targets, 1):
                killer = " · " + self.name(npc["killer"]) if npc["killer"] else ""
                info.append(f'{i} 号　{clock(npc["end"])}　{npc["result"]}{killer}　'
                            f'伤害 {_amount(npc["damage"]+npc["otherDamage"])}')
            for hit in w["otherHits"]:
                info.append(f'{clock(hit["time"])}　{SKILLS.get(hit["skill"], hit["skill"])}　其他伤害 {_amount(hit["damage"])}')
            if w["focus"]:
                info.append("工匠注视　" + " → ".join(f'{clock(f["time"])} {self.name(f["player"])}' for f in w["focus"]))
            summary.setText("\n".join(info))
            rows, occ, bars = [], [], []
            for pid in sorted(self.names, key=lambda k: -w["players"].get(k, {}).get("damage", 0)):
                row = w["players"].get(pid, {})
                amount = row.get("damage", 0)
                first = row.get("first")
                rows.append([self.name(pid), _amount(amount), f'{amount/w["damage"]:.1%}' if w["damage"] else "—",
                             f'{first/1000:.3f}' if first is not None else "—",
                             *[_amount(row.get("targets", {}).get(n["id"], 0)) for n in targets],
                             _amount(row.get("reflected", 0)), row.get("kills", 0), w["slash"].get(pid, 0)])
                occ.append(self.occupations.get(self.names[pid]))
                bars.append(amount)
            _fill(self.damage, ["玩家", "有效伤害", "占比", "首击（秒）",
                                *[f"{i+1} 号" for i in range(len(targets))], "其中反伤", "击杀", "连斩受击"],
                  rows, occ, bars={0: bars})
            self.damage.setColumnWidth(0, max(150, self.damage.columnWidth(0)))
            self.damage.scrollToTop()
        self.wave.currentIndexChanged.connect(show)
        show(0)

    def collapse(self, body):
        totals = self.detail.get("bodyDamageSummary")
        if totals:
            players, mechanism = totals["players"], totals["mechanism"]
            body.addWidget(_label(f"玩家对本体有效伤害  {players:,}　　覆灭实际扣血  {mechanism:,}　　"
                                  f"已记录本体扣血合计  {players + mechanism:,}"))
        body.addWidget(_label("星尘共鸣按颜色合并同波次玩家。覆灭只统计本体实际扣血，"
                              "气血不足时可能低于原始伤害。未见结算时保留未知。"))
        events = []
        for r in self.detail["resonance"]:
            events.append((r["time"], [clock(r["time"]), "星尘共鸣", r["color"], len(r["players"]), "—", "—",
                                      "、".join(map(self.name, r["players"]))]))
        for i, r in enumerate(self.detail["collapse"], 1):
            label = f'第 {i} 次覆灭'
            if r["start"] is not None:
                events.append((r["start"], [clock(r["start"]), label, r.get("source", "读条"), "—", "—", "—", "天垣覆灭"]))
            if r["end"] is not None:
                hit = next((h for h in self.detail["hazards"] if h["id"] == "45678" and h["time"] == r["end"]), None)
                events.append((r["end"], [clock(r["end"]), label, r["result"], len(hit["hits"]) if hit else "—",
                                          _amount(r.get("rawDamage")), _amount(r["damage"] or None),
                                          "、".join(self.name(h["playerID"]) for h in hit["hits"])
                                          if hit else "本体自身伤害，不计入玩家输出"]))
            elif r["start"] is not None:
                events[-1][1][-1] = "记录截止，未见结算"
        if not events:
            body.addWidget(_label("本场未记录共鸣或覆灭。"))
            body.addStretch()
            return
        table = _table()
        _fill(table, ["时间", "机制", "颜色 / 结果", "受击人数", "本体原始伤害", "本体实际扣血", "受击玩家 / 说明"],
              [row for _, row in sorted(events)])
        body.addWidget(table)

    def chains(self, body):
        body.addWidget(_label("机傀索命链按实际被拉者记录。点名与挡链者可能不同，弱点过期后可能再次挣脱。"))
        rows, notes = [], []
        for c in self.raid["chains"]:
            rows.append([c["round"], clock(c["start"]), self.name(c["playerID"]), c["attempts"], clock(c["end"]),
                         c["result"], "、".join(map(self.name, c["markedIDs"])) or "—"])
            notes.append(self.mask(c["summary"]))
        _records(body, "机傀索命链", ["轮", "被拉", "实际被拉者", "挣脱次数", "结束", "结果", "该轮点名"], rows, notes)

    def hazards(self, body):
        waves = self.detail["hazards"]
        if not waves:
            body.addWidget(_label("本场未记录机制受击。"))
            body.addStretch()
            return
        controls = QHBoxLayout()
        skill = QComboBox()
        skill.setAccessibleName("受击技能")
        skill.addItems(["重点机制与重伤", "全部机制", *sorted({w["name"] for w in waves})])
        player = QComboBox()
        player.setAccessibleName("受击玩家")
        player.addItem("全团", "")
        for pid in self.names:
            player.addItem(self.name(pid), pid)
        controls.addWidget(skill)
        controls.addWidget(player)
        count = _label()
        controls.addWidget(count, 1)
        body.addLayout(controls)
        body.addWidget(_label("重伤指该次实际承伤后 0.5 秒内重伤，且中间没有其他实际承伤。全额吸收也记受击。"))
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.hits = _table()
        self.people = _table()
        split.addWidget(self.hits)
        split.addWidget(self.people)
        body.addWidget(split)

        def filter_rows():
            pid = player.currentData()
            mode = skill.currentIndex()
            selected = []
            for w in waves:
                if mode == 0 and not (w["deaths"] or w["id"] in {"45670", "45678", "45690", "46948", "46949", "47108"}
                                      or w["name"] == "裂骨钉·单人" or w["id"] == "47104" and w["level"] >= 2):
                    continue
                if mode > 1 and w["name"] != skill.currentText():
                    continue
                if not pid or any(h["playerID"] == pid for h in w["hits"]):
                    selected.append(w)
            count.setText(f"{len(selected)} 次结算　下表显示所选结算的全体受击者")
            rows = [[clock(w["time"]), w["name"], len(w["hits"]), _amount(w["damage"]), len(w["deaths"]),
                     "、".join(self.name(h["playerID"]) for h in w["hits"])] for w in selected]
            _fill(self.hits, ["时间", "技能", "人次", "实际承伤", "重伤", "受击者"], rows)

            def show(index):
                hits = selected[index.row()]["hits"] if index.isValid() else []
                hits = sorted(hits, key=lambda h: (h["playerID"] != pid, "death" not in h, -h["damage"]))
                _fill(self.people, ["玩家", "实际承伤", "伤害值", "吸收", "重伤时间", "JCL 行", "受击时可见气劲"],
                      [[self.name(h["playerID"]), _amount(h["damage"]), _amount(h["raw"]), _amount(h["absorb"]),
                        clock(h.get("death")), h["line"] or "—", "　".join(f"{k} {v} 层" for k, v in h["stacks"].items()) or "—"]
                       for h in hits])
            self.hits.selectionModel().currentRowChanged.connect(show)
            if rows:
                self.hits.selectRow(0)
            else:
                show(self.hits.currentIndex())
        skill.currentIndexChanged.connect(filter_rows)
        player.currentIndexChanged.connect(filter_rows)
        filter_rows()
