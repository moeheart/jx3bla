"""浮屠寂庐·东方未暝。复盘保留单场事件，不把分工或受害者当作责任判定。"""
import re
from collections import defaultdict

from data.DataContent import get_reflected_damage
from replayer.boss.General import GeneralReplayer
from replayer.boss.futujilu.Adds import AddTracker
from replayer.boss.futujilu.Chains import ChainTracker
from replayer.boss.futujilu.Iron import INNER, IronTracker
from replayer.boss.futujilu.Nails import NailTracker, nail_pot
from replayer.boss.futujilu.Names import BUFFS, CALLS, CASTS, RESONANCE, SKILLS, ZODIAC_DAMAGE
from replayer.boss.futujilu.Timeline import CAST_SHOUTS, SHOUTS, build_timeline
from tools.ReplayRevision import DONGFANG_REVISION

BODY = "138051"
INSTRUMENT = "139662"
CLEAR = re.compile(r"^\[全[胜勝]！25人挑[战戰]浮屠寂[庐廬]\][：:]\d+/\d+[，,]击败东方未暝！25人挑战\(完成\)")
# 仅收伤害子技能。反伤和黄道判定母技能均不可作为第二次受击。
RISKS = {"45640", "45643", "45645", "45648", "45651", "45670", "45678", "45681",
         "45690", "46934", "46948", "46949", "47078", "47104", "47108", *ZODIAC_DAMAGE}
COUNTERS = {"45640": "cleaveHits", "45651": "spinHits", "45670": "pierceHits",
            "45690": "bladeHits", "46948": "breakHits", "47108": "shockHits"}
PEAKS = {"35862": "woundsPeak", "36082": "shockPeak", "31409": "fragilePeak"}


def dongfang_encounter(bld, boss):
    """短开文件可能以宠物命名。仅凭本体快照不能排除同图其他战斗。"""
    if boss == "东方未暝":
        return True
    bodies = {k for k, n in bld.info.npc.items() if str(n.templateID) == BODY}
    return bool(bodies) and any(
        (e.dataType == "Battle" and e.id in bodies and e.fight == 1)
        or (e.dataType == "Skill" and e.target in bodies and e.caster in bld.info.player and e.damageEff > 0)
        for e in bld.log)


def _bounds(bld, bodies, start, end):
    # 本体的重伤比全胜消息晚约 19 秒。只认本场专属系统行或本体重伤。
    messages = [e.time for e in getattr(bld, "systemMessages", ())
                if e.channel == "MSG_SYS" and start < e.time <= end and CLEAR.match(e.content)]
    clear = min(messages, default=None)
    death = next((e.time for e in bld.log if e.dataType == "Death" and e.id in bodies
                  and start < e.time <= end), None)
    if bodies and clear and (death is None or clear <= death):
        return clear, "全胜系统消息·击败东方未暝"
    if death:
        return death, "东方未暝本体重伤"
    # 失败日志保留团灭结算，去掉插件结束后补录的空白。没有配对标记则不裁剪。
    markers = getattr(bld.info, "recountMarkers", ())
    if len(markers) == 2 and markers[0][0] and not markers[1][0] and markers[0][1] == markers[1][1]:
        finish = markers[0][3] + markers[1][5]
        if markers[1][5] > 0 and start < finish < end:
            return finish, ""
    return end, ""


