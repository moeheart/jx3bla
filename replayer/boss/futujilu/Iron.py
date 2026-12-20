"""东方未暝的陨铁轨迹。每轮内场独立，按持有者和传递证据串起每一块铁。"""
from collections import defaultdict


STAGES = {1: "陨铁", 2: "熔·红", 3: "锻·黄", 4: "萃·蓝", 5: "刃·白"}
ZODIAC = {"45675": "星环", "45673": "星落", "45674": "星河", "45676": "星团"}
SKILLS = set(ZODIAC) | {"47160", "46736", "45648"}
IRON = "34867"
INNER = "35843"
GATE, BALL, LINK = "138757", "138756", "139639"


def _position(npc):
    return getattr(npc, "firstX", None), getattr(npc, "firstY", None)


def _clock(ms):
    return f"{ms // 60000}:{ms // 1000 % 60:02}.{ms // 100 % 10}"


def _active(event):
    return event.stack > 0 and getattr(event, "delete", False) not in ("true", True, "1")


def _gain(event):
    return event.dataType == "Buff" and event.id == IRON and _active(event)


class IronTracker:
    """只缓存与陨铁有关的少量事件，延迟到战斗终点确定后再配对。"""

    def __init__(self, info, start_time):
        self.info = info
        self.start = start_time
        self.records = []

    def observe(self, event):
        if event.time < self.start:
            return
        kind = event.dataType
        if kind == "Shout":
            if "且入星盘" not in event.content and "且入星盤" not in event.content:
                return
            if (event.id in self.info.player
                    or getattr(self.info.npc.get(event.id), "templateID", "138051") != "138051"):
                return
        elif kind == "Scene":
            npc = self.info.npc.get(event.id)
            if not event.enter or getattr(npc, "templateID", "") not in (GATE, BALL, LINK):
                return
        elif kind == "Death":
            if event.id not in self.info.player:
                return
        elif kind == "Skill":
            if (event.id not in SKILLS or event.target not in self.info.player
                    or getattr(event, "scheme", 1) != 1 or getattr(event, "resultType", 0) == 1):
                return
        elif kind == "Buff":
            if (event.id not in (IRON, INNER, "35909") or event.target not in self.info.player
                    or (event.stack and not getattr(event, "isValid", True))):
                return
        else:
            return
        self.records.append(event)

    def finish(self, end_time):
        records = sorted((e for e in self.records if e.time <= end_time), key=lambda e: e.time)
        # 喊话、碎钉刺、分摊和内场标记相差约 1.5 秒。合并轮次锚点，
        # 缺喊话时也能回放。场景重载的初始快照不独自开启下一轮。
        rounds = []
        for e in records:
            anchor = (e.dataType == "Shout" or (e.dataType == "Skill" and e.id == "45648")
                      or (e.dataType == "Buff" and e.id in (INNER, "35909") and _active(e)
                          and not getattr(e, "isInitial", False)))
            if anchor and (not rounds or e.time - rounds[-1][0].time > 4000):
                rounds.append([])
            if not rounds and e.id in (IRON, "47160"):
                rounds.append([])
            if rounds:
                rounds[-1].append(e)
        rows = []
        for number, records in enumerate(rounds, 1):
            stop = rounds[number][0].time if number < len(rounds) else end_time
            rows.extend(_IronRound(self.info, self.start, number, records).replay(stop))
        return rows


