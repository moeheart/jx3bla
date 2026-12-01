"""Small recording helpers shared by the two final Luoyang encounters."""
from replayer.boss.General import GeneralReplayer
from window.SpecificBossWindow import SpecificBossWindow
from tools.Functions import parseTime
from replayer.boss.luoyangzhizhan.LuoyangEvidence import (
    record_call_buff, finish_calls, render_boss_window, reflected_contributions,
)
from replayer.boss.luoyangzhizhan.WinEvidence import LuoyangWinEvidence


class EncounterWindow(SpecificBossWindow):
    COLUMNS = ()
    TITLE = "洛阳之战"

    def loadWindow(self):
        render_boss_window(self, self.TITLE, self.COLUMNS)


class EncounterReplayer(GeneralReplayer):
    """Bookkeeping only; each boss implements its own phase/win/mechanic rules."""
    BOSS = ""
    MAIN_IDS = ()

    def initBattle(self):
        super().initBattle()
        self.activeBoss = self.BOSS
        self.victoryEvidence = LuoyangWinEvidence(self, self.BOSS, self.MAIN_IDS)
        self.lastHits = {}
        self.confirmedEnd = None
        self.detail["mechanicEvents"] = []
        self.detail["winEvidence"] = []
        self.finalized = False
        self.lastMainDamage = None
        self.lastMainDamageTarget = None
        self.pendingCombatEnd = None
        self.respawnedCombatEnd = None
        self.detail["endEvidence"] = []
        self.damageContributions = []
        self.mechanicContributions = []
        self.failurePots = []
        # Identity exists independently of whether the party managed to hit it.
        for npc_id in self.bld.info.npc:
            if self.template(npc_id) in self.MAIN_IDS:
                self.bh.setMainTarget(npc_id)

    def template(self, npc_id):
        npc = self.bld.info.npc.get(npc_id)
        return str(npc.templateID) if npc else ""

    def analyseSecondStage(self, event):
        # These encounters provide explicit mechanics. Preserve General's
        # combat bookkeeping without its automatic NPC/Buff noise collection.
        previous = len(self.bh.log['environment'])
        super().analyseSecondStage(event)
        del self.bh.log['environment'][previous:]

    def increment(self, player, key, amount=1, time=None):
        if player in self.statDict:
            stats = self.statDict[player]["battle"]
            stats[key] = stats.get(key, 0) + amount
            if time is not None:
                self.mechanicContributions.append((time, player, key, amount))

    def recordDamage(self, event, targets, key):
        if (event.caster in self.statDict and self.template(event.target) in targets
                and event.damageEff > 0):
            self.recordContribution(event, key)
            if targets == self.MAIN_IDS:
                self.pendingCombatEnd = None
                self.respawnedCombatEnd = None
                self.lastMainDamage = event.time
                self.lastMainDamageTarget = event.target
                self.bh.setMainTarget(event.target)
            return True
        return False

    def recordContribution(self, event, key):
        self.increment(event.caster, key, event.damageEff)
        self.damageContributions.append((event.time, event.caster, key, event.damageEff))

    def recordReflectedDamage(self, event, groups):
        # Only table counters change: incoming hit/axis/phase/win logic keeps
        # the original caster, target, damage and effective-damage fields.
        for player, key, amount in reflected_contributions(self, event, groups):
            self.increment(player, key, amount)
            self.damageContributions.append((event.time, player, key, amount))

    def callBuff(self, event, label, icon="341"):
        return record_call_buff(self, event, label, icon)

    def observedHit(self, event, key, label, cooldown=1000):
        """Record the victim and source without assigning responsibility."""
        if event.target not in self.statDict or event.damage <= 0:
            return False
        hitkey = (event.target, key)
        if event.time - self.lastHits.get(hitkey, -10**15) < cooldown:
            return False
        self.lastHits[hitkey] = event.time
        self.increment(event.target, key, time=event.time)
        self.detail["mechanicEvents"].append({
            "time": event.time, "player": self.bld.info.getName(event.target),
            "playerID": event.target,
            "skill": event.id, "mechanic": label, "damage": event.damage,
            "kind": "hit", "responsibility": "未据此判定"})
        return True

    def confirmedFailure(self, player, time, label, evidence):
        self.detail["mechanicEvents"].append({
            "time": time, "player": self.bld.info.getName(player),
            "mechanic": label, "kind": "failure", "evidence": evidence})
        pot = [self.bld.info.getName(player), self.occDetailList[player], 1,
               self.bossNamePrint, "%s %s" % (parseTime((time-self.startTime)/1000), label),
               [evidence], 0]
        self.addPot(pot)
        self.failurePots.append((time, pot))

    def confirmWin(self, time, rule):
        evidence = {"time": time, "rule": rule}
        if not any(row.get("time") == time and row.get("rule") == rule
                   for row in self.detail["winEvidence"]):
            self.detail["winEvidence"].append(evidence)
        if self.confirmedEnd is None or time < self.confirmedEnd:
            self.confirmedEnd = time
            self.trimmedFinalTime = min(self.trimmedFinalTime or time, time)
        self.win = 1
        self.detail["winReason"] = rule

    def observeCombatEnd(self, event):
        """Keep a candidate until all events rule out a temporary combat exit."""
        self.victoryEvidence.observe(event)
        if event.dataType not in ("Battle", "Scene") or self.template(event.id) not in self.MAIN_IDS:
            return
        if event.dataType == "Scene":
            if event.enter and self.lastMainDamageTarget == event.id:
                # After a wipe the boss can spawn again while the recorder is
                # still running. Keep the old exit for trimming a failed pull,
                # but it can no longer corroborate a victory on the new spawn.
                self.respawnedCombatEnd = self.pendingCombatEnd
                self.pendingCombatEnd = None
                self.lastMainDamageTarget = None
            return
        if event.fight:
            self.pendingCombatEnd = None
            self.respawnedCombatEnd = None
            if self.lastMainDamageTarget == event.id:
                self.lastMainDamageTarget = None
        elif self.lastMainDamageTarget == event.id and 0 <= event.time-self.lastMainDamage <= 5000:
            self.pendingCombatEnd = {"time": event.time, "rule": "main_npc_left_combat",
                "npcID": event.id, "template": self.template(event.id), "lastMainDamage": self.lastMainDamage}

    def applyCombatEnd(self):
        evidence = self.victoryEvidence.resolve()
        if evidence is not None:
            self.confirmWin(evidence["time"], evidence["rule"])
            for row in self.detail["winEvidence"]:
                if row.get("time") == evidence["time"] and row.get("rule") == evidence["rule"]:
                    row.update(evidence)
        candidate = self.pendingCombatEnd
        if candidate is None and not self.win:
            candidate = self.respawnedCombatEnd
        if candidate is None:
            return
        previous = min(self.finalTime, self.trimmedFinalTime or self.finalTime)
        if candidate["time"] <= previous:
            self.trimmedFinalTime = candidate["time"]
            if candidate not in self.detail["endEvidence"]:
                self.detail["endEvidence"].append(candidate)
            self.detail["endReason"] = "本体脱战；通关由独立证据确认" if self.win else "本体脱战；未据此确认通关"

    def trimTime(self):
        self.applyCombatEnd()
        return super().trimTime()

    def encounterEnd(self):
        self.applyCombatEnd()
        end = min(self.finalTime, self.trimmedFinalTime or self.finalTime,
                  self.confirmedEnd if self.confirmedEnd is not None else self.finalTime)
        return max(self.startTime, end)

    def finishEncounter(self):
        """Run before General's finalization, retaining original history bounds."""
        end = self.encounterEnd()
        self.finalTime = end
        finish_calls(self)
        if end < self.bh.finalTime:
            self.bh.setBadPeriod(end, self.bh.finalTime, True, True)
        # A reward can precede the confirming departure. Close/removal events and
        # add damage observed in that short gap must honor the earlier cutoff too.
        for player, calls in self.bh.log["call"].items():
            self.bh.log["call"][player] = [entry for entry in calls if entry["start"] <= end]
            for entry in self.bh.log["call"][player]:
                entry["duration"] = min(entry["duration"], max(0, end-entry["start"]))
        for key in ("mechanics", "soulPeriods", "constructPeriods", "shaPeriods", "transitionPeriods"):
            if key in self.detail:
                self.detail[key] = [entry for entry in self.detail[key] if entry["start"] <= end]
                for entry in self.detail[key]:
                    if key in ("mechanics", "transitionPeriods") and entry["end"] > end:
                        entry["truncated"] = True
                    entry["end"] = max(entry["start"], min(entry["end"], end))
                    entry["duration"] = round((entry["end"]-entry["start"])/1000, 3)
        for time, player, key, amount in self.damageContributions:
            if time > end:
                self.increment(player, key, -amount)
        for time, player, key, amount in self.mechanicContributions:
            if time > end:
                self.increment(player, key, -amount)
        self.detail["mechanicEvents"] = [entry for entry in self.detail["mechanicEvents"]
                                         if entry["time"] <= end]
        excluded = {id(pot) for time, pot in self.failurePots if time > end}
        self.potList = [pot for pot in self.potList if id(pot) not in excluded]
        self.battleTime = max(0, self.finalTime-self.startTime)
        self.detail["win"] = self.win
        self.detail.setdefault("winReason", "未观测到通关事件")
        # Transition rules and the late encounter cutoff are both present now.
        # Publish their union before deriving the table's output denominator.
        self.bh.calBadPeriod()
        self.detail["effectiveTimeDps"] = self.bh.sumTime('dps')
        self.detail["effectiveTimeHealer"] = self.bh.sumTime('healer')
        self.detail["effectiveTime"] = self.detail["effectiveTimeDps"]
        for counter in self.stunCounter.values():
            counter.finalTime = self.finalTime
        observations = {}
        for entry in self.detail["mechanicEvents"]:
            if entry["kind"] == "hit":
                observations.setdefault((entry["playerID"], entry["mechanic"]), []).append(entry["time"])
        for (player, label), times in observations.items():
            self.addPot([self.bld.info.getName(player), self.occDetailList[player], 0,
                         self.bossNamePrint, "%s受击%d次（观察记录）" % (label, len(times)),
                         ["受击者未必是机制责任人，本条不判责。", "时间：" + "、".join(
                             parseTime((time-self.startTime)/1000) for time in times)], 0])
        for stats in self.statDict.values():
            stats["battle"]["mainDps"] = int(stats["battle"].get("mainDamage", 0) * 1000 /
                                               max(1, self.detail["effectiveTimeDps"]))
