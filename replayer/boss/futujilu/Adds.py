"""东方未暝的工匠转火。实例决定归属，喊话只用于校准起点和组轮。"""
from collections import defaultdict

from data.DataContent import get_reflected_damage


# 141787 同名，但只是场景里的工匠。三只飞刃台工匠共用一个转火窗口。
PLATFORM = "139288"
FIGHTER = "141786"
TYPES = {PLATFORM: ("操作台工匠", 3), FIGHTER: ("战斗工匠", 1)}


class AddTracker:
    """保留逐实例证据，等复盘确定实际结束时间后统一裁剪。所有输出时间用毫秒。"""

    def __init__(self, info, start_time):
        self.info = info
        self.owners = getattr(info, "summonOwners", {})
        self.start = start_time
        self.templates = {key: str(npc.templateID) for key, npc in info.npc.items()
                          if str(npc.templateID) in TYPES}
        self.calls = []
        self.events = defaultdict(list)

    def observe(self, event):
        t = event.time - self.start
        if t < 0:
            return
        kind = event.dataType
        if kind == "Shout":
            npc = self.info.npc.get(event.id)
            if (str(getattr(npc, "templateID", "")) == "138051"
                    and event.content.strip('"') in ("杀了他们！", "殺了他們！")):
                self.calls.append(t)
        elif kind in ("Scene", "Battle", "Death") and event.id in self.templates:
            if kind == "Death":
                killer = getattr(event, "killer", "")
                killer = self.owners.get(killer, killer)
                self.events[event.id].append((t, "death", killer, 0))
            else:
                present = event.enter if kind == "Scene" else event.fight
                self.events[event.id].append((t, "seen" if present else "exit", "", 0))
        elif kind == "Skill":
            if event.target in self.templates and event.damageEff > 0:
                caster = self.owners.get(event.caster, event.caster)
                if caster in self.info.player:
                    self.events[event.target].append((t, "hit", caster, event.damageEff))
                else:
                    # 牵骨机傀的碎骨击也能打到战斗工匠，不能把这部分计给玩家。
                    self.events[event.target].append((t, "other", (caster, event.id), event.damageEff))
            elif event.caster in self.templates and event.target in self.info.player:
                reflected = get_reflected_damage(event, self.info)
                if reflected:
                    self.events[event.caster].append((t, "reflect", event.target, reflected[2]))
                elif event.id == "45681" and (event.damageEff or getattr(event, "damage", 0)
                                             or int(getattr(event, "fullResult", {}).get("9", 0))):
                    self.events[event.caster].append((t, "slash", event.target, 0))
                elif event.id == "31907":
                    self.events[event.caster].append((t, "seen", "", 0))
        elif kind == "Buff" and event.stack > 0 and getattr(event, "isValid", True):
            if (event.id == "35910" and self.templates.get(event.caster) == FIGHTER
                    and event.target in self.info.player):
                self.events[event.caster].append((t, "focus", event.target, 0))
            elif event.id == "36179" and self.templates.get(event.target) == FIGHTER:
                self.events[event.target].append((t, "enrage", "", 0))

    def finish(self, end_time):
        """返回按出现时间排序的轮次。玩家 first 是从本轮开始至首次有效伤害的延迟。"""
        cutoff = end_time - self.start
        events = {npc: sorted((x for x in rows if x[0] <= cutoff), key=lambda x: x[0])
                  for npc, rows in self.events.items()}
        seen = sorted((rows[0][0], npc) for npc, rows in events.items() if rows)
        waves = []
        for first, npc in seen:
            template = self.templates[npc]
            name, expected = TYPES[template]
            # 真实 JCL 里入场可能比喊话早几十毫秒，也可能晚约 5 秒，甚至晚于首击。
            call = min((t for t in self.calls if t <= cutoff and -500 <= first - t <= 10000),
                       key=lambda t: abs(t - first), default=None)
            if (waves and template == PLATFORM and waves[-1]["template"] == PLATFORM
                    and len(waves[-1]["targets"]) < expected
                    and first - waves[-1]["start"] <= 10000
                    and call == waves[-1]["call"]):
                wave = waves[-1]
            else:
                start = first if call is None else min(first, call)
                wave = dict(round=len(waves) + 1, name=name, template=template, call=call,
                            start=start, end=start, damage=0, kills=0, expected=expected,
                            players={}, targets=[], focus=[], slash={}, enrage="",
                            otherDamage=0, otherHits=[])
                waves.append(wave)
            self._add_target(wave, npc, events[npc], cutoff)
        for wave in waves:
            if wave["kills"] == wave["expected"]:
                wave["result"] = "全部击杀"
            elif len(wave["targets"]) < wave["expected"]:
                wave["result"] = "仅见%d/%d只" % (len(wave["targets"]), wave["expected"])
            else:
                wave["result"] = "部分击杀" if wave["kills"] else "未见击杀"
        return waves

    def _add_target(self, wave, npc, events, cutoff):
        """同一实例跨视界切换可连续离场、入场。只把重伤事件当作击杀证据。"""
        target = dict(id=npc, start=events[0][0], damage=0, otherDamage=0, killer="")
        wave["targets"].append(target)
        death = next((row for row in events if row[1] == "death"), None)
        if death:
            target.update(end=death[0], result="已击杀")
            wave["kills"] += 1
        elif events[-1][1] == "exit":
            target.update(end=events[-1][0], result="离场，未见击杀")
        else:
            target.update(end=cutoff, result="战斗结束，未见击杀")
        wave["end"] = max(wave["end"], target["end"])
        if wave["template"] == FIGHTER:
            wave["enrage"] = "未见狂暴"
            if any(wave["start"] + 20000 < t <= target["end"] and kind != "exit"
                   for t, kind, _, _ in events):
                wave["enrage"] = "存活超20秒，狂暴待核"

        for t, kind, source, amount in events:
            if t > target["end"]:
                break
            if kind == "enrage":
                wave["enrage"] = "已狂暴"
            elif kind == "focus":
                if not wave["focus"] or wave["focus"][-1]["player"] != source:
                    wave["focus"].append(dict(time=t, player=source))
            elif kind == "slash":
                wave["slash"][source] = wave["slash"].get(source, 0) + 1
            elif kind == "other":
                caster, skill = source
                wave["otherHits"].append(dict(time=t, caster=caster, skill=skill,
                                              damage=amount, target=npc))
                wave["otherDamage"] += amount
                target["otherDamage"] += amount
            elif kind in ("hit", "reflect", "death") and source in self.info.player:
                if source not in wave["players"]:
                    wave["players"][source] = dict(damage=0, first=None, kills=0, targets={}, reflected=0)
                row = wave["players"][source]
                if kind == "death":
                    if not target["killer"]:
                        target["killer"] = source
                        row["kills"] += 1
                    continue
                if kind == "reflect":
                    row["reflected"] += amount
                elif row["first"] is None or t - wave["start"] < row["first"]:
                    row["first"] = t - wave["start"]
                row["targets"][npc] = row["targets"].get(npc, 0) + amount
                row["damage"] += amount
                target["damage"] += amount
                wave["damage"] += amount
