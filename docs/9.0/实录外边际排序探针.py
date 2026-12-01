"""由纯 D 的固定出手构造等权参考响应，并用留出的模板检验换人排序。

从仓库根目录运行 python -B -X utf8 docs/9.0/实录外边际排序探针.py <战斗.jcl>
原团全量保留。新 D 的每条模板排除逐云、玉简外部触发与原持有者的反弹，
保持其余命中时间、目标、面板和自增益。无来源可移除的公共项固定。
追加 --compare-versions 可比较 v2 团均归一与 v3 全体输出原强度，并逐人留出验证。
"""
import argparse
import math
from collections import Counter
from itertools import combinations
from pathlib import Path
from statistics import fmean

from 整人移除回放实验 import run
from replayer.MarginalStats import DPS_ROLES
from tools.Functions import getOccType


def pair_counts(predicted, truth):
    counts = Counter()
    for i, j in combinations(sorted(predicted), 2):
        # 低损失的席位对应更大的换人净提升。
        a = predicted[j] - predicted[i]
        b = truth[i] - truth[j]
        # 在百万级 DPS 表达式中去掉浮点运算引入的微小差异。
        x = 0 if abs(a) < 1e-8 else (1 if a > 0 else -1)
        y = 0 if abs(b) < 1e-8 else (1 if b > 0 else -1)
        counts["同序" if x == y else ("逆序" if x * y < 0 else "单边并列")] += 1
    return counts


def compare_versions(report):
    """Use independent coefficient replays for the fixed-sequence candidate and removal losses."""
    rows = report['traceTemplates']
    members = sorted(rows)
    seconds = report['seconds']
    team = report['damage'] / seconds
    if report['diagnostics'].get('unknownPanelOrTargetDamage') or report['diagnostics'].get('unknownTriggerDamage'):
        raise ValueError('本对照需要可还原的面板、目标和触发来源。')

    inner = {p: (rows[p]['direct'] + rows[p]['othersLoss']) / seconds for p in members}
    amount = {p: rows[p]['templateDamage'] / seconds for p in members}
    all_dps = [p for p in members if rows[p]['occ'] in DPS_ROLES and amount[p] > 0]
    old_pool = [p for p in members if rows[p]['occ'] not in ('', '0', None)
                and getOccType(rows[p]['occ']) == 'dps' and amount[p] > 0
                and rows[p]['absoluteOutgoing'] < 1e-6]
    if len(all_dps) < 2 or len(old_pool) < 2:
        raise ValueError('留一比较至少需要两位输出，以及两条符合旧模型的轴。')

    def predict(version, held_out=None):
        pool = [p for p in (old_pool if version == 'v2' else all_dps) if p != held_out]
        strength = team / len(members) if version == 'v2' else fmean(amount[q] for q in pool)
        scales = {q: strength / amount[q] if version == 'v2' else 1 for q in pool}
        loss = {p: fmean(scales[q] * rows[q]['templateLoss'].get(p, 0) / seconds for q in pool)
                for p in members}
        outer = {p: inner[p] + loss[p] for p in members}
        return strength, outer, {p: strength - outer[p] for p in members}

    old_strength, old_outer, old_net = predict('v2')
    new_strength, new_outer, new_net = predict('v3')
    print(report['file'], report['sha256'], report['status'])
    print(f'全团 {len(members)} 人，{team:,.2f} DPS。v2 候补 {len(old_pool)} 人，{old_strength:,.2f} DPS；'
          f'v3 候补 {len(all_dps)} 人，{new_strength:,.2f} DPS。')
    print('席位 心法 内边际 v2外边际 v2净变化 v3外边际 v3净变化 原团对队友增益')
    for p in sorted(members, key=new_outer.get):
        print(f"{p} {rows[p]['occ']:4} {inner[p]:10,.2f} {old_outer[p]:10,.2f} {old_net[p]:+10,.2f} "
              f"{new_outer[p]:10,.2f} {new_net[p]:+10,.2f} {rows[p]['othersLoss']/seconds:10,.2f}")
    print('两版固定候补排序', dict(pair_counts(old_outer, new_net)),
          '两版优先换出', min(members, key=old_outer.get), min(members, key=new_outer.get),
          '两版正收益席位数', sum(v > 0 for v in old_net.values()), sum(v > 0 for v in new_net.values()))

    # Hold out only the candidate's trace. Its original character stays in the
    # known raid. The candidate's personal damage under the remaining buffs is
    # independently replayed with its original strength and no outward support.
    for version in ('v2', 'v3'):
        counts = Counter()
        errors, response_errors = [], []
        correct_first = 0
        for q in all_dps:
            _, outer, predicted = predict(version, held_out=q)
            actual = {}
            for p in members:
                lost = rows[q]['templateLoss'].get(p, 0) / seconds
                actual[p] = (team - inner[p]) + (amount[q] - lost) - team
                errors.append(abs(predicted[p] - actual[p]))
                response_errors.append(abs((outer[p] - inner[p]) - lost))
            counts.update(pair_counts(outer, actual))
            correct_first += math.isclose(actual[min(members, key=outer.get)], max(actual.values()), abs_tol=1e-8)
        print(f'{version} 留一 {len(all_dps)} 名候补、{len(errors)} 个席位净变化、{sum(counts.values())} 对排序：'
              f'{dict(counts)}，首选 {correct_first}/{len(all_dps)}；'
              f'净变化 MAE {fmean(errors):,.2f} DPS，单看受援损失 MAE {fmean(response_errors):,.2f} DPS。')


