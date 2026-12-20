"""东方未暝·碎钉刺。只说明治疗与分摊的先后，不推定团队安排。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from replayer.Name import THERAPY_ABSORB_BUFFS
from replayer.HealingAbsorb import NAIL_CAPACITY as CAPACITY


# 35909 一级 atGlobalTherapyAbsorb。JCL [8] 是被吸收的治疗，
# [6] 是剩余治疗，[14] 是其中实际回到血条的部分。[9] 为伤害吸收。
CAST_MS = 7000
# 实录里技能结果可早于 Buff 快照，也可能稍晚于移除。只回看吸收包。
SNAPSHOT_MS = 500
IRON_MS = 750


@dataclass
class _Target:
    mark: int | None = None
    applied: int | None = None
    removed: int | None = None
    death: int | None = None
    split: int | None = None
    split_line: int | None = None
    share: dict = field(default_factory=dict)
    iron: int | None = None
    transfer_in: int | None = None
    transfer_out: int | None = None
    iron_lost: int | None = None
    packets: list = field(default_factory=list)


class NailTracker:
    def __init__(self, info, start_time):
        self.info = info
        self.start = start_time
        self.rounds = []
        self.targets = {}
        self.other_absorbs = defaultdict(set)
        self.recent = defaultdict(list)

    def _round(self, time):
        # 裂骨钉读条、点名、碎钉刺获得可能分别缺失，三者属于同轮。
        if not self.rounds or time - self.rounds[-1][0] > CAST_MS + 2000:
            self.targets = {}
            self.rounds.append((time, self.targets))

    def observe(self, event):
        kind = event.dataType
        time = event.time - self.start
        if time < 0:
            return
        if kind == "Cast" and event.id == "45646":
            self._round(time)
        elif kind == "Death":
            self.other_absorbs.pop(event.id, None)
            self.recent.pop(event.id, None)
            row = self.targets.get(event.id)
            if row and row.death is None:
                row.death = time
        elif kind == "Buff" and event.target in self.info.player:
            player = event.target
            gain = (event.stack > 0 and getattr(event, "isValid", True)
                    and getattr(event, "delete", False) not in ("true", True, "1"))
            if event.id in ("34291", "35909"):
                if gain:
                    if getattr(event, "isInitial", False) and player in self.targets:
                        if event.id == "34291" or self.targets[player].applied is not None:
                            return
                    self._round(time)
                    if player not in self.targets:
                        self.targets[player] = _Target()
                    row = self.targets[player]
                    if event.id == "34291" and row.mark is None:
                        row.mark = time
                    if event.id == "35909" and row.applied is None:
                        row.applied = time
                        if row.mark is None:
                            row.packets.extend(p for p in self.recent.get(player, ())
                                               if p[0] >= time - SNAPSHOT_MS)
                elif event.id == "35909" and player in self.targets:
                    # 一些 JCL 只上报移除，之前的吸收可能一直持续到分摊之后。
                    row = self.targets[player]
                    if row.removed is None:
                        row.removed = time
            elif event.id == "34867" and event.level == 1 and not getattr(event, "isInitial", False):
                row = self.targets.get(player)
                if row and gain and row.iron is None:
                    row.iron = time
                if row and not event.stack and row.iron_lost is None:
                    row.iron_lost = time
            elif getattr(event, "full_id", "").strip('"') in THERAPY_ABSORB_BUFFS:
                key = (event.id, getattr(event, "instanceID", None))
                if gain:
                    self.other_absorbs[player].add(key)
                else:
                    self.other_absorbs[player].discard(key)
        elif kind == "Skill":
            caster, target = event.caster, event.target
            if getattr(event, "scheme", 1) == 1 and getattr(event, "resultType", 0) != 1:
                if event.id == "45647" and caster in self.targets and target in self.info.player:
                    self.targets[caster].share.setdefault(target, time)
                elif event.id == "45648" and target in self.targets:
                    row = self.targets[target]
                    if row.split is None:
                        row.split = time
                        row.split_line = getattr(event, "sourceLine", None)
                elif event.id == "47160":
                    if target in self.targets and self.targets[target].transfer_in is None:
                        self.targets[target].transfer_in = time
                    if caster in self.targets and self.targets[caster].transfer_out is None:
                        self.targets[caster].transfer_out = time
            result = getattr(event, "fullResult", {})
            debt = int(result.get("8", 0))
            if debt or getattr(event, "heal", 0) or getattr(event, "healEff", 0):
                self._packet(time, target, event, debt, 0)
            leech = int(result.get("7", 0))
            if leech > 0:
                self._packet(time, caster, event, 0, leech)

    def _packet(self, time, player, event, debt, leech):
        row = self.targets.get(player)
        if row is None and debt <= 0:
            return
        # 保留日志顺序。同一毫秒内也会先后出现分摊、治疗或 Buff 移除。
        packet = (time, event, debt, leech, bool(self.other_absorbs.get(player)),
                  row is None or row.split is None, row is None or row.applied is None,
                  row is not None and row.removed is not None)
        if row is not None:
            if row.death is None and (row.removed is None or time <= row.removed + SNAPSHOT_MS):
                row.packets.append(packet)
        elif player in self.info.player:
            recent = self.recent[player]
            recent[:] = [p for p in recent if p[0] >= time - SNAPSHOT_MS]
            recent.append(packet)

    def finish(self, end_time):
        result = []
        end = end_time - self.start
        for number, (_, targets) in enumerate(self.rounds, 1):
            for player, row in targets.items():
                entry = self._summarize(number, player, row, end)
                if entry:
                    result.append(entry)
        return sorted(result, key=lambda row: (row["round"], row["start"]))

    def _summarize(self, number, player, row, end):
        def visible(value):
            return value if value is not None and value <= end else None

        applied, removed = visible(row.applied), visible(row.removed)
        split, death = visible(row.split), visible(row.death)
        # 碎钉刺有时在两次快照间已解除。仅由裂骨钉点名和紧邻分摊、
        # 无其他已知吸收来源的完整 12000 吸收补记，独立标识推定。
        inferred = applied is None
        removal_only = inferred and removed is not None
        if inferred and (visible(row.mark) is None or (split is None and not removal_only)):
            return None
        start = applied
        if inferred:
            start = split - 1000 if split is not None else min(removed, row.mark + CAST_MS)
        stop = min(v for v in (end, death, removed) if v is not None)
        notes, heals = [], []
        paid = 0
        ambiguous = False
        for time, event, debt, leech, other, before, early, late in row.packets:
            if time > end or (death is not None and time > death):
                break
            if early and (not debt or other or time < start - SNAPSHOT_MS):
                continue
            if inferred and not removal_only and not before:
                break
            if late and (not debt or other or paid + debt != CAPACITY):
                continue
            ambiguous |= bool(debt and other)
            full = event.full_id.strip('"')
            heals.append(dict(time=time, casterID=event.caster, caster=self.info.getName(event.caster),
                              skill=self.info.getSkillName(full), fullID=full,
                              absorbed=debt, heal=0 if leech else event.heal,
                              effective=0 if leech else event.healEff, leech=leech,
                              sourceLine=getattr(event, "sourceLine", None),
                              phase="未分段" if split is None else "分摊前" if before else "分摊后"))
            paid += debt
            if paid >= CAPACITY and (not ambiguous or removed is None):
                break
        if removal_only:
            start = heals[0]["time"] if heals else removed
            notes.append("仅见碎钉刺移除，未见获得。起点取首笔可见的治疗吸收，无吸收时只标移除时间。")
        elif inferred:
            if paid != CAPACITY:
                return None
            start = heals[0]["time"]
            notes.append("未见碎钉刺获得，按裂骨钉点名和分摊前恰好 12000 治疗吸收推定。")
        elif heals and heals[0]["time"] < start:
            notes.append("首笔治疗吸收早于碎钉刺快照 %d 毫秒，已计入。" % (start-heals[0]["time"]))
            start = heals[0]["time"]
        if ambiguous or paid > CAPACITY:
            notes.append("可能叠加其他治疗吸收，仅展示窗口内日志总量，无法确认碎钉刺独占数值。")
            outcome = "吸收归属待核"
        elif paid == CAPACITY:
            stop = heals[-1]["time"]
            outcome = "已吸满" if split is None else heals[-1]["phase"] + "吸满"
            if removed is None:
                notes.append("未见碎钉刺移除，统计至累计吸收 12000 的最后一口。")
            elif stop > removed:
                notes.append("尾口吸收晚于移除 %d 毫秒，计入后恰好 12000。" % (stop-removed))
        elif death is not None and death <= stop:
            outcome = "重伤"
        elif removed is not None:
            outcome = "已移除，未见吸满"
        else:
            outcome = "未见移除"
        if split is None:
            notes.append("未见本人裂骨钉伤害，无法确定分摊时点。")
        iron_time = visible(row.iron)
        iron = None
        incoming, outgoing = visible(row.transfer_in), visible(row.transfer_out)
        lost = visible(row.iron_lost)
        if (split is not None and iron_time is not None and abs(iron_time-split) <= IRON_MS
                and (incoming is None or incoming > iron_time)):
            iron = True
        elif split is not None and end >= split + IRON_MS:
            iron = False
        iron_text = {True: "出铁", False: "未见出铁", None: "出铁待核"}[iron]
        if (split is not None and iron_time is None and lost is not None and split <= lost <= split + IRON_MS
                and (incoming is None or incoming > lost)):
            iron, iron_text = None, "疑似出铁"
            notes.append("未见获得陨铁，分摊后 %d 毫秒记录到一级陨铁移除。" % (lost - split))
        elif (split is not None and iron_time is None and outgoing is not None and lost is not None
                and split <= outgoing <= lost <= outgoing + IRON_MS and (incoming is None or incoming > lost)):
            iron, iron_text = None, "疑似出铁"
            notes.append("未见获得陨铁，%s 发出传递，%s 移除一级陨铁。请核对首持者。" %
                         (_clock(outgoing), _clock(lost)))
        partner_ids = [key for key, t in row.share.items() if key != player and t <= end]
        partners = [self.info.getName(key) for key in partner_ids]
        sources = Counter()
        for h in heals:
            sources[h["caster"]] += h["absorbed"]
        summary = "、".join("%s %d" % (name, value) for name, value in sources.most_common() if value)
        before = sum(h["absorbed"] for h in heals if h["phase"] == "分摊前") if split is not None else None
        raw = sum(h["heal"] for h in heals)
        return dict(round=number, playerID=player, player=self.info.getName(player),
                    start=start, end=stop, applied=applied, removed=removed, inferred=inferred,
                    split=split, splitLine=row.split_line if split is not None else None,
                    partnerIDs=partner_ids, partners=partners, iron=iron, ironText=iron_text,
                    ironTime=iron_time if iron else None,
                    before=before, after=paid-before if before is not None else None,
                    outcome=outcome, absorbed=paid, heal=raw, total=paid+raw,
                    effective=sum(h["effective"] for h in heals), leech=sum(h["leech"] for h in heals),
                    summary=summary or "未记录治疗吸收", notes=notes, heals=heals)


def _clock(time):
    return "%d:%06.3f" % (time//60000, time%60000/1000)


def nail_pot(row, occ_detail, boss_name):
    """每目标一条提示，即便零治疗或记录截断也不作扣分判断。"""
    label = "碎钉刺（推定）" if row["inferred"] else "碎钉刺"
    title = "%s 第%d轮%s · %s · %s · 吸收%d" % (
        _clock(row["start"]), row["round"], label, row["outcome"], row["ironText"], row["absorbed"])
    lines = ["是否应在分摊前解除，请对照本轮安排。"]
    if row["split"] is not None:
        lines.append("%s 裂骨钉，分摊队友 %s。分摊前吸收 %d，分摊后吸收 %d。" % (
            _clock(row["split"]), "、".join(row["partners"]) or "未记录", row["before"], row["after"]))
    if row["ironTime"] is not None:
        lines.append("%s 获得陨铁。" % _clock(row["ironTime"]))
    lines.append("治疗合计 %d，吸收 %d，剩余 %d（实际回血 %d），另有吸血 %d。" % (
        row["total"], row["absorbed"], row["heal"], row["effective"], row["leech"]))
    lines.append("吸收来源　" + row["summary"])
    lines.extend(row["notes"])
    for h in row["heals"]:
        amounts = "吸血 %d" % h["leech"] if h["leech"] else "吸收 %d，剩余 %d，实回 %d" % (
            h["absorbed"], h["heal"], h["effective"])
        lines.append("%s %s　%s · %s　%s" % (_clock(h["time"]), h["phase"], h["caster"], h["skill"], amounts))
    return [row["player"], occ_detail.get(row["playerID"], "0"), 2, boss_name, title, lines, 0]
