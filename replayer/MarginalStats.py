"""Aggregate raid-wide removal and replacement estimates on a shared damage clock."""

from collections import Counter, defaultdict
from math import fsum, isclose

from Constants import OCC_PINYIN_DICT
from tools.Functions import getOccType


# 纯阳、唐门即使未识别到具体心法，也能确定是输出职责。
DPS_ROLES = {occ for occ, spec in OCC_PINYIN_DICT.items()
             if spec != "unknown" and getOccType(occ) == "dps"} | {"4", "4w", "7", "7w"}


def interval_losses(marginal, start_ms, end_ms):
    """Sum lost damage in [start_ms, end_ms), including the fight's closing hit."""
    totals = Counter()
    duration = marginal["durationMs"]
    if not 0 <= start_ms < end_ms <= duration:
        return totals
    for stamp, entries in marginal["timeline"]:
        if stamp < start_ms:
            continue
        if stamp > end_ms or (stamp == end_ms and end_ms != duration):
            break
        for player, loss in entries:
            totals[player] += loss
    return totals


class MarginalStats:
    def __init__(self):
        self.direct = defaultdict(Counter)
        self.support = defaultdict(Counter)
        self.template_damage = Counter()
        self.template_losses = defaultdict(Counter)
        self.template_unmodeled = Counter()
        self.timeline = defaultdict(Counter)
        self.unmodeled_damage = 0

    def record_hit(self, time_ms, owner, skill_id, amount, shares, template=True):
        """Record one real player's hit and the signed damage lost on removing each provider.

        The caller groups effects belonging to the same provider before splitting their
        loss into effect shares. Personal buffs are already included in the owner's hit.
        Reflections and externally triggered skills are not copied into a replacement.
        """
        if len(skill_id) >= 2 and skill_id[0] == skill_id[-1] == '"':
            skill_id = skill_id[1:-1]
        self.direct[owner][skill_id] += amount
        frame = self.timeline[time_ms]
        frame[owner] += amount
        if template:
            self.template_damage[owner] += amount
        for (provider, effect), damage in shares.items():
            if not damage or provider == owner:
                continue
            self.support[provider][effect, owner, skill_id] += damage
            frame[provider] += damage
            if template:
                self.template_losses[owner][provider] += damage

    def record_unmodeled(self, amount, *, owner, template):
        """Of the recorded real damage, count the amount with incomplete marginal inputs."""
        self.unmodeled_damage += amount
        if template:
            self.template_unmodeled[owner] += amount

    def export(self, info, occ_details, time_dps_ms, rdps_status, start_time_ms):
        members = sorted(info.player)
        seconds = max(0, time_dps_ms) / 1000
        direct = {p: fsum(self.direct[p].values()) for p in members}
        damage = fsum(direct.values())
        team_dps = damage / seconds if seconds else None
        status = rdps_status.get("status", "supported")
        reason = rdps_status.get("reason", "")
        if not members or not seconds or not damage:
            status, reason = "unavailable", "缺少有效输出时间或团队伤害。"
        elif rdps_status.get("targetProfileUnavailable") or self.unmodeled_damage >= damage:
            status, reason = "unavailable", "有效伤害缺少可用的边际计算模型。"
        elif self.unmodeled_damage:
            status, reason = "incomplete", reason or "部分伤害的增益来源或伤害系数未能还原。"
        available = status != "unavailable"

        occ = {p: occ_details[p] if p in occ_details else info.getOcc(p) for p in members}
        dps_members = [p for p in members if occ[p] in DPS_ROLES]
        active_dps = [p for p in dps_members if self.template_damage[p] > 0]
        missing = [p for p in active_dps if self.template_unmodeled[p]
                   and isclose(self.template_unmodeled[p], self.template_damage[p], rel_tol=1e-12)]
        donors = [p for p in active_dps if available and p not in missing]
        if not available:
            outer_reason = reason or "本场缺少可用的边际计算模型。"
        elif missing:
            outer_reason = "有 %d 名参战输出的可复制伤害完全缺少增益模型，无法计算参战输出平均。" % len(missing)
        elif not dps_members:
            outer_reason = "未识别到输出职责的队员。"
        elif not active_dps:
            outer_reason = "输出心法在有效战斗期间没有可复制的个人伤害。"
        else:
            outer_reason = ""
        # Every participating DPS contributes one unscaled axis. Reflections and
        # shared procs alone do not establish participation in the replacement pool.
        benchmark = None if outer_reason else fsum(self.template_damage[p] for p in donors) / len(donors) / seconds
        result = {
            "status": status, "reason": reason, "seconds": seconds, "teamDps": team_dps,
            "multiplier": None, "benchmarkModel": "active_dps_role_mean", "benchmarkDps": benchmark,
            "dpsRoleCount": len(dps_members), "activeDpsCount": len(active_dps),
            "templateCount": len(donors), "templatePlayers": donors,
            "missingTemplatePlayers": missing, "unmodeledDamage": self.unmodeled_damage, "outerReason": outer_reason,
            "players": {}, "timeline": [],
        }
        skill_names = {}

        def skill_name(key):
            if key not in skill_names:
                if key.startswith("trigger:"):
                    name = info.getSkillName(key[len("trigger:"):]) + "（触发）"
                elif key.startswith("7,"):
                    name = info.getSkillName(key[2:]) + "（反弹）"
                else:
                    name = info.getSkillName(key)
                skill_names[key] = name
            return skill_names[key]

        def skill_rows(totals):
            return [{"id": key, "name": skill_name(key), "dps": value / seconds}
                    for key, value in totals.most_common() if seconds and value]

        for p in members:
            ledger = self.support[p]
            effects = Counter()
            for (effect, _, _), value in ledger.items():
                effects[effect] += value
            support = fsum(effects.values()) / seconds if available else None
            inner = direct[p] / seconds + support if available else None
            lost = (fsum(self.template_losses[q][p] for q in donors) / len(donors) / seconds
                    if benchmark is not None else None)
            outer = inner + lost if lost is not None else None
            row = {
                "name": info.getName(p), "occ": occ[p],
                "innerDps": inner, "outerDps": outer, "swapDps": benchmark - outer if outer is not None else None,
                "directDps": direct[p] / seconds if seconds else None, "supportDps": support,
                "benchmarkSupportDps": lost, "directSkills": skill_rows(self.direct[p]),
                "effects": skill_rows(effects) if available else [],
                "supportDetails": [
                    {"effect": effect, "recipient": recipient, "skill": skill, "skillName": skill_name(skill),
                     "dps": value / seconds}
                    for (effect, recipient, skill), value in ledger.most_common() if available and value
                ],
            }
            if p in dps_members:
                row["templateUnmodeledDamage"] = self.template_unmodeled[p]
            if p in donors:
                row["templateDps"] = self.template_damage[p] / seconds
                row["templateLossDps"] = {source: value / seconds
                                          for source, value in self.template_losses[p].items() if value}
            result["players"][p] = row
        if available:
            result["multiplier"] = fsum(r["innerDps"] for r in result["players"].values()) / team_dps
            result["timeline"] = [
                [time - start_time_ms, [[p, value] for p, value in frame.items() if value]]
                for time, frame in sorted(self.timeline.items())
            ]
        return result
