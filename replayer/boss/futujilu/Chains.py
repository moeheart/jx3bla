"""牵骨机傀索命链。点名按轮保留，挣脱和结局跟随实际被牵引的人。"""
from collections import defaultdict


def _clock(ms):
    return "%d:%06.3f" % (ms // 60000, ms % 60000 / 1000)


class ChainTracker:
    def __init__(self, info, start_time):
        self.info = info
        self.start = start_time
        self.puppets = {key for key, npc in info.npc.items() if str(npc.templateID) == "138637"}
        self.marks = []
        self.pulls = []
        self.events = defaultdict(list)

    def observe(self, event):
        kind = event.dataType
        if event.time < self.start:
            return
        if kind == "Death" and event.id in self.info.player:
            self.events[event.id].append(event)
            return
        # 骨钉刺 139707 也有 46059，玩家自身还会同时产生一次零伤害挣脱。
        if (kind not in ("Skill", "Buff") or event.caster not in self.puppets
                or event.target not in self.info.player):
            return
        if kind == "Skill":
            if getattr(event, "scheme", 1) != 1 or getattr(event, "resultType", 0) == 1:
                return
            if event.id == "46096":
                self.pulls.append(event)
            elif event.id in ("46069", "46070", "46059", "46948"):
                self.events[event.target].append(event)
        elif event.id == "34416" and event.stack and getattr(event, "isValid", True):
            self.marks.append(event)
        elif event.id in ("34311", "34312", "34313"):
            self.events[event.target].append(event)

    def finish(self, end_time):
        """一次 46096 对应一行，同轮两个方向共用点名名单，不能从等级推断一一对应。"""
        rounds = []
        for pull in sorted(self.pulls, key=lambda e: e.time):
            if pull.time > end_time:
                continue
            if not rounds or pull.time - rounds[-1][0].time > 1500:
                rounds.append([])
            rounds[-1].append(pull)
        rows = []
        for i, pulls in enumerate(rounds):
            start = pulls[0].time
            stop = rounds[i + 1][0].time - 1 if i + 1 < len(rounds) else end_time
            # 34416 的点名持续 8 秒，取同轮快照并去掉重复刷新。
            marks = {}
            for mark in self.marks:
                if mark.caster == pulls[0].caster and 0 <= start - mark.time <= 10000:
                    marks.setdefault(mark.target, dict(time=mark.time - self.start,
                                                       level=getattr(mark, "level", None)))
            for pull in pulls:
                row = self._trace(pull, stop)
                row.update(round=i + 1, markedIDs=list(marks), marks=marks)
                row["summary"] = self._summary(row)
                rows.append(row)
        return rows

    def _trace(self, pull, stop):
        # 34311 上层快照可能迟于第一次挣脱，应从控制技能本身开始计数。
        groups = [[]]
        weak = []
        result, evidence = "未见结局", "记录截至"
        end = stop
        end_line = None
        removed = None
        for event in sorted(self.events[pull.target], key=lambda e: e.time):
            if event.time < pull.time or event.time > stop:
                continue
            if removed is not None and event.time - removed > 250:
                break
            if event.dataType == "Death":
                result, evidence, end = "解链前重伤", "玩家重伤", event.time
                break
            if event.caster != pull.caster:
                continue
            t = event.time - self.start
            if event.dataType == "Skill":
                if event.id == "46059":
                    result, evidence, end = "已解链", "索命链断开 46059", event.time
                    end_line = getattr(event, "sourceLine", None)
                    break
                if event.id == "46948":
                    result, evidence, end = "碎骨击命中", "碎骨击 46948", event.time
                    end_line = getattr(event, "sourceLine", None)
                    break
                if removed is not None:
                    continue
                if len(groups[-1]) >= 6 or (groups[-1] and t - groups[-1][-1] >= 10000):
                    groups.append([])
                groups[-1].append(t)
            elif removed is not None:
                continue
            elif event.id == "34311" and not event.stack:
                # 移除也可能由其他伤害重伤触发，给同帧的明确结局留出时间。
                removed = end = event.time
                result, evidence = "状态消失，结局待核", "索命链 34311 消失"
            elif event.stack and getattr(event, "isValid", True):
                if event.id == "34313" and (not weak or t - weak[-1] > 10000):
                    weak.append(t)
                # 弱点失效后可重新被控，保留重置后尚未挣脱就重伤的零次组。
                elif (event.id == "34312" and groups[-1] and weak
                      and groups[-1][-1] <= weak[-1] and t - weak[-1] > 9000):
                    groups.append([])
        return dict(start=pull.time - self.start, end=end - self.start, playerID=pull.target,
                    line=getattr(pull, "sourceLine", None), level=getattr(pull, "level", None),
                    groups=groups, weak=weak, attempts=sum(map(len, groups)),
                    result=result, evidence=evidence, endLine=end_line)

    def _summary(self, row):
        name = self.info.getName
        marked = "、".join("%s（%s）" % (name(p), _clock(mark["time"]))
                          for p, mark in row["marks"].items())
        lines = ["第%d轮点名 %s" % (row["round"], marked or "未见记录"),
                 "%s 实际牵引 %s（46096）" % (_clock(row["start"]), name(row["playerID"]))]
        for i, group in enumerate(row["groups"], 1):
            times = "、".join("+%.3f" % ((t - row["start"]) / 1000) for t in group)
            lines.append("第%d组挣脱 %d 次%s" % (i, len(group), "（牵引后 %s 秒）" % times if times else ""))
        if row["weak"]:
            lines.append("弱点出现 " + "、".join(map(_clock, row["weak"])))
        lines.append("%s %s（%s）" % (_clock(row["end"]), row["result"], row["evidence"]))
        return "\n".join(lines)
