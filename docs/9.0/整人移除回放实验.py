"""在同一份 JCL 和战斗有效时间上比较现行分摊与整人移除的损失。

项目根目录运行 python docs/9.0/整人移除回放实验.py <文件.jcl>。可追加
--remove-together P10 P15 计算同时移除两人的结果。Pnn 为本文件内匿名编号。
使用现行覆盖与来源，逐云 1,29532,1 默认采用已核实的最终乘区。追加
--legacy-proc-coefficient 时，两列的逐云都切回修正前的「攻击 × 目标易伤」公式。
其余人的出手、命中、目标、装备、未归人的公共增益及阶段时长均固定。
无法从现行激活实例中恢复递补增益、换阵、循环或生存变化。
"""
import argparse
import contextlib
import hashlib
import io
import json
import math
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from equip.CangshengAttributeData import CangshengAttributeData
from replayer.CombatTracker import BoostCounter, CombatTracker, FIXED_EQUIPMENT_DAMAGE, canonicalSkillId, getDamageCoeff
from replayer.MarginalStats import MarginalStats
from tools.ValidateLuoyang import replay


SCHOOLS = ("Physics", "Solar", "Neutral", "Lunar", "Poison")


def remove_source_rates(counter, target, school, kind, corrected_proc, players, group):
    """Re-evaluate each affected coalition from the same complete set."""
    outgoing = list(counter.boost.values())
    incoming = list(counter.targetBoost[target].values())
    panel = CangshengAttributeData(counter.occ)
    panel.baseAttrib = counter.attributeData.baseAttrib
    panel.school = school

    def coefficient(omitted):
        panel.setBoosts([b["effect"] for b in outgoing if b["source"] not in omitted])
        effects = [b["effect"] for b in incoming if b["source"] not in omitted]
        return getDamageCoeff(
            counter.occ, panel.getFinalAttrib(), effects, lvl=counter.lvl,
            isPoZhao=kind == "破招", isSangRou=kind == "桑柔",
            isPiaoHuang=kind == "1,29532,1" and not corrected_proc, gameEdition=counter.gameEdition,
            targetProfile=counter.targetProfiles[target],
            isFixedEquipmentDamage=corrected_proc or kind in FIXED_EQUIPMENT_DAMAGE,
        )

    full = coefficient(set())
    if not math.isfinite(full) or full <= 0:
        raise ValueError(f"Unusable full coefficient for {counter.occ}/{kind}/{school}: {full}")
    sources = {b["source"] for b in outgoing + incoming}
    rates = {p: 1 - coefficient({p}) / full for p in sorted(sources & players) if p != counter.playerid}
    active_group = group & rates.keys()
    if len(active_group) > 1:
        group_rate = 1 - coefficient(active_group) / full
    else:
        group_rate = math.fsum(rates[p] for p in active_group)
    return rates, group_rate


