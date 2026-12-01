"""田承嗣 25 人的实际面板配上受控的全团增益，检查算术平均面板的外边际。

由 实录外边际排序探针.py --mean-panel 调用，共用其原始回放。
个人和标杆的动作频率各自在满团标定一次。所有伤害以普通直伤近似。
"""
from itertools import combinations
from statistics import fmean
from math import fsum, isclose

from equip.CangshengAttributeData import npc_data
from replayer.CombatTracker import getDamageCoeff
from tools.Functions import getOccType
from 换人前后边际排序探针 import RAID, BPS


def mean_panel(people, panels):
    keys = set().union(*(panels[p] for p in people))
    return {key: fmean(panels[p].get(key, 0.) for p in people) for key in keys if key != "类型"}


def hit_coefficient(panel, effects, target):
    strain, armor_reduction, vulnerability = (fsum(axis) for axis in zip(*effects))
    # 田承嗣的五个学校有相同的基础防御，面板已经按每人自己的主学校换算。
    stats = {**panel, "类型": 1, "无双": panel["无双"] + strain}
    armor = {school: base * (1 - armor_reduction) for school, base in target["shieldBase"].items()}
    boss = {**target, "shieldBase": armor}
    return (1 + vulnerability) * getDamageCoeff("", stats, [], isSangRou=False, targetProfile=boss)


def counts(scores, gains):
    wrong = ties = 0
    for i, j in combinations(scores, 2):
        score_gap = scores[i] - scores[j]
        gain_gap = gains[i] - gains[j]
        if abs(score_gap) < 1e-7 or abs(gain_gap) < 1e-7:
            ties += (abs(score_gap) < 1e-7) != (abs(gain_gap) < 1e-7)
        elif score_gap * gain_gap > 0:
            wrong += 1
    return wrong, ties


def analyze_panels(report):
    source = report["traceTemplates"]
    members = sorted(source)
    roles = {role: [p for p in members if getOccType(source[p]["occ"]) == role]
             for role in ("tank", "healer", "dps")}
    if (not report["file"].endswith("田承嗣(139329).jcl")
            or (len(roles["tank"]), len(roles["healer"]), len(roles["dps"])) != (3, 5, 17)):
        raise ValueError("该受控面板对照使用田承嗣的 3T5N17D 样本")
    target = npc_data()["profiles"]["139329"]
    assert len(set(target["shieldBase"].values())) == 1
    panels = {p: source[p]["basePanel"] for p in members}
    if any(not panel for panel in panels.values()):
        raise ValueError("缺少成员面板，无法计算 25 人的实际平均属性")
    average = mean_panel(members, panels)
    average_d = mean_panel(roles["dps"], panels)
    effects = {p: (0., 0., 0.) for p in members}
    # 沿用主探针的 3T4N 数值，以相同列的百分比表示无双加量、减防比例、易伤。
    # 这里防御按真正的护甲换算。实录还有第五位 N，另设 2% / 2% / 1.6%。
    support = [p for p in RAID if not p.name.startswith("D")]
    for key, model in zip(roles["tank"] + roles["healer"][:4], support, strict=True):
        effects[key] = (model.strain / BPS, model.defense / BPS, model.vulnerability / BPS)
    effects[roles["healer"][-1]] = (.02, .02, .016)
    full = list(effects.values())
    reduced = {i: [x for p, x in effects.items() if p != i] for i in members}

    def ratios(panel):
        baseline = hit_coefficient(panel, full, target)
        return {i: hit_coefficient(panel, remaining, target) / baseline for i, remaining in reduced.items()}

    retained = {p: ratios(panels[p]) for p in members}
    retained_average = ratios(average)
    retained_d = ratios(average_d)
    dps = {p: source[p]["direct"] / report["seconds"] for p in members}
    total = fsum(dps.values())
    anchor = total / len(members)
    # 团队满员时把每位成员的普通直伤标到实录实伤。每个剩余阵容从该固定系数计算。
    remaining_dps = {i: fsum(dps[p] * retained[p][i] for p in members if p != i) for i in members}
    inner = {i: total - remaining_dps[i] for i in members}
    outer = {i: inner[i] + anchor * (1 - retained_average[i]) for i in members}
    truth = {i: remaining_dps[i] + anchor * retained_average[i] - total for i in members}
    assert all(isclose(anchor - outer[i], truth[i], abs_tol=1e-8) for i in members)

    print("\n真实 25 人无战斗增益面板，固定普通直伤轴，三种团辅采用受控强度。")
    for label, panel in (("全25人平均", average), ("17名D平均", average_d)):
        print(f"{label} 攻击 {panel['攻击']:.2f}，会心 {panel['会心']:.2%}，"
              f"会效 {panel['会心效果']:.2%}，破防 {panel['破防']:.2%}，无双 {panel['无双']:.2%}")
    print(f"原团实伤标定 {total:,.2f}，标杆在满团的实伤 {anchor:,.2f}；"
          f"换入本标杆的逆序/单边并列：内 {counts(inner, truth)}，外 {counts(outer, truth)}。")
    mean_response = {i: fmean(retained[p][i] for p in roles["dps"]) for i in members}
    for label, response in (("全员平均面板", retained_average), ("D平均面板", retained_d)):
        gaps = {i: anchor * (mean_response[i] - response[i]) for i in members}
        worst = max(gaps, key=lambda i: abs(gaps[i]))
        print(f"{label}相对17名D等权平均受援损失，最大差 {gaps[worst]:+,.2f} DPS，席位 {worst}。")
    for same_strength in (True, False):
        errors = [[0, 0], [0, 0]]
        for p in roles["dps"]:
            strength = anchor if same_strength else dps[p]
            gains = {i: remaining_dps[i] + strength * retained[p][i] - total for i in members}
            for result, scores in zip(errors, (inner, outer)):
                wrong, ties = counts(scores, gains)
                result[0] += wrong
                result[1] += ties
        label = "团均实伤" if same_strength else "各D原强度"
        print(f"17名D各作纯输出候补（{label}）的5100对：逆序/单边并列 内 {errors[0]}，外 {errors[1]}。")