class _IronRound:
    def __init__(self, info, start, number, records):
        self.info, self.start, self.number = info, start, number
        self.records = records
        self.rows = []
        self.held = {}
        self.by_player = defaultdict(list)
        self.balls = []
        self.seen = set()
        gates, links = set(), {}
        for e in records:
            if e.dataType == "Scene":
                npc = info.npc[e.id]
                xy = _position(npc)
                if None in xy:
                    continue
                if npc.templateID == GATE:
                    gates.add(xy)
                elif npc.templateID == LINK and getattr(npc, "firstZ", None):
                    links[xy] = npc.firstZ
                elif npc.templateID == BALL:
                    self.balls.append(e)
            elif e.dataType != "Shout":
                who = e.id if e.dataType == "Death" else e.target
                self.by_player[who].append(e)

        # 139639 的外侧连线端点与门同 XY。只取首次快照，后续插牌会改变高度。
        # 三门初始连线不齐或该高度与另一门重叠时，不猜位置。
        self.positions = {}
        if len(gates) == 3 and gates <= links.keys():
            heights = sorted(gates, key=links.get, reverse=True)
            for label, xy in zip("上中下", heights):
                if all(abs(links[other] - links[xy]) > 500 for other in gates - {xy}):
                    self.positions[xy] = label

    def _new(self, who, time, level, inferred=False):
        row = dict(round=self.number, index=len(self.rows) + 1, start=time - self.start,
                   holderID=who, holder=self.info.getName(who) if who else "",
                   level=level, events=[], originID=who, inferred=inferred,
                   roundStart=self.records[0].time - self.start)
        self.rows.append(row)
        if who:
            self.seen.add(who)
            self.held[who] = row
            stage = STAGES.get(level, str(level))
            text = row["holder"] + "·" + stage
            self._step(row, time, "inferred" if inferred else "gain",
                       text + "（推定持有，未见获得）" if inferred else text)
        return row

    def _step(self, row, time, action, text, **data):
        row["events"].append(dict(time=time - self.start, action=action, text=text,
                                  player=row["holderID"], level=row["level"], **data))

    def _close(self, who, time, result, **data):
        row = self.held.pop(who)
        row.update(end=time - self.start, result=result)
        self._step(row, time, "end", result, **data)

    def _transfer_pairs(self):
        # JCL 有时只记录传递和接收，缺发出者的移除。只按技能指定目标
        # 以及该目标的获得关联，绝不用两个人相近的增删时间猜交接。
        pairs = {}
        for i, e in enumerate(self.records):
            if e.dataType != "Skill" or e.id != "47160":
                continue
            gain = next((g for g in self.records[i+1:]
                         if _gain(g) and g.target == e.target and not getattr(g, "isInitial", False)
                         and g.time - e.time <= 800), None)
            if gain is not None:
                key = id(gain)
                pairs[key] = (e, gain) if key not in pairs else None
        return {id(pair[0]): pair[1] for pair in pairs.values() if pair}

    def _transfer(self, event, gain, pending):
        who = event.caster
        source = self.held.get(who)
        if gain and not source and who in self.info.player:
            # 12/19 22:07:50 有发出、原持有者移除、接手者获得，缺初始获得。
            # 从第一条可见证据开始，不补造分摊时刻的陨铁。
            lost = next((x for x in self.by_player[who] if x.dataType == "Buff"
                         and x.id == IRON and not _active(x) and x.level == gain.level
                         and 0 <= x.time - event.time <= 500), None)
            if lost:
                source = self._new(who, event.time, lost.level, inferred=True)
        if not source:
            return
        if gain and event.target not in self.held and gain.level == source["level"]:
            pending[id(gain)] = (self.held.pop(who), event)
        else:
            self._step(source, event.time, "attempt",
                       "传给%s（接收待核）" % self.info.getName(event.target), target=event.target)

    def _gate(self, event, near):
        # 46736 在门内每约 250ms 跳一次。必须还看到 2 级以上铁消失，
        # 不能把每次踩门当成投入，也不能用共鸣反推某人的投牌。
        gate = min((g for g in near if g.dataType == "Skill" and g.id == "46736"),
                   key=lambda g: abs(g.time - event.time), default=None)
        if not gate or event.level < 2:
            self._close(event.target, event.time, "消失，去向未明")
            return
        xy = _position(self.info.npc.get(gate.caster))
        position = self.positions.get(xy)
        # 不能用同一颗球认定两人的投牌。门位和时间都唯一才当作交叉验证。
        balls = [b for b in self.balls if abs(b.time - event.time) <= 500
                 and _position(self.info.npc[b.id]) == xy]
        ball = balls[0] if len(balls) == 1 else None
        if ball:
            players = {x.target for x in self.records if x.dataType == "Skill"
                       and x.id == "46736" and x.caster == gate.caster
                       and abs(x.time - ball.time) <= 1000}
            if any(x.dataType == "Buff" and x.id == IRON and x.level >= 2
                   and not _active(x) and abs(x.time - ball.time) <= 500
                   for player in players - {event.target} for x in self.by_player[player]):
                ball = None
        result = "星门投入" if ball else "疑似星门投入"
        if position:
            result += f"（推定{position}位）"
        self._close(event.target, event.time, result, gateID=gate.caster, position=position,
                    gateTime=gate.time - self.start, line=getattr(gate, "sourceLine", None),
                    ballID=ball.id if ball else None,
                    ballTime=ball.time - self.start if ball else None)

    def replay(self, stop):
        pairs = self._transfer_pairs()
        pending = {}
        for e in self.records:
            kind = e.dataType
            if kind in ("Shout", "Scene"):
                continue
            who = e.id if kind == "Death" else e.target
            if kind == "Skill":
                if e.id == "47160":
                    self._transfer(e, pairs.get(id(e)), pending)
                elif e.id in ZODIAC and who in self.held:
                    self._step(self.held[who], e.time, "hit",
                               ("强" if e.level == 2 else "") + ZODIAC[e.id],
                               skill=e.id, skillLevel=e.level, caster=e.caster,
                               line=getattr(e, "sourceLine", None))
                continue
            if _gain(e):
                if id(e) in pending:
                    row, move = pending.pop(id(e))
                    self.held[who] = row
                    self.seen.add(who)
                    row.update(holderID=who, holder=self.info.getName(who))
                    self._step(row, e.time, "transfer", "传给" + row["holder"],
                               source=move.caster, castTime=move.time - self.start,
                               line=getattr(move, "sourceLine", None))
                    continue
                stage = STAGES.get(e.level, str(e.level))
                row = self.held.get(who)
                if not row:
                    self._new(who, e.time, e.level)
                elif e.level != row["level"]:
                    action = "up" if e.level > row["level"] else "down"
                    row["level"] = e.level
                    self._step(row, e.time, action, ("升至" if action == "up" else "降至") + stage)
                continue
            if kind == "Buff" and e.id == IRON and who not in self.seen:
                # 可见的唯一证据可能是重伤后几毫秒才记录的移除。以重伤/出场为
                # 最晚可持有时刻，另存实际移除时间，不补造此前的持有区间。
                first = min((x.time for x in self.by_player[who] if 0 <= e.time - x.time <= 500
                             and (x.dataType == "Death" or
                                  (x.dataType == "Buff" and x.id == INNER and not _active(x)))),
                            default=e.time)
                row = self._new(who, first, e.level, inferred=True)
                row["removalTime"] = e.time - self.start
            if who not in self.held or (kind == "Buff" and (_active(e) or e.id == "35909")):
                continue
            near = [x for x in self.by_player[who] if abs(x.time - e.time) <= 500]
            dead = next((x for x in near if x.dataType == "Death"), None)
            left = next((x for x in near if x.dataType == "Buff" and x.id == INNER
                         and not _active(x)), None)
            if kind == "Buff" and e.id == IRON:
                # 先升级再重伤的相邻包必须保留升级。旧等级延迟到达的移除也不应关掉新等级。
                if e.level != self.held[who]["level"]:
                    continue
                change = next((g for g in near if _gain(g) and g.time >= e.time
                               and g.level != e.level), None)
                if change and all(not x or change.time < x.time for x in (dead, left)):
                    continue
            if dead or left:
                self._close(who, (dead or left).time, "持铁重伤" if dead else "离开内场")
            else:
                self._gate(e, near)
        for who in list(self.held):
            self._close(who, stop, "记录截止，未见移除")
        if not self.rows:
            row = self._new("", self.records[0].time, 0)
            row.update(index=0, end=stop - self.start, result="本轮未见陨铁")
        for row in self.rows:
            row["stage"] = STAGES.get(row["level"], "")
            row["path"] = " → ".join(_clock(s["time"]) + " " + s["text"] for s in row["events"])
        return self.rows