def run(path, remove_together=(), legacy_proc_coefficient=False, *, include_trace_templates=False):
    players = set()
    group = set()
    group_loss = 0.0
    labels = {}
    direct = Counter()
    on_others = Counter()
    template_damage = Counter()
    template_losses = {}
    absolute_outgoing = Counter()
    diagnostics = Counter()
    example = {}
    rate_cache = {}
    original_init = CombatTracker.__init__
    original_event = BoostCounter.getRateForEvent
    original_hit = MarginalStats.record_hit

    def remember_old_eligibility(stats, time_ms, owner, skill_id, amount, shares, template=True):
        # v2 rejected any giver of even cancelling signed effects. Only this
        # eligibility check uses its original per-hit, per-effect absolute sum.
        for (provider, _), credit in shares.items():
            if provider != owner:
                absolute_outgoing[provider] += abs(credit)
        return original_hit(stats, time_ms, owner, skill_id, amount, shares, template=template)

    def init(tracker, *args, **kwargs):
        original_init(tracker, *args, **kwargs)
        players.update(tracker.info.player)
        labels.update({p: f"P{i:02d}" for i, p in enumerate(sorted(players), 1)})
        if set(remove_together) - set(labels.values()):
            raise ValueError("Unknown anonymous player index")
        group.update(p for p in players if labels[p] in remove_together)

    def event(counter, hit, name):
        nonlocal group_loss
        skill_id = canonicalSkillId(hit.full_id)
        if legacy_proc_coefficient and skill_id == "1,29532,1":
            # The live ranking now selects the final-only coefficient by exact ID.
            # Reproduce the historical ranking as well as the removal comparison.
            def legacy_proc(*args, **kwargs):
                kwargs.update(isFixedEquipmentDamage=False, isPiaoHuang=True)
                return getDamageCoeff(*args, **kwargs)
            with patch("replayer.CombatTracker.getDamageCoeff", legacy_proc):
                old = original_event(counter, hit, name)
        else:
            old = original_event(counter, hit, name)
        amount = hit.damageEff
        direct[counter.playerid] += amount
        diagnostics["ordinaryHits"] += 1
        copy_hit = include_trace_templates and skill_id not in {"1,29532,1", "1,21827,1"}
        if copy_hit:
            template_damage[counter.playerid] += amount
            template_ledger = template_losses.setdefault(counter.playerid, Counter())
        trigger = {"1,29532,1": counter.zyhr, "1,21827,1": counter.mhsn}.get(skill_id)
        group_removes_hit = counter.playerid in group or trigger in group
        if group_removes_hit:
            group_loss += amount
        if trigger is not None:
            if trigger in players:
                diagnostics["knownTriggerDamage"] += amount
                if trigger != counter.playerid:
                    on_others[trigger] += amount
            else:
                diagnostics["unknownTriggerDamage"] += amount
        if hit.target not in counter.targetProfiles or counter.attributeData.baseAttrib is None:
            diagnostics["unknownPanelOrTargetDamage"] += amount
            return old

        portions = [(s, int(hit.fullResult.get(str(i), 0))) for i, s in enumerate(SCHOOLS)]
        portions = [(s, n) for s, n in portions if n > 0] or [(None, 1)]
        total = sum(n for _, n in portions)
        for school, n in portions:
            # The original lookup selects its version's classification and invalidates
            # its rate dictionary on any relevant player-side or target-side change.
            previous = counter.getRate(hit.target, hit.full_id, name, school)
            kind = counter.skillCategory(skill_id, name)
            fixed = not legacy_proc_coefficient and skill_id == "1,29532,1"
            key = counter, hit.target, kind, school, fixed
            entry = rate_cache.get(key)
            if entry is None or entry[0] is not previous:
                rates, group_rate = remove_source_rates(counter, hit.target, school, kind, fixed, players, group)
                rate_cache[key] = previous, rates, group_rate
            else:
                _, rates, group_rate = entry
            if not group_removes_hit:
                group_loss += amount * n / total * group_rate
            for source, rate in rates.items():
                if source != trigger:  # If the trigger vanishes, the entire hit was already charged.
                    loss = amount * n / total * rate
                    on_others[source] += loss
                    if copy_hit:
                        template_ledger[source] += loss
            if not example and amount >= 20000 and len(portions) == 1 and trigger is None:
                effects = list(counter.boost.items()) + list(counter.targetBoost[hit.target].items())
                for source, rate in rates.items():
                    ids = sorted({str(b.get("id", k)) for k, b in effects if b["source"] == source})
                    if len(ids) >= 2 and rate > .005:
                        example.update(skill=skill_id, time=hit.time, amount=amount, source=source,
                                       owner=counter.playerid, effects=ids, groupedLoss=amount * rate)
                        break
        return old

    eligibility = (patch.object(MarginalStats, "record_hit", remember_old_eligibility)
                   if include_trace_templates else contextlib.nullcontext())
    with patch.object(CombatTracker, "__init__", init), patch.object(BoostCounter, "getRateForEvent", event), eligibility:
        with patch("socket.socket.connect", side_effect=AssertionError("Offline experiment")), \
                patch("replayer.ActorReplayPro.ActorProReplayer.prepareUpload"), \
                patch("replayer.ReplayerBase.ReplayerBase.prepareUpload"), contextlib.redirect_stdout(io.StringIO()):
            actor = replay(path)
    tracker = actor.combatTracker
    seconds = tracker.timeDps / 1000
    old = tracker.rdps["player"]
    ndps = tracker.ndps["player"]
    for p in sorted(players):
        reflected = sum(b["sum"] for k, b in ndps.get(p, {}).get("skill", {}).items()
                        if str(k).startswith("7,"))
        diagnostics["reflectedDamage"] += reflected
        if p in group:
            group_loss += reflected
        direct[p] += reflected
        if not math.isclose(direct[p], ndps.get(p, {}).get("sum", 0), abs_tol=1e-6):
            raise AssertionError("Unaccounted personal direct damage")
    total = sum(direct.values())
    if total <= 0 or seconds <= 0:
        raise ValueError("No eligible positive damage or combat duration")
    if not math.isclose(math.fsum(r["sum"] for r in old.values()), total, rel_tol=0, abs_tol=1e-4):
        raise AssertionError("Production damage allocation is incomplete")
    if example:
        example.update(source=labels[example["source"]], owner=labels[example["owner"]],
                       elapsedSeconds=round((example["time"] - tracker.startTime) / 1000, 3))
    result = []
    for p in sorted(players, key=lambda p: (-direct[p] - on_others[p], p)):
        result.append({"player": labels[p], "occ": tracker.occDetailList.get(p),
                       "oldPerSecond": round(old.get(p, {}).get("sum", 0) / seconds, 2),
                       "directPerSecond": round(direct[p] / seconds, 2),
                       "othersLossPerSecond": round(on_others[p] / seconds, 2),
                       "lossPerSecond": round((direct[p] + on_others[p]) / seconds, 2)})
    others = math.fsum(on_others.values())
    report = {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "status": tracker.rdpsStatus["status"], "seconds": seconds,
            "scope": {"baseline": "固定实录中的其他人出手、目标、阶段、时长和基础面板",
                      "publicEffects": "阵眼、低等级、环境和团队公共桶保持当前覆盖，未归人",
                      "fallbackEffects": "只从现有生效实例按来源移除；未重建被覆盖的弱 Buff 递补",
                      "unknownEffects": "未归属的增益及动态换目标、资源、快照和生存变化未补算",
                      "damageFormula": ("逐云 1,29532,1 使用修正前的攻击 × 目标易伤，其余沿用项目模型" if legacy_proc_coefficient
                                        else "逐云 1,29532,1 使用已核实的自定义伤害最终乘区，其余沿用项目模型")},
            "damage": total, "othersLoss": others,
            "sumLoss": total + others, "multiplier": 1 + others / total,
            "legacyVirtualBuckets": {p: r["sum"] for p, r in old.items() if p not in players},
            "diagnostics": dict(diagnostics), "multiEffectExample": example, "players": result}
    if include_trace_templates:
        def unbuffed_panel(p):
            counter = tracker.boostCounter[p]
            if not counter.attributeData.baseAttrib:
                return {}
            panel = CangshengAttributeData(counter.occ)
            panel.baseAttrib = counter.attributeData.baseAttrib
            panel.setBoosts([])
            return {key: value for key, value in panel.getFinalAttrib().items()
                    if key != "类型" and isinstance(value, (int, float))
                    and not isinstance(value, bool) and math.isfinite(value)}

        # 候补只复制可重复的直接出手。原团的直伤和内边际仍保留反弹及触发。
        report["traceTemplates"] = {
            labels[p]: {"occ": tracker.occDetailList.get(p), "direct": direct[p],
                        "othersLoss": on_others[p], "templateDamage": template_damage[p],
                        "absoluteOutgoing": absolute_outgoing[p],
                        "basePanel": unbuffed_panel(p),
                        "templateLoss": {labels[s]: v for s, v in template_losses.get(p, {}).items()}}
            for p in players}
    if group:
        report["jointRemoval"] = {
            "players": sorted(labels[p] for p in group),
            "sumOfIndividualLosses": math.fsum(direct[p] + on_others[p] for p in group),
            "jointLoss": group_loss, "jointLossPerSecond": group_loss / seconds,
        }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jcl", type=Path)
    parser.add_argument("--remove-together", nargs="+", default=[], metavar="Pnn",
                        help="Also evaluate a single simultaneous removal, e.g. P10 P15.")
    parser.add_argument("--legacy-proc-coefficient", action="store_true",
                        help="Use the pre-fix attack × target vulnerability coefficient for 1,29532,1 in both columns.")
    args = parser.parse_args()
    print(json.dumps(run(args.jcl.resolve(), args.remove_together, args.legacy_proc_coefficient),
                     ensure_ascii=False, indent=2))
