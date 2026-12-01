"""在同一 3T4N18D 模型上检查献祭排序、平均输出标杆和真实候补。

python -B -X utf8 docs/9.0/内外边际DPS探针.py
python -B -X utf8 docs/9.0/内外边际DPS探针.py --probe-base 51500 --candidate-base 60000

两选项均为纯输出的裸 DPS。默认标杆在满团内打出的伤害等于全团 DPS / 25。
三乘区对所有人相同，因此标杆的受援响应已经是本模型的平均响应。
"""
import argparse
from dataclasses import replace
from fractions import Fraction
from itertools import combinations

from 换人前后边际排序探针 import CANDIDATES, RAID, SCALE, Player, marginal, multiplier, raid_dps


def pure(base, name):
    return Player(name, base)


def forward_changes(candidate):
    """从 25 人中逐个替换，独立前向计算新 25 人团伤与旧团之差。"""
    old = raid_dps(RAID)
    return {i: raid_dps(tuple(p for p in RAID if p != i) + (candidate,)) - old for i in RAID}


def external_scores(probe):
    """虚构第 26 人，逐个受益人计算撤去一个原队员的损失。"""
    expanded = RAID + (probe,)
    return {i: marginal(expanded, i) for i in RAID}


def disagreements(scores, changes):
    """用最小损失对比最大换人收益。仅一边发生并列时单独计数。"""
    reversed_order = split_tie = 0
    for i, j in combinations(RAID, 2):
        loss_gap = scores[i] - scores[j]
        gain_gap = changes[i] - changes[j]
        if loss_gap * gain_gap > 0:
            reversed_order += 1
        elif (loss_gap == 0) != (gain_gap == 0):
            split_tie += 1
    return reversed_order, split_tie


def crossing_interval(base, inner, slopes):
    """纯 D 强度变化时，找出离当前全员排序最近的两处排名交叉。"""
    crossings = []
    for i, j in combinations(RAID, 2):
        diff = slopes[i] - slopes[j]
        if diff:
            x = Fraction(inner[j] - inner[i], diff)
            if x >= 0:
                crossings.append((x, i.name, j.name))
    tied = [entry for entry in crossings if entry[0] == base]
    if tied:
        for point, first, second in tied:
            print(f"在裸 DPS {float(point):,.2f}，{first} 与 {second} 的外边际并列。")
        return
    lower = max((c for c in crossings if c[0] < base), default=None)
    upper = min((c for c in crossings if c[0] > base), default=None)
    print("与当前标杆最近的排序交叉，区间内部的 25 席排序相同。")
    for side, entry in (("低侧", lower), ("高侧", upper)):
        if entry is None:
            print(f"  {side}无非负裸伤交叉点")
        else:
            point, first, second = entry
            print(f"  {side} {float(point):,.2f} 裸 DPS：{first} 与 {second} 并列")


def fmt(value):
    return f"{float(value / SCALE):,.2f}"


def sacrifice_at_half():
    """两个等长阶段，只改变两个纯 D 的输出时间分布，直接回放中点献祭。"""
    shares = {"D1": Fraction(7, 10), "D2": Fraction(3, 10)}
    first, last = [], []
    for p in RAID:
        share = shares.get(p.name, Fraction(1, 2))
        first.append(replace(p, base=2 * p.base * (1 - share)))
        last.append(replace(p, base=2 * p.base * share))
    full = raid_dps(RAID)
    assert (raid_dps(first) + raid_dps(last)) / 2 == full
    print("\n中点献祭纯D。后半段D1打出其全程70%，D2打出其全程30%。")
    for name in shares:
        member = next(p for p in RAID if p.name == name)
        remaining = [p for p in last if p.name != name]
        after = (raid_dps(first) + raid_dps(remaining)) / 2
        print(f"  {name} 从开场缺席 {fmt(marginal(RAID, member))}；"
              f"中点离场的团伤损失（全程分母）{fmt(full - after)} DPS。")


def first_choice_check(standard, average_d):
    """只改变一个全团防御增益，检查标杆强度会不会改变首选。"""
    team = tuple(replace(p, defense=p.defense + 25) if p.name == "N3" else p for p in RAID)
    print("\n敏感性对照：N3 的有效防御增伤由 3.00% 改为 3.25%，其余不动。")
    for candidate in (standard, average_d):
        expanded = team + (candidate,)
        ranked = sorted(team, key=lambda p: marginal(expanded, p))
        first, second = ranked[:2]
        def changed(outgoing):
            return raid_dps(tuple(p for p in team if p != outgoing) + (candidate,))

        gap = changed(first) - changed(second)
        assert gap == marginal(expanded, second) - marginal(expanded, first)
        print(f"  {candidate.name} 选 {first.name}，比换 {second.name} 多 {fmt(gap)} DPS")