def analyze(report):
    seconds = report["seconds"]
    total = report["damage"] / seconds
    templates = report["traceTemplates"]
    members = sorted(templates)
    benchmark = total / len(members)
    inner = {p: (r["direct"] + r["othersLoss"]) / seconds for p, r in templates.items()}
    donors = [p for p in members if getOccType(templates[p]["occ"]) == "dps"
              and abs(templates[p]["othersLoss"]) < 1e-6 and templates[p]["templateDamage"] > 0]
    if len(donors) < 2:
        raise ValueError("留一检验至少需要两名模型中对队友单撤收益为零的 D")
    # 每人先归一到相同伤害再平均，使大额输出者与低额输出者在标杆中各占一票。
    fractions = {q: {p: templates[q]["templateLoss"].get(p, 0) / templates[q]["templateDamage"]
                     for p in members} for q in donors}

    def external(pool, strength):
        return {p: inner[p] + strength * math.fsum(fractions[q][p] for q in pool) / len(pool)
                for p in members}

    outer = external(donors, benchmark)
    truth = {}
    for p in members:
        rest = total - inner[p]
        gained = benchmark * math.fsum(1 - fractions[q][p] for q in donors) / len(donors)
        truth[p] = rest + gained - total
        assert math.isclose(truth[p], benchmark - outer[p], rel_tol=0., abs_tol=1e-7)
    print(f"{report['file']}  {report['status']}  {seconds:.3f}秒  {len(members)}人")
    print(f"团伤 {total:,.2f}  标杆实伤 {benchmark:,.2f}  等权模板 {len(donors)}人", " ".join(donors))
    print("25 人按内边际 / 外边际与固定标杆换人顺序的比较",
          dict(pair_counts(inner, truth)), dict(pair_counts(outer, truth)))
    print("席位 心法 内边际 外边际 换标杆净变化")
    for p in sorted(members, key=outer.get):
        print(f"{p} {templates[p]['occ']:4} {inner[p]:10,.2f} {outer[p]:10,.2f} {truth[p]:+10,.2f}")

    # 每次先留出一名纯 D，再用其余人的份额构造标杆，对所有原席位试换这位 D 的虚拟副本。
    for same_strength in (True, False):
        a, b = Counter(), Counter()
        dps_mean_order = Counter()
        errors_inner, errors_outer = [], []
        errors_dps_mean = []
        first_inner = first_outer = 0
        for q in donors:
            training = [p for p in donors if p != q]
            cv_outer = external(training, benchmark)
            amount = templates[q]["templateDamage"] / seconds
            scale = benchmark / amount if same_strength else 1.
            actual = {p: total - inner[p] + scale * (templates[q]["templateDamage"]
                          - templates[q]["templateLoss"].get(p, 0)) / seconds - total for p in members}
            a.update(pair_counts(inner, actual))
            b.update(pair_counts(cv_outer, actual))
            best = max(actual.values())
            first_inner += math.isclose(actual[min(inner, key=inner.get)], best, abs_tol=1e-8)
            first_outer += math.isclose(actual[min(cv_outer, key=cv_outer.get)], best, abs_tol=1e-8)
            # 以同一实际候补的满员实伤为起点，比较撤不同原队员后少吃到的增益。
            candidate_full = scale * amount
            errors_inner.extend(abs(candidate_full - inner[p] - actual[p]) for p in members)
            errors_outer.extend(abs(candidate_full - cv_outer[p] - actual[p]) for p in members)
            if not same_strength:
                train_mean = math.fsum(templates[p]["templateDamage"] / seconds for p in training) / len(training)
                dps_mean_outer = external(training, train_mean)
                dps_mean_order.update(pair_counts(dps_mean_outer, actual))
                errors_dps_mean.extend(abs(candidate_full - dps_mean_outer[p] - actual[p]) for p in members)
        label = "每位留出候补标定到团均实伤" if same_strength else "每位留出候补保留模板原强度"
        print(label, "内边际", dict(a), "外边际", dict(b),
              f"首选正确 内 {first_inner}/{len(donors)}，外 {first_outer}/{len(donors)}。",
              f"逐席受援损失 MAE 内 {math.fsum(errors_inner)/len(errors_inner):,.2f}，"
              f"外 {math.fsum(errors_outer)/len(errors_outer):,.2f} DPS")
        if not same_strength:
            print("参考强度改为剩余纯D模板实伤均值", dict(dps_mean_order),
                  f"逐席受援损失 MAE {math.fsum(errors_dps_mean)/len(errors_dps_mean):,.2f} DPS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jcl", type=Path)
    parser.add_argument("--mean-panel", action="store_true", help="同时对照平均无 Buff 面板的假人")
    parser.add_argument("--compare-versions", action="store_true", help="对照 v2 与 v3 候补的换人净变化和留一误差")
    args = parser.parse_args()
    report = run(args.jcl.resolve(), include_trace_templates=True)
    if args.compare_versions:
        compare_versions(report)
    else:
        analyze(report)
    if args.mean_panel:
        from 均值面板外边际对照 import analyze_panels
        analyze_panels(report)