class DongfangWeimingReplayer(GeneralReplayer):
    def __init__(self, bld, occDetailList, startTime, finalTime, battleTime, bossNamePrint, config):
        self.templates = {key: str(n.templateID) for key, n in bld.info.npc.items()}
        self.bodies = {k for k, template in self.templates.items() if template == BODY}
        end, self.reason = _bounds(bld, self.bodies, startTime, finalTime)
        super().__init__(bld, occDetailList, startTime, end, end - startTime, bossNamePrint, config)

    def initBattle(self):
        super().initBattle()
        self.activeBoss = "东方未暝"
        for npc in self.bodies:
            self.bh.setMainTarget(npc)
        self.win = int(bool(self.reason))
        self.detail.update(dongfangRevision=DONGFANG_REVISION, winReason=self.reason, hazards=[],
                           collapse=[], resonance=[], platform=[])
        if self.reason:
            self.detail["winEvidence"] = [dict(time=self.finalTime, rule=self.reason)]
        self.trackers = {name: cls(self.bld.info, self.startTime) for name, cls in (
            ("iron", IronTracker), ("nails", NailTracker), ("adds", AddTracker), ("chains", ChainTracker))}
        self.active_calls = {}
        self.last_wave = {}
        self.last_damage = {}
        self.stacks = defaultdict(dict)
        self.timeline = []
        for row in self.statDict.values():
            row["battle"].update(dict.fromkeys(("bodyDamage", "addDamage", "nailCount", "zodiacHits",
                                                *COUNTERS.values(), *PEAKS.values()), 0))

    def _environment(self, event, label, skill=None, color="#336699"):
        self.timeline.append((event.time, skill or str(event.id), label, 0, event.dataType.lower(), color))

    def _buff(self, e):
        if e.target not in self.statDict:
            return
        stack = e.stack if (getattr(e, "isValid", True)
                            and getattr(e, "delete", False) not in ("true", "1", True)) else 0
        if e.id in PEAKS:
            self.stacks[e.target][e.id] = stack
            stats = self.statDict[e.target]["battle"]
            key = PEAKS[e.id]
            stats[key] = max(stats[key], stack)
        # 碎钉刺移除快照有缺漏，稍后沿用治疗明细的同一窗口。
        if e.id in CALLS and e.id != "35909":
            key = (e.target, e.id)
            if stack:
                # 上轮内场可能缺少移除。新一轮获得时不能继续沿用上轮的起点。
                if (e.id == INNER and key in self.active_calls and not getattr(e, "isInitial", False)
                        and e.time - self.active_calls[key] > 4000):
                    self._close_call(key, e.time, "missing")
                self.active_calls.setdefault(key, e.time)
            elif key in self.active_calls:
                self._close_call(key, e.time)

    def _close_call(self, key, end, reason="remove"):
        player, skill = key
        start = self.active_calls.pop(key)
        if skill == "34306":
            self.detail["platform"].append(dict(playerID=player, start=start-self.startTime,
                                                end=end-self.startTime))
            return
        duration = max(0, end-start) if skill == INNER else 0
        self.bh.setCall(skill, CALLS[skill], "12452", start, duration, player, "气劲记录")
        if skill == INNER:
            self.bh.log["call"][player][-1]["endReason"] = reason

    def _cast_collapse(self, e, source):
        rows = self.detail["collapse"]
        t = e.time - self.startTime
        if rows and rows[-1]["start"] is not None and abs(t - rows[-1]["start"]) < 1000:
            if source == "读条":
                rows[-1].update(start=t, source=source)
            return
        rows.append(dict(start=t, source=source, end=None, damage=0, result="未见结算"))

    def _collapse(self, e, outcome, damage=0):
        t = e.time - self.startTime
        rows = self.detail["collapse"]
        if rows and rows[-1]["end"] is not None and abs(rows[-1]["end"] - t) <= 150:
            return
        if not rows or rows[-1]["end"] is not None or t - rows[-1]["start"] > 15000:
            rows.append(dict(start=None))
        row = rows[-1]
        row.update(end=t, result=outcome, damage=damage, line=getattr(e, "sourceLine", None))
        if outcome == "本体扣血":
            # 第四次可能只扣除剩余气血。原始值仅供核对，不用它反推玩家伤害或判胜。
            row["rawDamage"] = e.damage or None

    def _hit(self, e, absorb):
        # 一次群伤按施法者、技能、等级聚合，保留每次实际结算和对应行号。
        t = e.time - self.startTime
        key = (e.id, e.level, e.caster)
        wave = self.last_wave.get(key)
        if wave is None or t - wave["time"] > 150:
            name = BUFFS[e.id] if e.scheme == 2 else SKILLS[e.id]
            if e.id in ZODIAC_DAMAGE and e.level == 2:
                name += "·加强"
            if e.id == "45648" and e.level == 1:
                name += "·单人"
            if e.id in ("47078", "47104"):
                name += "·%d档" % e.level
            wave = dict(time=t, id=e.id, level=e.level, name=name, caster=e.caster,
                        hits=[], damage=0, deaths=[])
            self.last_wave[key] = wave
            self.detail["hazards"].append(wave)
            # 刀风骨影没有独立读条，按场地群伤记一次。玩家操作、失败受击和结算只进明细。
            if e.id == "46949":
                self._environment(e, name, color="#b91c1c")
            if e.id == "45678":
                self._collapse(e, "覆灭命中")
        hit = dict(playerID=e.target, time=t, damage=e.damageEff, raw=e.damage, absorb=absorb,
                   stacks={BUFFS.get(k, "脆弱"): v for k, v in self.stacks[e.target].items() if v},
                   line=getattr(e, "sourceLine", None))
        wave["hits"].append(hit)
        wave["damage"] += e.damageEff
        counter = "zodiacHits" if e.id in ZODIAC_DAMAGE else COUNTERS.get(e.id)
        if counter:
            self.statDict[e.target]["battle"][counter] += 1
        if e.damageEff > 0:
            self.last_damage[e.target] = (wave, hit)

    def _skill(self, e):
        if e.target in self.bodies and e.caster in self.statDict:
            self.statDict[e.caster]["battle"]["bodyDamage"] += e.damageEff
        if e.caster in self.bodies and getattr(e, "reflectionDamage", 0):
            reflected = get_reflected_damage(e, self.bld.info)
            if reflected:
                self.statDict[reflected[0]]["battle"]["bodyDamage"] += reflected[2]
        if getattr(e, "resultType", 0) == 1:
            return
        if e.target in self.statDict and e.damageEff > 0:
            self.last_damage.pop(e.target, None)
        if e.caster in self.statDict:
            return
        if e.scheme != 1:
            # 星灼是气劲的周期伤害，与黄道星团的初次命中分开记录。
            if e.scheme == 2 and e.id == "36077" and e.level == 1 and e.target in self.statDict:
                absorb = int(e.fullResult.get("9", 0))
                if e.damage or e.damageEff or absorb:
                    self._hit(e, absorb)
            return
        if e.id == "45679" and e.caster == e.target and e.target in self.bodies and e.damageEff > 0:
            self._collapse(e, "本体扣血", e.damageEff)
        if e.target not in self.statDict:
            return
        if e.id in RESONANCE and self.templates.get(e.caster) == INSTRUMENT:
            t = e.time - self.startTime
            rows = self.detail["resonance"]
            if not rows or rows[-1]["id"] != e.id or t - rows[-1]["time"] > 150:
                rows.append(dict(time=t, id=e.id, color=RESONANCE[e.id], players=[]))
            if e.target not in rows[-1]["players"]:
                rows[-1]["players"].append(e.target)
        if e.id in RISKS:
            absorb = int(e.fullResult.get("9", 0))
            if e.damage or e.damageEff or absorb:
                self._hit(e, absorb)

    def analyseSecondStage(self, event):
        if not self.startTime <= event.time <= self.finalTime:
            return
        for tracker in self.trackers.values():
            tracker.observe(event)
        kind = event.dataType
        if kind == "Skill":
            self._skill(event)
        elif kind == "Buff":
            self._buff(event)
        elif kind == "Cast" and event.id in CASTS and event.caster in self.templates:
            if event.id == "45679":
                if self.templates[event.caster] == INSTRUMENT:
                    self._cast_collapse(event, "读条")
            else:
                self._environment(event, CASTS[event.id])
        elif kind == "Shout" and event.id in self.bodies:
            if "地迸天" in event.content:
                self._cast_collapse(event, "喊话")
            for prefix, skill in CAST_SHOUTS.items():
                if prefix in event.content:
                    self._environment(event, CASTS[skill], skill)
                    break
            for prefix, label in SHOUTS.items():
                if prefix in event.content:
                    self._environment(event, label)
                    break
        elif kind == "Death" and event.id in self.statDict:
            previous = self.last_damage.pop(event.id, None)
            if previous:
                wave, hit = previous
                t = event.time - self.startTime
                if 0 <= t - hit["time"] <= 500:
                    hit["death"] = t
                    wave["deaths"].append(event.id)
            for key in [key for key in self.active_calls if key[0] == event.id]:
                self._close_call(key, event.time, "death")
            self.stacks.pop(event.id, None)

    def countFinal(self):
        if self.detail.get("dongfang"):
            return
        for key in list(self.active_calls):
            self._close_call(key, self.finalTime, "missing")
        raid = {name: tracker.finish(self.finalTime) for name, tracker in self.trackers.items()}
        self.detail["dongfang"] = raid
        self.detail["bodyDamageSummary"] = {
            "players": sum(r["battle"]["bodyDamage"] for r in self.statDict.values()),
            "mechanism": sum(row["damage"] for row in self.detail["collapse"]),
        }
        for item in raid["nails"]:
            self.statDict[item["playerID"]]["battle"]["nailCount"] += 1
            self.addPot(nail_pot(item, self.occDetailList, self.bossNamePrint))
            label = "碎钉刺（推定）" if item["inferred"] else "碎钉刺"
            self.bh.setCall("35909", label, "12452", self.startTime + item["start"],
                            0, item["playerID"],
                            "第%d轮 · %s · %s" % (item["round"], item["outcome"], item["ironText"]))
        for wave in raid["adds"]:
            for pid, row in wave["players"].items():
                self.statDict[pid]["battle"]["addDamage"] += row["damage"]
        for row in self.detail["collapse"]:
            if row["start"] is not None:
                t = self.startTime + row["start"]
                kind = "cast" if row["source"] == "读条" else "shout"
                self.timeline.append((t, "45679", "天垣覆灭", 0, kind, "#9333a8"))
        build_timeline(self.bh, self.timeline, self.bhBlackList)
        self.detail["phaseSummary"] = "星寰视界 %d 轮   ·   碎钉刺 %d 人次   ·   工匠 %d 轮   ·   覆灭 %d 次" % (
            len({r["round"] for r in raid["iron"]}), len(raid["nails"]), len(raid["adds"]),
            len(self.detail["collapse"]))
        super().countFinal()