def run(probe_base=None, candidate_base=None):
    pure_players = [p for p in RAID if p.name.startswith("D")]
    total = raid_dps(RAID)
    team_average = Fraction(total, len(RAID))
    average_base = team_average / multiplier(RAID)
    pure_mean = Fraction(sum(p.base for p in pure_players), len(pure_players))
    probe = pure(probe_base if probe_base is not None else average_base, "输出标杆")
    mean_d = pure(pure_mean, "纯D均值")
    bonus = raid_dps(RAID + (probe,)) - total
    inner = {i: marginal(RAID, i) for i in RAID}
    outer = external_scores(probe)
    outer_d_mean = external_scores(mean_d)
    direct = forward_changes(probe)
    slopes = {}
    for i in RAID:
        remaining = tuple(p for p in RAID if i != p)
        assert inner[i] == total - raid_dps(remaining)
        slopes[i] = multiplier(RAID) - multiplier(remaining)
        assert outer[i] == inner[i] + probe.base * slopes[i]
        assert bonus - outer[i] == direct[i]
        personal = i.base * multiplier(RAID)
        at_team_mean = inner[i] + average_base * slopes[i]
        assert at_team_mean == inner[i] + team_average * Fraction(inner[i] - personal, total - personal)
        assert inner[i] <= at_team_mean <= inner[i] * Fraction(len(RAID) + 1, len(RAID))

    print(f"3T4N18D 满团 DPS {fmt(total)}，全团平均 {fmt(team_average)}，"
          f"标杆裸伤 {float(probe.base):,.2f}，满团标杆增量 {fmt(bonus)}。")
    print(f"18 名纯 D 的平均裸伤 {float(pure_mean):,.2f}，"
          f"对应满团输出 {fmt(pure_mean * multiplier(RAID))}。")
    print("原队员      内边际         外边际      换标杆团伤差      换后团伤")
    for i in sorted(RAID, key=outer.get):
        print(f"{i.name:4} {fmt(inner[i]):>13} {fmt(outer[i]):>13}"
              f" {fmt(direct[i]):>16} {fmt(total + direct[i]):>16}")
    crossing_interval(probe.base, inner, slopes)

    cases = [probe, pure(43000, "低裸伤D"), CANDIDATES[2], mean_d,
             pure(60000, "高裸伤D"), *CANDIDATES[:2]]
    if candidate_base is not None:
        cases.append(pure(candidate_base, "自定候补"))
    print("\n各真实候补与 25 个原席位逐一互换，每种候补 300 对席位比较。")
    print("实际候补        内边际  当前标杆外边际  纯D均值外边际  本人26人外边际   最优离场  实际净增")
    print("每个排序格分别列逆序数/单边平局数，均为0表示顺序和并列完全相同。")
    for candidate in cases:
        changes = forward_changes(candidate)
        actual_outer = external_scores(candidate)
        actual_increment = raid_dps(RAID + (candidate,)) - total
        assert all(actual_increment - actual_outer[p] == changes[p] for p in RAID)
        methods = [inner, outer, outer_d_mean, actual_outer]
        counts = ["/".join(map(str, disagreements(method, changes))) for method in methods]
        best = max(changes, key=changes.get)
        print(f"{candidate.name:9} {'   '.join(counts):>33}       {best.name}   {fmt(changes[best])}")

    print("\n等权用 18 名现役纯 D 的裸伤作候补，各自无团辅，共 5,400 对比较。")
    samples = [forward_changes(pure(p.base, "独立候补")) for p in pure_players]
    for name, method in (("内边际", inner), ("当前标杆外边际", outer), ("纯D均值外边际", outer_d_mean)):
        counts = [disagreements(method, change) for change in samples]
        print(f"  {name} {sum(c[0] for c in counts)} 逆序，{sum(c[1] for c in counts)} 单边平局")
    mean_changes = forward_changes(mean_d)
    for i in RAID:
        assert sum(change[i] for change in samples) == len(samples) * mean_changes[i]
    first_choice_check(pure(average_base, "全团均值"), mean_d)
    sacrifice_at_half()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-base", type=int, help="自定纯D标杆的裸 DPS，默认全团平均")
    parser.add_argument("--candidate-base", type=int, help="额外比较的纯D候补裸 DPS")
    args = parser.parse_args()
    if any(x is not None and x < 0 for x in (args.probe_base, args.candidate_base)):
        parser.error("裸 DPS 需要非负")
    run(args.probe_base, args.candidate_base)
